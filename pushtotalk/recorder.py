"""Microphone capture, in-process.

The AutoHotkey version spawned ffmpeg on a DirectShow device and stopped it with
`taskkill /F`, which threw away roughly 0.46 s of buffered audio every time -- the
reason `-flush_packets 1` and a 400 ms tail were both needed. Capturing here means the
stream simply stops: nothing is lost, there is no process to kill and no file to wait
for a handle on.

Sample-rate negotiation is not optional. WASAPI in shared mode refuses a rate the
endpoint is not configured for -- measured on this machine: 16 kHz is rejected on the
WASAPI device (endpoint runs at 44.1 kHz) and accepted on DirectSound and MME. So the
requested rate is tried first and, if refused, the device's own rate is used and the
result is resampled with swresample (via PyAV) instead of relying on the driver.
"""

from __future__ import annotations

import logging
import math
import threading

import av
import numpy as np
import sounddevice as sd

from . import winapi as W

log = logging.getLogger(__name__)


class DeviceNotFound(RuntimeError):
    pass


class MicNotConfigured(DeviceNotFound):
    """No microphone has ever been chosen -- distinct from DeviceNotFound so a caller
    that wants to tell "nothing configured yet" (a fresh machine, informational) apart
    from "configured, but that device is gone" (a real mismatch, an error) can catch this
    first. Existing `except DeviceNotFound` call sites keep working unchanged."""


def input_devices() -> list[dict]:
    """Every input device, annotated with its host API name."""
    out = []
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] > 0:
            out.append(
                {
                    "index": index,
                    "name": device["name"],
                    "api": sd.query_hostapis(device["hostapi"])["name"],
                    "channels": device["max_input_channels"],
                    "default_samplerate": device["default_samplerate"],
                }
            )
    return out


def display_name(name: str) -> str:
    """The device name on one line.

    Not cosmetic: a Bluetooth headset on this machine is called
    "Headset (@System32\\drivers\\bthhfenum.sys,#2;%1 Hands-Free%0\\r\\n;(JBL T460BT))"
    -- with a real CR/LF in the middle, which breaks a table row and a one-line report.
    Only the *display* is folded; what gets stored and matched is the exact name Windows
    reports, or the substring match against it would stop working.
    """
    return " ".join(name.split())


def describe_devices() -> str:
    lines = ["Input devices (the microphone setting matches on a substring):", ""]
    for device in input_devices():
        lines.append(
            f"  [{device['index']:>2}] {display_name(device['name'])}\n"
            f"       api={device['api']}  channels={device['channels']}  "
            f"default={device['default_samplerate']:.0f} Hz"
        )
    return "\n".join(lines)


def _matches(device_name: str, wanted: str) -> bool:
    """Substring match, tolerant of MME's 31-character name truncation.

    MME reports "Microphone (High Definition Aud" for the device DirectShow and WASAPI
    call "Microphone (High Definition Audio Device)", so a plain `in` test in one
    direction is not enough.
    """
    a, b = device_name.lower(), wanted.lower()
    return b in a or a in b


def _rank(api: str, host_api_order: tuple[str, ...]) -> int:
    try:
        return host_api_order.index(api)
    except ValueError:
        return len(host_api_order)


def resolve(mic: str | None, host_api_order: tuple[str, ...]) -> dict:
    """The device this program will actually open for `mic`.

    Several entries can match one name -- the same microphone is exposed once per host
    API -- so the winner is the one highest in `host_api_order`.

    `mic=None` raises `MicNotConfigured` before any substring matching runs. This is not
    just a friendlier message: an empty or missing name must never be allowed to reach
    `_matches`, where it would match *every* device rather than none.
    """
    if mic is None:
        raise MicNotConfigured(
            "no microphone is configured yet "
            "(Ctrl+Alt+M or `ptt mic` chooses one, `ptt devices` lists what is available)"
        )
    candidates = [d for d in input_devices() if _matches(d["name"], mic)]
    if not candidates:
        raise DeviceNotFound(
            f"no input device matches {mic!r} "
            f"(Ctrl+Alt+M chooses one, `ptt devices` lists what is available)"
        )
    return min(candidates, key=lambda device: _rank(device["api"], host_api_order))


