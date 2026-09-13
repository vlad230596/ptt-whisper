"""GigaAM v3 (Sber), ONNX int8, on the CPU -- the second recogniser.

Everything measured about this model over this project's own archive is in
[GIGAAM.md](../GIGAAM.md): 530 recordings, 5.31 hours, 0 errors. The short version, and
the reason it earns a place beside faster-whisper rather than replacing it:

* **It is fast and, more usefully, *steady*.** Median RTF 0.0243 against Whisper's
  0.1056, and its worst file is 1.2x its own median where Whisper's is 3.4x. On the CPU.
* **It does not produce the run-on bug at all** -- 0 of 530 against Whisper's 66,
  the degeneration CLAUDE.md's "Known limitations" has chased since 2026-08-13.
* **It is worse at exactly what this project is for**: latin technical terms come out
  phonetically (`SOCKS5` -> `сокс-пять`) and digits are written out as words.

So the two engines are complementary, which is what `engines.py` exists to arrange.

**This is a port of `giga_core.py`** from [moznoazachem/giga-pisar-cli] (MIT), the
reference implementation the Habr article's macOS app is itself a port of. It is kept
deliberately close to it -- same model files, same features, same greedy RNN-T decode,
same 24 s chunk limit cut on the last pause -- because a divergence in the feature
pipeline does not produce "slightly worse", it produces nonsense. Two substitutions:

* **No ffmpeg.** The reference shells out three times; this project has PyAV and nothing
  else (see CLAUDE.md's stack table). `ffprobe` duration becomes `len(wav) / SAMPLE_RATE`
  and `silencedetect` becomes `find_silences` below, which is what `af_silencedetect`
  computes (20 ms moving RMS, `window=0.02` default). Both were used for the whole
  530-recording benchmark, so they are the measured pair, not an untried shortcut.
* **The int16 waist is kept on purpose.** `giga_core.read_wav` divides int16 by 32768
  because ffmpeg's wav default is `pcm_s16le`, so the quantisation is part of the
  reference pipeline rather than an artefact of reading files -- and it is what the model
  was fed for every one of those 5.31 hours. A live dictation arrives as float32 from the
  recorder, so `_quantise` puts it through the same waist before the features are taken.

**One honest gap against the benchmark, stated rather than buried.** The benchmark
decoded `dataset/<stem>.mp3`, i.e. audio one lossy generation old; a live dictation here
is fed the untouched capture. Whisper's own `audio_source="mp3"` default exists precisely
because that round trip *helped* it (BACKLOG item 21), but that was a workaround for the
degeneration bug this model does not have, so there is no reason to pay it here and no
measurement saying it would help. It does mean a live GigaAM transcript and a benchmark
one for the same recording were not fed byte-identical audio.

There is nothing to tune. Greedy RNN-T has no beam, no temperature and no language
model, the model takes no hotwords and no initial prompt, and the only numbers that are
choices at all are the three chunking constants -- which do nothing under 25 seconds.
That is worth knowing before looking for a settings tab: this engine has none of the
lever `initial_prompt` gives Whisper.

[moznoazachem/giga-pisar-cli]: https://github.com/moznoazachem/giga-pisar-cli
"""

from __future__ import annotations

import gc
import logging
import os
import shutil
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import Callable

import numpy as np

from . import config as cfg
from . import engines
from . import settings

log = logging.getLogger(__name__)

NAME = engines.GIGAAM

# The variant: "e2e" means the model emits punctuation and case itself, with no second
# pass. There is exactly one in the published archive.
MODEL_NAME = "v3_e2e_rnnt"

SAMPLE_RATE = 16000

# The model takes 25 s in one pass; anything longer is cut. All three are the reference's
# own values and none of them does anything to a recording under 25 seconds, which is the
# overwhelming majority here (corpus median 19 s).
MAX_CHUNK = 24.0
SILENCE_DB = -35
SILENCE_MIN = 0.3
MAX_SYMBOLS_PER_FRAME = 3

# What `Engine.load()` opens. The tokenizer is looked for beside the model rather than at
# the path the yaml records: that path is absolute and belongs to the machine the export
# was done on, so on any other machine it does not exist.
REQUIRED: tuple[str, ...] = (
    f"{MODEL_NAME}.yaml",
    f"{MODEL_NAME}_encoder.onnx",
    f"{MODEL_NAME}_decoder.onnx",
    f"{MODEL_NAME}_joint.onnx",
    f"{MODEL_NAME}_tokenizer.model",
)

