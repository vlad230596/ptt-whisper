"""GigaAM v3: the parts that can be checked without 310 MB of ONNX on disk.

Everything here is the feature pipeline, the chunker, the model-on-disk check and the
installer's unpacking logic -- i.e. the code this project wrote, as opposed to the three
`InferenceSession.run` calls it did not. The inference itself is covered by a different
kind of check, recorded in GIGAAM.md: our port and the verbatim upstream `giga_core.py`,
run in this same venv over the same recordings, produce byte-identical transcripts.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import numpy as np
import pytest

from pushtotalk import gigaam


# ------------------------------------------------------------------ the model on disk
def _plausible_model(directory: Path, *, encoder_bytes: int = 200_000_000) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in gigaam.REQUIRED:
        path = directory / name
        if name.endswith("_encoder.onnx"):
            path.write_bytes(b"\0")
            # Sparse: writing 200 MB per test filled the disk in the sibling suite for
            # the Whisper weights (see tests/test_setup.py's threshold monkeypatch), so
            # the size is faked by seeking rather than by writing bytes.
            with path.open("r+b") as handle:
                handle.truncate(encoder_bytes)
        else:
            path.write_text("x", encoding="utf-8")


def test_a_complete_directory_is_not_missing_anything(tmp_path) -> None:
    _plausible_model(tmp_path / "m")
    assert gigaam.missing(tmp_path / "m") == []


def test_a_missing_directory_says_so_rather_than_listing_five_files(tmp_path) -> None:
    gaps = gigaam.missing(tmp_path / "nope")
    assert len(gaps) == 1 and "does not exist" in gaps[0]


def test_a_truncated_encoder_is_a_gap_even_though_the_file_is_there(tmp_path) -> None:
    """The failure this guards is the one `model.MIN_WEIGHTS_BYTES` guards for Whisper:
    a present, plausible-looking, unusable file. An interrupted download leaves exactly
    that."""
    _plausible_model(tmp_path / "m", encoder_bytes=1024)
    gaps = gigaam.missing(tmp_path / "m")
    assert len(gaps) == 1 and "_encoder.onnx" in gaps[0] and "1,024 bytes" in gaps[0]


def test_each_absent_file_is_named(tmp_path) -> None:
    _plausible_model(tmp_path / "m")
    (tmp_path / "m" / f"{gigaam.MODEL_NAME}_tokenizer.model").unlink()
    assert gigaam.missing(tmp_path / "m") == [f"{gigaam.MODEL_NAME}_tokenizer.model"]


# ------------------------------------------------------------------ the installer
def test_the_model_root_is_found_at_the_top_of_the_archive(tmp_path) -> None:
    _plausible_model(tmp_path / "flat")
    assert gigaam._find_model_root(tmp_path / "flat") == tmp_path / "flat"


def test_the_model_root_is_found_inside_a_wrapper_directory(tmp_path) -> None:
    """The published tarball's internal layout is not part of any contract, so the yaml
    is searched for rather than assumed at the top."""
    _plausible_model(tmp_path / "wrapped" / "onnx_int8")
    assert gigaam._find_model_root(tmp_path / "wrapped") == tmp_path / "wrapped" / "onnx_int8"


def test_an_archive_without_the_yaml_is_not_a_model(tmp_path) -> None:
    (tmp_path / "empty").mkdir()
    assert gigaam._find_model_root(tmp_path / "empty") is None


def test_fetch_reports_a_failed_download_instead_of_raising(tmp_path, monkeypatch) -> None:
    """`fetch` promises never to raise -- it is called from a GUI button and from setup,
    and both want a message rather than a traceback."""
    def boom(url, target, progress):
        raise OSError("no route to host")

    monkeypatch.setattr(gigaam, "_download", boom)
    ok, message = gigaam.fetch(tmp_path / "m")
    assert ok is False and "no route to host" in message
    assert not (tmp_path / "m").exists()


def test_fetch_leaves_nothing_behind_when_the_archive_is_not_a_model(
        tmp_path, monkeypatch) -> None:
    """Half a download must never be offered as an installed model -- so the files only
    move into place once the whole archive has unpacked and been checked."""
    def fake_download(url, target, progress):
        with tarfile.open(target, "w:gz") as tar:
            info = tarfile.TarInfo("readme.txt")
            info.size = 3
            tar.addfile(info, io.BytesIO(b"abc"))

    monkeypatch.setattr(gigaam, "_download", fake_download)
    ok, message = gigaam.fetch(tmp_path / "m")
    assert ok is False and gigaam.MODEL_NAME in message
    assert not (tmp_path / "m" / f"{gigaam.MODEL_NAME}.yaml").exists()
    assert not Path(f"{tmp_path / 'm'}.part").exists()


# ------------------------------------------------------------------ chunking
def test_a_recording_under_the_limit_is_one_piece() -> None:
    assert gigaam.chunk_bounds(20.0, []) == [(0.0, 20.0)]


def test_a_long_recording_is_cut_on_the_last_pause_before_the_limit() -> None:
    bounds = gigaam.chunk_bounds(40.0, [5.0, 18.0, 22.0, 30.0])
    # 22.0 is the last silence at or under MAX_CHUNK (24 s); 30.0 is past it.
    assert bounds == [(0.0, 22.0), (22.0, 40.0)]


def test_a_long_recording_with_no_pause_is_cut_at_the_hard_limit() -> None:
    """Somebody talking for 50 seconds without a 0.3 s gap still has to be decoded: the
    model takes 25 s at a time, so the cut goes in whether there is a pause or not."""
    bounds = gigaam.chunk_bounds(50.0, [])
    assert bounds[0] == (0.0, gigaam.MAX_CHUNK)
    assert bounds[-1][1] == 50.0
    assert all(b - a <= gigaam.MAX_CHUNK + 1e-9 for a, b in bounds[:-1])


def test_silence_is_found_where_the_signal_stops() -> None:
    sr = gigaam.SAMPLE_RATE
    loud = np.full(sr, 0.3, dtype=np.float32)
    quiet = np.zeros(sr, dtype=np.float32)
    points = gigaam.find_silences(np.concatenate([loud, quiet, loud]))
    assert len(points) == 1
    assert 1.0 < points[0] < 2.1


def test_a_pause_shorter_than_the_minimum_is_not_a_cut_point() -> None:
    sr = gigaam.SAMPLE_RATE
    loud = np.full(sr, 0.3, dtype=np.float32)
    blip = np.zeros(int(0.1 * sr), dtype=np.float32)
    assert gigaam.find_silences(np.concatenate([loud, blip, loud])) == []


def test_find_silences_on_audio_shorter_than_its_window_is_empty() -> None:
    assert gigaam.find_silences(np.zeros(10, dtype=np.float32)) == []


# ------------------------------------------------------------------ audio
def test_quantise_puts_the_audio_through_the_reference_int16_waist() -> None:
    """`giga_core.read_wav` divides int16 by 32768 because ffmpeg hands it a pcm_s16le
    wav, so the quantisation is part of the pipeline the model was measured on -- not an
    artefact of reading files. Skipping it would make a live transcript and a benchmark
    one incomparable."""
    x = np.array([0.0, 1.0, -1.0, 1e-6], dtype=np.float32)
    out = gigaam._quantise(x)
    assert out.dtype == np.float32
    assert out[0] == 0.0
    assert abs(out[1] - 32767 / 32768) < 1e-6
    # 1e-6 is below one int16 step and is quantised away, which is the point.
    assert out[3] == 0.0


def test_quantise_clips_rather_than_wrapping() -> None:
    out = gigaam._quantise(np.array([5.0, -5.0], dtype=np.float32))
    assert out[0] > 0 and out[1] < 0


def test_features_produce_the_shape_the_encoder_wants() -> None:
    model_cfg = {"preprocessor": {"features": 64, "sample_rate": 16000, "n_fft": 320,
                                  "win_length": 320, "hop_length": 160, "center": False}}
    features = gigaam.Features(model_cfg)
    out = features(np.zeros(16000, dtype=np.float32))
    assert out.shape[0] == 1 and out.shape[1] == 64
    assert out.dtype == np.float32
    assert out.shape[2] == features.out_len(16000)


# ------------------------------------------------------------------ the engine surface
def test_an_unloaded_engine_refuses_to_transcribe() -> None:
    engine = gigaam.Engine()
    assert engine.ready is False
    with pytest.raises(RuntimeError, match="not loaded"):
        engine.transcribe(np.zeros(1000, dtype=np.float32))


def test_unloading_an_engine_that_never_loaded_is_a_no_op() -> None:
    assert gigaam.Engine().unload() is False


def test_an_override_is_refused_rather_than_ignored() -> None:
    """This model has no decoding parameters at all -- no beam, no temperature, no
    hotwords -- so a caller that believes it configured something is told it did not,
    which is the same rule `asr.Engine.effective_options` follows for an unknown key."""
    engine = gigaam.Engine()
    with pytest.raises(ValueError, match="no overridable"):
        engine.effective_options({"temperature": 0.0})


def test_effective_options_name_the_engine_and_where_its_weights_are() -> None:
    options = gigaam.Engine().effective_options()
    assert options["engine"] == gigaam.NAME
    assert options["device"] == "cpu"
    assert options["model_name"] == gigaam.MODEL_NAME
    assert "model_dir" in options


def test_load_says_which_files_are_missing_rather_than_failing_inside_onnx(
        tmp_path, monkeypatch) -> None:
    from pushtotalk import settings

    monkeypatch.setattr(settings, "effective_gigaam_model_dir",
                        lambda *a, **k: (str(tmp_path / "nope"), "test"))
    with pytest.raises(FileNotFoundError, match="not usable"):
        gigaam.Engine().load()