def physical_devices(host_api_order: tuple[str, ...]) -> list[dict]:
    """One entry per *microphone*, not one per PortAudio device.

    The same jack shows up three times -- WASAPI, DirectSound and MME -- and offering
    all three in a chooser would be offering the same microphone three times. The host
    API is not the user's decision anyway: `resolve()` picks it by `host_api_order`, so
    what is stored is a name and the API follows from it.

    Entries are folded together with the same tolerant match `resolve()` uses, so MME's
    truncated "Microphone (High Definition Aud" lands on the same microphone as the full
    name -- and the longest spelling seen is the one shown. The known cost of that
    tolerance: two devices whose names are a prefix of one another would fold into one.
    """
    groups: list[dict] = []
    for device in sorted(input_devices(), key=lambda d: (-len(d["name"]), d["index"])):
        for group in groups:
            if _matches(device["name"], group["name"]):
                group["apis"].append(device["api"])
                break
        else:
            groups.append({"name": device["name"], "apis": [device["api"]]})

    for group in groups:
        # The device that would really be opened, so the chooser shows the rate and
        # channel count of the stream the app is going to get.
        chosen = resolve(group["name"], host_api_order)
        group |= {
            "index": chosen["index"],
            "api": chosen["api"],
            "channels": chosen["channels"],
            "default_samplerate": chosen["default_samplerate"],
            "apis": sorted(set(group["apis"]),
                           key=lambda api: _rank(api, host_api_order)),
        }
    return sorted(groups, key=lambda g: (_rank(g["api"], host_api_order), g["name"]))


def negotiate(device: dict, target_rate: int) -> tuple[int, int]:
    """Return (samplerate, channels) the device will actually accept.

    WASAPI in shared mode refuses a rate the endpoint is not configured for, so the
    requested rate is tried first and the device's own rate is the fallback; the caller
    resamples what it gets.
    """
    rates = [target_rate, int(device["default_samplerate"])]
    channel_options = [1, min(2, device["channels"])]
    for rate in rates:
        for channels in channel_options:
            try:
                sd.check_input_settings(
                    device=device["index"], channels=channels,
                    samplerate=rate, dtype="float32",
                )
            except Exception:
                continue
            return rate, channels
    raise DeviceNotFound(
        f"{device['name']!r} ({device['api']}) accepted neither "
        f"{target_rate} Hz nor its own {device['default_samplerate']:.0f} Hz"
    )


class _LevelAccumulator:
    """Two numbers and a peak, summed per capture block and read back as a window.

    Both meters in this module want the same thing and neither can afford the naive
    version: re-running `rms()` over everything captured so far would walk a buffer that
    grows to a minute of audio, once per tick. Accumulating in the callback instead makes
    a read O(1) whatever the recording's length.

    Deliberately *not* locked itself -- each owner already has a lock protecting the rest
    of its state (`Recorder._lock` also guards `_blocks`), and a second lock around the
    same two calls would only add a way to take them in the wrong order. Call `add()` and
    `take()` with the owner's lock held.

    The arithmetic sits inside the lock rather than in front of it, which the chooser's
    meter used to avoid: one `np.sum` plus one `np.max` over a capture block measured
    5.2 us at 160 samples (10 ms at 16 kHz) and 9.6 us at 4410 on this machine, so the
    hold is far too short to matter to a reader ticking at 10 Hz, and nowhere near the
    PortAudio callback's own budget.
    """

    __slots__ = ("_sum_squares", "_samples", "_peak")

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._sum_squares = 0.0
        self._samples = 0
        self._peak = 0.0

    def add(self, block) -> None:
        data = np.asarray(block, dtype=np.float32)
        self._sum_squares += float(np.sum(np.square(data, dtype=np.float64)))
        self._samples += data.size
        if data.size:
            self._peak = max(self._peak, float(np.max(np.abs(data))))

    def take(self) -> tuple[float, float] | None:
        """(rms, peak) since the last take(), or None if no block arrived at all.

        The None is what lets a caller tell "the stream has delivered nothing yet" from
        "the stream delivered digital silence" -- two states a bare (0.0, 0.0) conflates.
        Whether that distinction is worth acting on is the caller's decision:
        `LevelMonitor.read()` flattens it, `Recorder.read_level()` passes it on.
        """
        total, count, peak = self._sum_squares, self._samples, self._peak
        self.reset()
        if count == 0:
            return None
        return math.sqrt(total / count), peak