# The encoder is 319 MB; the other two onnx files are 4.6 MB and 0.7 MB. Anything under
# 100 MB in the encoder's place is a truncated download or a pointer file -- present,
# plausible-looking, and unusable, the same failure `model.MIN_WEIGHTS_BYTES` guards
# against for the Whisper weights.
MIN_ENCODER_BYTES = 100_000_000


# ------------------------------------------------------------------ the model on disk
def missing(directory: Path) -> list[str]:
    """Which required files are absent or implausibly small. Empty means usable."""
    directory = Path(directory)
    if not directory.is_dir():
        return [f"the directory {directory} does not exist"]
    gaps = []
    for name in REQUIRED:
        path = directory / name
        if not path.is_file():
            gaps.append(name)
        elif name.endswith("_encoder.onnx") and path.stat().st_size < MIN_ENCODER_BYTES:
            gaps.append(f"{name} (only {path.stat().st_size:,} bytes)")
    return gaps


def size_mb(directory: Path) -> float:
    directory = Path(directory)
    if not directory.is_dir():
        return 0.0
    return sum(f.stat().st_size for f in directory.glob("*") if f.is_file()) / 2**20


def _find_model_root(unpacked: Path) -> Path | None:
    """Where in a freshly extracted archive the model files actually are.

    Searched rather than assumed: the published tarball's internal layout is not part of
    any contract, and a release that one day gains or loses a top-level directory should
    cost nothing. The marker is the yaml, because it is the one file whose name cannot be
    anything else.
    """
    marker = f"{MODEL_NAME}.yaml"
    if (unpacked / marker).is_file():
        return unpacked
    for path in unpacked.rglob(marker):
        return path.parent
    return None


def fetch(directory: Path, url: str | None = None,
          progress: Callable[[int, int], None] | None = None) -> tuple[bool, str]:
    """Download and unpack the model into `directory`. Returns (ok, message); never raises.

    Plain `urllib`, for the same reason the Cleanup tab's install button uses it: taking
    a dependency (`huggingface_hub` is already here for the Whisper weights, but this
    model is a GitHub release asset, not a HF repo) to fetch one file is a bad trade.

    Downloads to `<directory>.part` and only moves the files into place once the archive
    has unpacked and `missing()` is satisfied, so an interrupted download can never be
    offered as an installed model -- the same rule `llmclean`'s installer follows.
    """
    url = url or cfg.GIGAAM_URL
    directory = Path(directory)
    tmp_root = Path(f"{directory}.part")
    try:
        shutil.rmtree(tmp_root, ignore_errors=True)
        tmp_root.mkdir(parents=True, exist_ok=True)
        archive_path = tmp_root / "model.tar.gz"
        try:
            _download(url, archive_path, progress)
        except Exception as exc:  # noqa: BLE001 -- network, disk, proxy, 404
            return False, f"download failed ({type(exc).__name__}: {exc})"
        unpacked = tmp_root / "unpacked"
        unpacked.mkdir()
        with tarfile.open(archive_path, "r:gz") as tar:
            # filter="data" refuses absolute paths, symlinks and anything outside the
            # destination. Python 3.14 makes it the default; 3.13 warns without it.
            tar.extractall(unpacked, filter="data")
        root = _find_model_root(unpacked)
        if root is None:
            return False, f"the archive has no {MODEL_NAME}.yaml in it"
        directory.mkdir(parents=True, exist_ok=True)
        for name in REQUIRED:
            source = root / name
            if not source.is_file():
                return False, f"the archive is missing {name}"
            shutil.move(str(source), str(directory / name))
    except Exception as exc:  # noqa: BLE001 -- disk, permissions, a corrupt archive
        return False, f"install failed ({type(exc).__name__}: {exc})"
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    gaps = missing(directory)
    if gaps:
        return False, f"unpacked but these are still wrong: {', '.join(gaps)}"
    return True, f"{directory} ({size_mb(directory):.0f} MB)"


def _download(url: str, target: Path, progress: Callable[[int, int], None] | None) -> None:
    with urllib.request.urlopen(url, timeout=cfg.GIGAAM_DOWNLOAD_TIMEOUT_SEC) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        with target.open("wb") as handle:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                done += len(block)
                if progress is not None:
                    progress(done, total)