class Recorder:
    """One microphone, opened on demand. Not reentrant: one recording at a time."""

    def __init__(self, mic: str | None, sample_rate: int,
                host_api_order: tuple[str, ...]) -> None:
        self._mic = mic
        self._target_rate = sample_rate
        self._host_api_order = host_api_order
        self._lock = threading.Lock()
        self._blocks: list[np.ndarray] = []
        self._level = _LevelAccumulator()
        self._stream: sd.InputStream | None = None
        self._overflows = 0
        self._device_rate = sample_rate
        self._channels = 1

    # ------------------------------------------------------------------ device
    @property
    def mic(self) -> str | None:
        return self._mic

    def set_mic(self, mic: str | None) -> None:
        """Point at another microphone from the next capture on.

        Deliberately safe to call at any time: the device is resolved inside `start()`,
        so this cannot disturb a capture that is already running -- the utterance being
        recorded finishes on the device it started on.
        """
        self._mic = mic

    def resolve_device(self) -> dict:
        return resolve(self._mic, self._host_api_order)

    def _negotiate(self, device: dict) -> tuple[int, int]:
        return negotiate(device, self._target_rate)

    # ------------------------------------------------------------------ capture
    def _callback(self, indata, frames, time_info, status) -> None:
        # Runs on the PortAudio thread. Copy and return -- anything slow here shows up
        # as dropped input.
        if status:
            self._overflows += 1
        with self._lock:
            self._blocks.append(indata.copy())
            self._level.add(indata)

    def read_level(self) -> tuple[float, float] | None:
        """(rms, peak) since the previous read_level(), then start a fresh window.

        `None` means no block has arrived since the last call -- the stream is open but
        has produced nothing yet (the first ~100 ms of a recording), or is producing
        nothing at all. A block of zeros returns (0.0, 0.0), not None.

        That distinction is why this is not `LevelMonitor.read()`, which returns
        (0.0, 0.0) for both and is right to: someone watching the chooser's bar cannot
        act on the difference between "silent" and "not started yet". Here both callers
        can. The OSD draws no bar at all until real data exists, rather than a fake empty
        one, and the silence warning must not count a tick that measured nothing as a
        tick that measured silence -- an absence of measurement is not a measurement of
        absence.

        Cheap enough to call on a 100 ms timer for the whole recording: the work was done
        one block at a time in the callback, so this is a lock, three reads and a sqrt.
        """
        with self._lock:
            return self._level.take()

    def start(self) -> None:
        # WASAPI is COM-based and PortAudio leaves the apartment to the caller, so a
        # capture started from a worker thread fails without this. See ensure_com().
        W.ensure_com()
        device = self.resolve_device()
        rate, channels = self._negotiate(device)
        self._device_rate, self._channels = rate, channels
        self._blocks = []
        self._overflows = 0
        self._level.reset()
        self._stream = sd.InputStream(
            device=device["index"], channels=channels, samplerate=rate,
            dtype="float32", callback=self._callback,
        )
        self._stream.start()
        log.info("recording on [%d] %s (%s) at %d Hz, %d ch",
                 device["index"], device["name"], device["api"], rate, channels)

    def stop(self) -> np.ndarray:
        """Stop and return the capture as float32 mono at the configured rate."""
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        with self._lock:
            blocks, self._blocks = self._blocks, []
        if not blocks:
            return np.zeros(0, dtype=np.float32)
        if self._overflows:
            log.warning("%d input overflow(s) during capture", self._overflows)

        audio = np.concatenate(blocks, axis=0)
        if audio.ndim > 1 and audio.shape[1] > 1:
            audio = audio.mean(axis=1)
        audio = np.ascontiguousarray(audio.reshape(-1), dtype=np.float32)
        if self._device_rate != self._target_rate:
            audio = _resample(audio, self._device_rate, self._target_rate)
        return audio

    def abort(self) -> None:
        """Discard a recording in progress without returning the audio."""
        try:
            self.stop()
        except Exception:
            log.exception("aborting the capture failed")


def _resample(audio: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """High-quality rate conversion through swresample."""
    resampler = av.AudioResampler(format="flt", layout="mono", rate=target_rate)
    frame = av.AudioFrame.from_ndarray(audio.reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate = source_rate
    frame.pts = 0
    chunks = [f.to_ndarray().reshape(-1) for f in resampler.resample(frame)]
    chunks += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def rms(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))


def dbfs(level: float, floor_db: float = -100.0) -> float:
    """A 0..1 amplitude as dBFS, with digital silence pinned to `floor_db`.

    Straight 20*log10 returns -inf for a block of zeros, which is true and useless: it
    cannot be drawn, compared or formatted. Silence is the normal state of a level meter
    between words, so the floor is part of the measurement rather than a special case at
    every call site.
    """
    if level <= 0.0:
        return floor_db
    return max(floor_db, 20.0 * math.log10(level))


class SilenceTracker:
    """True once the level has stayed continuously under `threshold` for `window_ms`.

    The point is to notice a dead input *while* it is being dictated into, rather than
    after the whole utterance has been spoken and decoded -- the incident this comes from
    was a minute of speech into a muted microphone, answered only by "no audio captured"
    at the end.

    It reports and nothing more. The `MIN_RMS` check at the end of a recording stays the
    authoritative word on whether anything was captured, and nothing here may cancel a
    recording: "quiet speech" and "dead mic" are only told apart at that same threshold,
    so a false auto-cancel would lose a real dictation, which is worse than a warning
    that turns out to be wrong.

    No clock of its own -- `now` (monotonic seconds) is passed in, so the caller's own
    tick drives it and the tests do not have to sleep through a five-second window.
    Thresholds are arguments rather than reads of `cfg.MIN_RMS`/`cfg.SILENCE_WARNING_MS`
    for the same reason: testable without monkeypatching config.
    """

    def __init__(self, threshold: float, window_ms: float) -> None:
        self._threshold = threshold
        self._window_s = window_ms / 1000.0
        self._since: float | None = None

    def update(self, level: float | None, now: float) -> bool:
        """Feed one level sample (or `None` for "no measurement"); return the verdict.

        `None` -- `Recorder.read_level()` reporting that no capture block arrived at all
        in that window -- can *start* a run but can never *clear* one. The asymmetry is
        the point, and it is what makes the two failures this has to tell apart both come
        out right:

        * A single missed window between real blocks is not evidence that sound came
          back, so it must not clear a run -- and it cannot raise a warning on its own
          either, because the very next above-threshold sample clears whatever run it
          started. Every recording opens with one such tick (the stream really does
          deliver nothing for its first ~40 ms, measured), and no live microphone can
          reach the end of the window through them.
        * A stream that opens and then delivers *nothing at all* is the most complete
          form of "nothing is being captured" there is, and an earlier version of this
          class -- which refused to start a run on a `None`, on the reasoning that an
          absence of measurement is not a measurement of absence -- was silent for
          exactly that case while warning about the milder one (a muted device, which
          does deliver blocks, of zeros). That is the wrong way round for a warning whose
          whole purpose is to notice a dead input early, so `None` starts a run now.
        """
        if level is not None and level >= self._threshold:
            # Sound came back: the run is broken, and a warning already on screen has to
            # clear itself rather than sit there stale after real speech resumes.
            self._since = None
        elif self._since is None:
            # A silent sample, or no sample at all -- see the asymmetry above.
            self._since = now
        return self._since is not None and now - self._since >= self._window_s

    def reset(self) -> None:
        """Forget the current run -- the caller starts a new recording."""
        self._since = None


class QuietInputTracker:
    """True once `window_ms` has passed and *nothing since this recording began* has
    reached `threshold`.

    `SilenceTracker` above asks "has the input gone quiet?" and answers it over a sliding
    window. That question has a blind spot, found the hard way on 2026-08-31: an input
    that is not dead but is not carrying the speaker either -- a Bluetooth speaker's
    microphone endpoint delivering a flat 59 Hz mains floor at -48 dBFS, 20x above
    `MIN_RMS` -- clears the sliding window on every single tick and can be dictated into
    for twelve seconds without a word of warning. This class asks the other question:
    has the input, at any point in this recording, been as loud as a microphone with
    somebody talking into it?

    **Latching, not sliding, and that distinction is the whole measurement.** Four
    sliding-window candidates (loudest window, spread, robust spread, peak-over-median)
    were backtested over the archive and every one of them overlapped real speech,
    because during a pause in a real dictation the input *is* just the noise floor and
    there is nothing in those five seconds to tell apart. Asked as "has it *ever* been
    loud", the same corpus separates: over 249 archived dictations, one showed a spurious
    warning. See BACKLOG item 12 for the full sweep.

    So a pause mid-sentence cannot raise this -- the speech before it already proved the
    input is alive -- and once it is cleared it stays cleared for the rest of the
    recording. A `None` (no capture block in that window at all) is simply not a sample:
    it cannot make the input look live, and it does not need to raise anything on its
    own, because an input that delivers nothing never reaches `threshold` either.

    **The separation the paragraph above claims was smaller than it looked, and the
    threshold was corrected on 2026-09-07 -- see MIN_SPEECH_RMS.** The original figures
    compared a *peak* level for real speech against an *RMS* level for the dead capture,
    and this class only ever sees RMS: at the old 0.01 one real archived dictation in
    three raised the warning. What survives the correction is the latching *shape* --
    still the only formulation that beat the sliding-window family -- not the level it
    was set at. The dead-input case that prompted the class is no longer covered, because
    no RMS threshold separates it from quiet speech.

    It reports and nothing more, exactly like `SilenceTracker`: nothing here may cancel
    or discard a recording. That constraint is why a level this close to speech is
    acceptable at all -- the cost of being wrong is a red banner that clears itself the
    moment a loud enough sample arrives, not a lost dictation.
    """

    def __init__(self, threshold: float, window_ms: float) -> None:
        self._threshold = threshold
        self._window_s = window_ms / 1000.0
        self._started: float | None = None
        self._was_loud = False

    def update(self, level: float | None, now: float) -> bool:
        """Feed one level sample (or `None`), return the verdict."""
        if self._started is None:
            # The first tick of the recording, ~one interval in. Timing the window from
            # here rather than from a clock the caller would have to pass in separately.
            self._started = now
        if level is not None and level >= self._threshold:
            self._was_loud = True
        return not self._was_loud and now - self._started >= self._window_s

    def reset(self) -> None:
        """Forget everything -- the caller starts a new recording."""
        self._started = None
        self._was_loud = False


class LevelMonitor:
    """An input stream opened purely to watch the needle move.

    Separate from `Recorder` on purpose: it keeps no audio (only the loudest sample and
    the running sum of squares since the last read), it survives a device that refuses
    to open by reporting `error` instead of raising, and it can therefore be pointed at
    every device in a list one after another while someone clicks through them.

    Opening a second stream on a microphone that is already recording is fine on WASAPI
    shared mode -- which is what makes it safe to leave the chooser open while dictating.
    """

    def __init__(self, mic: str, sample_rate: int, host_api_order: tuple[str, ...]) -> None:
        self._mic = mic
        self._target_rate = sample_rate
        self._host_api_order = host_api_order
        self._lock = threading.Lock()
        self._level = _LevelAccumulator()
        self._stream: sd.InputStream | None = None
        self.device: dict | None = None
        self.error: str | None = None

    def start(self) -> bool:
        """True if the meter is live. On failure `error` says why, in words meant for
        the window rather than for the log."""
        # The chooser renders on its own thread, and WASAPI is COM-based: without this
        # the stream fails with a host error naming an API that is not even in use.
        W.ensure_com()
        try:
            device = resolve(self._mic, self._host_api_order)
            rate, channels = negotiate(device, self._target_rate)
            stream = sd.InputStream(
                device=device["index"], channels=channels, samplerate=rate,
                dtype="float32", blocksize=0, callback=self._callback,
            )
            stream.start()
        except DeviceNotFound as exc:
            self.error = str(exc)
            return False
        except Exception as exc:  # noqa: BLE001 -- PortAudio raises its own types
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("level meter could not open %r: %s", self._mic, exc)
            return False
        self.device, self._stream, self.error = device, stream, None
        log.info("level meter on [%d] %s (%s) at %d Hz, %d ch",
                 device["index"], device["name"], device["api"], rate, channels)
        return True

    def _callback(self, indata, frames, time_info, status) -> None:
        # PortAudio's thread: accumulate two numbers and return.
        with self._lock:
            self._level.add(indata)

    def read(self) -> tuple[float, float]:
        """(rms, peak) since the previous read, then start a fresh window.

        Returning (0, 0) when no block has arrived yet is correct: a stream that is
        open but silent and a stream that has not delivered anything look the same to
        someone watching a bar, and both mean "nothing is coming in". That is why the
        shared accumulator's None is flattened here and passed on unchanged by
        `Recorder.read_level()` -- the chooser has nothing to do with the difference.
        """
        with self._lock:
            window = self._level.take()
        return (0.0, 0.0) if window is None else window

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            stream.stop()
            stream.close()
        except Exception:
            log.exception("closing the level meter stream failed")