def ensure(directory: Path) -> tuple[bool, str]:
    """Download only if it is not already there."""
    directory = Path(directory)
    gaps = missing(directory)
    if not gaps:
        return True, f"already present: {directory} ({size_mb(directory):.0f} MB)"
    log.info("gigaam model incomplete (%s); fetching", ", ".join(gaps))
    return fetch(directory)


# ------------------------------------------------------------------ features
# torchaudio.transforms.MelSpectrogram with the yaml's parameters, reproduced in numpy.
# The reference says it plainly and it is worth repeating: a disagreement here does not
# make the output slightly worse, it makes it meaningless.

def _hz_to_mel(freq):
    """The htk mel scale -- torchaudio's default, and what the yaml asks for."""
    return 2595.0 * np.log10(1.0 + freq / 700.0)


def _mel_to_hz(mels):
    return 700.0 * (10.0 ** (mels / 2595.0) - 1.0)


def _mel_filterbank(n_freqs: int, f_min: float, f_max: float, n_mels: int,
                    sample_rate: int) -> np.ndarray:
    """Triangular filters, as in torchaudio.functional.melscale_fbanks(norm=None)."""
    all_freqs = np.linspace(0, sample_rate // 2, n_freqs)
    m_pts = np.linspace(_hz_to_mel(f_min), _hz_to_mel(f_max), n_mels + 2)
    f_pts = _mel_to_hz(m_pts)
    f_diff = f_pts[1:] - f_pts[:-1]
    slopes = f_pts[np.newaxis, :] - all_freqs[:, np.newaxis]
    down = -slopes[:, :-2] / f_diff[np.newaxis, :-1]
    up = slopes[:, 2:] / f_diff[np.newaxis, 1:]
    return np.maximum(0.0, np.minimum(down, up))


class Features:
    """A waveform -> the log-mel spectrogram the encoder wants."""

    def __init__(self, model_cfg: dict) -> None:
        pre = model_cfg["preprocessor"]
        self.sample_rate = int(pre.get("sample_rate", SAMPLE_RATE))
        self.n_mels = int(pre["features"])
        self.n_fft = int(pre.get("n_fft", self.sample_rate // 40))
        self.win_length = int(pre.get("win_length", self.sample_rate // 40))
        self.hop_length = int(pre.get("hop_length", self.sample_rate // 100))
        self.center = bool(pre.get("center", True))
        # A periodic Hann window, which is how torch.hann_window builds it.
        n = np.arange(self.win_length)
        self.window = (0.5 - 0.5 * np.cos(2.0 * np.pi * n / self.win_length)
                       ).astype(np.float32)
        self.fb = _mel_filterbank(
            n_freqs=self.n_fft // 2 + 1, f_min=0.0, f_max=self.sample_rate / 2.0,
            n_mels=self.n_mels, sample_rate=self.sample_rate,
        ).astype(np.float32)

    def out_len(self, n_samples: int) -> int:
        if self.center:
            return n_samples // self.hop_length + 1
        return max(0, (n_samples - self.win_length) // self.hop_length + 1)

    def __call__(self, wav: np.ndarray) -> np.ndarray:
        """[samples] -> [1, n_mels, frames], float32.

        float32 throughout, the precision the model was trained in. Double precision
        gives slightly different numbers in the quiet bands, and after the logarithm that
        is enough to flip the occasional character.
        """
        x = np.asarray(wav, dtype=np.float32)
        if self.center:
            pad = self.n_fft // 2
            x = np.pad(x, (pad, pad), mode="reflect")
        n_frames = max(0, (len(x) - self.n_fft) // self.hop_length + 1)
        idx = (np.arange(self.n_fft)[np.newaxis, :]
               + self.hop_length * np.arange(n_frames)[:, np.newaxis])
        frames = (x[idx] * self.window[np.newaxis, :]).astype(np.float32)
        spec = (np.abs(np.fft.rfft(frames, n=self.n_fft, axis=1)) ** 2).astype(np.float32)
        mel = spec @ self.fb
        mel = np.log(np.clip(mel, 1e-9, 1e9))
        return mel.T[np.newaxis, :, :].astype(np.float32)


# ------------------------------------------------------------------ chunking
def find_silences(wav: np.ndarray, *, window: float = 0.02) -> list[float]:
    """Midpoints of the pauses -- the numpy equivalent of ffmpeg's `silencedetect`.

    A trailing moving RMS over `window` seconds (af_silencedetect's own default),
    thresholded at `SILENCE_DB`, with runs shorter than `SILENCE_MIN` discarded. The cut
    only has to land *inside* a pause, so the midpoint is all the precision needed.
    """
    w = max(1, int(window * SAMPLE_RATE))
    if len(wav) < w:
        return []
    thr = 10.0 ** (SILENCE_DB / 20.0)
    sq = np.square(np.asarray(wav, dtype=np.float64))
    csum = np.concatenate(([0.0], np.cumsum(sq)))
    ma = (csum[w:] - csum[:-w]) / w
    quiet = np.sqrt(ma) < thr
    if not quiet.any():
        return []
    d = np.diff(np.concatenate(([0], quiet.view(np.int8), [0])))
    out = []
    for s, e in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
        t0 = (s + w) / SAMPLE_RATE
        t1 = (e + w - 1) / SAMPLE_RATE
        if t1 - t0 >= SILENCE_MIN:
            out.append((t0 + t1) / 2.0)
    return out


def chunk_bounds(total: float, silences: list[float]) -> list[tuple[float, float]]:
    """Pieces no longer than `MAX_CHUNK`, cut on the last pause before the limit."""
    bounds: list[tuple[float, float]] = []
    pos = 0.0
    while total - pos > MAX_CHUNK:
        candidates = [s for s in silences if pos + 3 < s <= pos + MAX_CHUNK]
        cut = candidates[-1] if candidates else pos + MAX_CHUNK
        bounds.append((pos, cut))
        pos = cut
    bounds.append((pos, total))
    return bounds


def _quantise(audio: np.ndarray) -> np.ndarray:
    """float32 -> int16 -> float32, the waist the reference pipeline has.

    Not a fidelity choice: it is what `giga_core.read_wav` does to every file ffmpeg
    hands it, so it is the shape of the audio this model was measured on here. Skipping
    it would make a live transcript and a benchmark one incomparable for no gain.
    """
    x = np.asarray(audio, dtype=np.float32)
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype(np.int16)
    return pcm.astype(np.float32) / 32768.0


# ------------------------------------------------------------------ the engine
class Engine:
    """One loaded copy of the model. `engines.Engine`'s shape, `asr.Engine`'s manners.

    Deliberately the same surface as `asr.Engine` -- `ready`/`load`/`unload`/
    `transcribe`/`effective_options` -- so that `app.py` holds a dict of engines rather
    than a special case per recogniser. What it does *not* share is the whole
    settings-override machinery: `asr.OVERRIDABLE` exists because Whisper has a dozen
    decoding knobs worth sweeping, and this model has none. `transcribe` accepts the same
    keyword arguments for that reason and ignores the ones that have no meaning here,
    rather than making every caller branch on which engine it is holding.
    """

    name = NAME

    def __init__(self) -> None:
        self._sessions: tuple | None = None
        self._sp = None
        self._cfg: dict | None = None
        self._features: Features | None = None
        # Read off the yaml once at load and kept as plain ints, for the same reason
        # `_decode_rnnt` takes its sessions as arguments: a decode running on a companion
        # thread must not read anything an `unload()` can set to None underneath it.
        self._pred_hidden = 0
        self._pred_layers = 0
        self.model_dir, self.model_dir_source = settings.effective_gigaam_model_dir()
        self.threads, self.threads_source = settings.effective_gigaam_threads()

    @property
    def ready(self) -> bool:
        return self._sessions is not None

    def load(self) -> float:
        """Open the three ONNX sessions and the tokenizer. Returns seconds taken.

        Measured 1.09-1.11 s on the reference machine, against 2.4-2.7 s for the Whisper
        model -- and ~500 MB of ordinary RAM rather than 3.1 GB of VRAM, which is what
        makes running it beside Whisper cheap enough to be the default once it is
        configured at all.
        """
        started = time.monotonic()
        import onnxruntime as rt
        import yaml
        from sentencepiece import SentencePieceProcessor

        model_dir, dir_source = settings.effective_gigaam_model_dir()
        threads, threads_source = settings.effective_gigaam_threads()
        directory = Path(model_dir)
        gaps = missing(directory)
        if gaps:
            raise FileNotFoundError(
                f"the GigaAM model at {directory} is not usable: {', '.join(gaps)}. "
                f"Run `ptt setup` or install it from the chooser's Engines tab."
            )
        with (directory / f"{MODEL_NAME}.yaml").open(encoding="utf-8") as handle:
            model_cfg = yaml.safe_load(handle)

        opts = rt.SessionOptions()
        opts.graph_optimization_level = rt.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.intra_op_num_threads = threads or min(8, os.cpu_count() or 4)
        opts.execution_mode = rt.ExecutionMode.ORT_SEQUENTIAL
        opts.log_severity_level = 3

        def session(suffix: str):
            return rt.InferenceSession(
                str(directory / f"{MODEL_NAME}_{suffix}.onnx"),
                providers=["CPUExecutionProvider"], sess_options=opts,
            )

        try:
            sessions = (session("encoder"), session("decoder"), session("joint"))
            sp = SentencePieceProcessor()
            sp.load(str(directory / f"{MODEL_NAME}_tokenizer.model"))
        except Exception:
            # Same rule as asr.Engine.load: never leave half a model behind, or `ready`
            # answers True for an engine that cannot decode.
            self._sessions = None
            self._sp = None
            raise
        self._sessions = sessions
        self._sp = sp
        self._cfg = model_cfg
        self._features = Features(model_cfg)
        self._pred_hidden = int(model_cfg["head"]["decoder"]["pred_hidden"])
        self._pred_layers = int(model_cfg["head"]["decoder"]["pred_rnn_layers"])
        self.model_dir, self.model_dir_source = model_dir, dir_source
        self.threads, self.threads_source = opts.intra_op_num_threads, threads_source
        took = time.monotonic() - started
        log.info("gigaam model loaded from %s (%s) in %.2f s, %d thread(s) (%s)",
                 directory, dir_source, took, self.threads, threads_source)
        return took

    def unload(self) -> bool:
        """Drop the sessions. True if there was something to drop. Never raises.

        The same shape as `asr.Engine.unload` and for the same reason -- the idle
        watchdog calls both -- but a far smaller prize: ~500 MB of RAM rather than 3.1 GB
        of VRAM, and a 1.1 s reload rather than 2.5 s.
        """
        if self._sessions is None and self._sp is None:
            return False
        self._sessions = None
        self._sp = None
        self._cfg = None
        self._features = None
        try:
            gc.collect()
        except Exception:  # noqa: BLE001 -- a leak is better than a lost dictation
            log.warning("the collection after unloading the gigaam model failed",
                        exc_info=True)
        log.info("gigaam model unloaded")
        return True

    def effective_options(self, overrides: dict | None = None, *,
                          vad: bool = True) -> dict:
        """What was actually in force, for the record to carry.

        Short, and that is the finding rather than an omission: this model has no
        decoding parameters at all. Everything here is either where the weights are, how
        many threads they ran on, or one of the three chunking constants -- which do
        nothing at all to a recording under 25 seconds.

        `overrides` is accepted and refused when non-empty rather than ignored, so a
        caller that believes it configured something is told it did not.
        """
        if overrides:
            raise ValueError(
                f"{NAME} has no overridable decoding options; got: "
                f"{', '.join(sorted(overrides))}"
            )
        return {
            "engine": NAME,
            "model_name": MODEL_NAME,
            "model_dir": str(self.model_dir),
            "device": "cpu",
            "providers": ["CPUExecutionProvider"],
            "threads": self.threads,
            "max_chunk_s": MAX_CHUNK,
            "silence_db": SILENCE_DB,
            "silence_min_s": SILENCE_MIN,
            "max_symbols_per_frame": MAX_SYMBOLS_PER_FRAME,
            "sample_rate": SAMPLE_RATE,
            "audio_source": "raw_int16",
        }

    def warm_up(self) -> float:
        """Decode 0.3 s of silence. Kept for symmetry with `asr.Engine`; the app does not
        call it, because a 1.1 s load has nothing like the first-decode cost a CUDA kernel
        selection does."""
        started = time.monotonic()
        self.transcribe(np.zeros(int(0.3 * SAMPLE_RATE), dtype=np.float32))
        return time.monotonic() - started

    def transcribe(self, audio: np.ndarray, *, vad: bool = True,
                   overrides: dict | None = None,
                   on_start: Callable[[float, float], None] | None = None,
                   on_progress: Callable[[float], None] | None = None) -> list[str]:
        """The transcript, one string per chunk, in order.

        `vad` is accepted and unused: this model has no VAD stage to switch off, and the
        silence scan below is a chunker for long audio rather than a filter -- nothing is
        ever discarded. `on_start`/`on_progress` are honoured per *chunk*, which is the
        only granularity there is: a greedy RNN-T decode of one piece is one call.
        """
        if self._sessions is None or self._sp is None or self._features is None:
            raise RuntimeError("the gigaam model is not loaded yet")
        if overrides:
            raise ValueError(
                f"{NAME} has no overridable decoding options; got: "
                f"{', '.join(sorted(overrides))}"
            )
        wav = _quantise(audio)
        total = len(wav) / SAMPLE_RATE
        if on_start is not None:
            # No VAD, so nothing is thrown away and the two numbers are the same. Said
            # explicitly rather than passing 0, which a progress estimate would read as
            # "no speech at all" and divide by.
            on_start(total, total)
        if total <= MAX_CHUNK + 1:
            parts = [wav]
        else:
            bounds = chunk_bounds(total, find_silences(wav))
            parts = [wav[int(a * SAMPLE_RATE):int(b * SAMPLE_RATE)] for a, b in bounds]
        texts: list[str] = []
        for index, part in enumerate(parts, 1):
            text = self._transcribe_wave(part)
            if text:
                texts.append(text)
            if on_progress is not None:
                on_progress(index / len(parts))
        return texts

    # -------------------------------------------------------------- inference
    def _transcribe_wave(self, wav: np.ndarray) -> str:
        features, sessions, sp = self._features, self._sessions, self._sp
        if features is None or sessions is None or sp is None:
            raise RuntimeError("the gigaam model is not loaded yet")
        if len(wav) < features.win_length:
            # Shorter than a single window: there are no frames to give the encoder.
            return ""
        encoder = sessions[0]
        feats = features(wav)
        lens = np.array([features.out_len(len(wav))], dtype=np.int64)
        out = encoder.run(
            [n.name for n in encoder.get_outputs()],
            {n.name: v for n, v in zip(encoder.get_inputs(), [feats, lens])},
        )
        enc_features, enc_len = out[0], int(np.asarray(out[1]).reshape(-1)[0])
        return sp.decode(self._decode_rnnt(sessions, sp, enc_features, enc_len))

    def _decode_rnnt(self, sessions: tuple, sp, enc_features: np.ndarray,
                     enc_len: int) -> list[int]:
        """Greedy RNN-T: walk the encoder frames, emitting at most
        `MAX_SYMBOLS_PER_FRAME` tokens from each until the blank comes back.

        The sessions and the tokenizer are passed in rather than read off `self`, and
        that is a safety property rather than style: a decode here runs on a companion
        thread while `unload()` may be called from the worker (the idle watchdog, or
        `model_policy = "per_dictation"` right after a paste). `unload()` only drops
        references, so a decode already holding its own keeps working to the end and the
        *next* one reloads -- but only if it holds them. Reading `self._sessions`
        mid-decode would meet the `None` that unload had just written.
        """
        pred, joint = sessions[1], sessions[2]
        blank_id = len(sp)
        pred_hidden, pred_layers = self._pred_hidden, self._pred_layers

        enc_features = np.asarray(enc_features, dtype=np.float32, order="C")
        pred_names = [n.name for n in pred.get_outputs()]
        joint_names = [n.name for n in joint.get_outputs()]
        pred_in = [n.name for n in pred.get_inputs()]
        joint_in = [n.name for n in joint.get_inputs()]

        hyp: list[int] = []
        label = np.array([[blank_id]], dtype=np.int64)
        h = np.zeros((pred_layers, 1, pred_hidden), dtype=np.float32)
        c = np.zeros((pred_layers, 1, pred_hidden), dtype=np.float32)
        started = False  # before the first token the decoder state is all zeros

        total = enc_features.shape[2]
        for t in range(min(enc_len, total)):
            frame = enc_features[:, :, t:t + 1]
            for _ in range(MAX_SYMBOLS_PER_FRAME):
                if started:
                    args = [label, h, c]
                else:
                    args = [np.array([[blank_id]], dtype=np.int64),
                            np.zeros_like(h), np.zeros_like(c)]
                g, h_new, c_new = pred.run(pred_names, dict(zip(pred_in, args)))
                scores = joint.run(joint_names,
                                   dict(zip(joint_in, [frame, g.swapaxes(1, 2)])))
                k = int(scores[0][:, 0, 0, :].argmax(axis=-1)[0])
                if k == blank_id:
                    break
                hyp.append(k)
                label = np.array([[k]], dtype=np.int64)
                h, c, started = h_new, c_new, True
        return hyp
