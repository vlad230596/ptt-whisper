"""Local-loopback IPC between a running PushToTalk instance and the review window
(`ptt review`), in both directions.

**review -> app** (`serve`/`try_transcribe`/`send_apply`): two requests now share this
one port, told apart by the header's `op`. `"decode"` (the original, and what a header
with no `op` at all means) decodes through the *already-loaded* model in a running
PushToTalk instance instead of loading a second copy of large-v3 into VRAM every time
the review window opens standalone. `"apply"` hands a corrected string back to the app
so it can paste it over the text it last pasted -- the closing half of F2's repair loop,
see app.py's `_handle_review_apply` and CLAUDE.md's "F2 arms the last paste".

**app -> review, the command channel** (`serve_commands`/`send_command`): F2 and the tray
item say "show yourself" to a review process that is already built and merely hidden,
which is what makes the window appear instantly instead of costing a fresh process.
"Nothing is listening" is a normal answer here too, not an error -- but it is no longer
how `app.py` learns there is no review process yet. It asks a named mutex instead
(`winapi.mutex_exists`), because on the owner's machine a connect to a closed loopback
port is not refused for ~2.01 s, and that answer was being waited for twice on every cold
open. Everything here still degrades to None on a refusal; it just is not the question
any more. The
two servers live in different processes and so have different ports (config.py's
REVIEW_IPC_PORT and REVIEW_UI_PORT).

Try-then-fall-back on both sides, by design: review.py's own invariant is that it never
*depends* on a background instance being alive (CLAUDE.md / review.py's module docstring,
"no dependency on a running background instance"), so a missing or unreachable server
here is a normal, expected state -- `try_transcribe()` returns None rather than raising,
and the caller's fallback is a plain `if result is None`. The server side is equally
non-fatal: a bind failure (port already in use, an odd permissions setup) is something
`app.py` logs and shrugs off, because live dictation must never depend on this either.

Loopback-only (127.0.0.1, never 0.0.0.0 -- see config.py's REVIEW_IPC_HOST) and stdlib
only (`socket`, `struct`, `json`): no pywin32, no new dependency, and nothing bound here
can be reached from outside this machine or trigger a Windows Firewall prompt.

**Every `Engine.transcribe()` call this reaches still runs on the main app's own worker
thread**, not on the socket-accept thread -- `engine_call` is supplied by `app.py` and is
free to hop threads internally (see `App._handle_review_decode`). This module knows
nothing about that; it only knows how to move bytes across the wire.

Wire format, one request per connection (requests are rare and manual -- there is no
reason to keep a connection open between them): a 4-byte big-endian length prefix, a
UTF-8 JSON header, then -- for a decode request only -- the raw little-endian float32 PCM
audio the header's `n_samples` describes. A response carries no audio, just the header:
`{"ok": True, "text": ..., "raw_text": ..., "asr_ms": ..., "effective_options": {...}}`
or `{"ok": False, "error": "..."}`.

**`op` defaults to `"decode"` so the two directions of version skew both fail safely.**
An older review window sends no `op` and is read exactly as before. A newer one sending
`op="apply"` to an *older* app deliberately omits `n_samples` -- that server raises a
`KeyError`, drops the connection, and `send_apply` reports "nothing listening" rather
than the alternative: an `n_samples: 0` that an old server would happily hand to the
engine as an empty decode and answer `ok`, which would read as a successful apply that
never happened.
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import threading
from typing import Any, Callable

import numpy as np

from . import config as cfg

log = logging.getLogger(__name__)

_LEN = struct.Struct(">I")
# Small: connections are one-shot and sequential by nature (review's own Run button
# only ever has one decode in flight), not a real listen queue.
_BACKLOG = 2

# What the header's `op` may be. Absent means DECODE: that is what every review window
# built before the apply request sent, and reading such a header as anything else would
# turn an old peer's decode into an unknown-op error.
OP_DECODE = "decode"
OP_APPLY = "apply"
OPS = (OP_DECODE, OP_APPLY)

# (audio, overrides) -> a JSON-serialisable response dict, already shaped as either the
# success or the {"ok": False, "error": ...} failure -- see app.py's
# App._handle_review_decode, the only real implementation.
EngineCall = Callable[["np.ndarray", dict], dict]

# text -> the same shape of response dict. app.py's App._handle_review_apply: paste this
# string over the text this process last pasted, in the window it went into. Optional --
# `serve(..., apply_call=None)` answers an apply request with a plain refusal, which is
# what keeps this module usable by anything that only wants the decode half.
ApplyCall = Callable[[str], dict]


def _send(sock: socket.socket, header: dict, payload: bytes = b"") -> None:
    body = json.dumps(header).encode("utf-8")
    sock.sendall(_LEN.pack(len(body)))
    sock.sendall(body)
    if payload:
        sock.sendall(payload)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("connection closed mid-frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _recv_header(sock: socket.socket) -> dict:
    (length,) = _LEN.unpack(_recv_exact(sock, 4))
    header = json.loads(_recv_exact(sock, length).decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError(f"expected a JSON object, got {header!r}")
    return header


# ------------------------------------------------------------------ server (app.py)
class Server:
    """A bound, listening socket plus its accept-loop thread. `port` is the real bound
    port -- read it back after `serve(..., port=0)` for an OS-assigned one, which is what
    tests want; the running app always passes a fixed port."""

    def __init__(self, sock: socket.socket, thread: threading.Thread) -> None:
        self._sock = sock
        self.thread = thread
        self.port = sock.getsockname()[1]

    def close(self) -> None:
        """Stop accepting; unblocks the accept loop, which then exits on its own."""
        self._sock.close()


def serve(engine_call: EngineCall, host: str, port: int,
          apply_call: ApplyCall | None = None) -> Server:
    """Bind, listen, and start the accept loop on a daemon thread.

    Raises `OSError` synchronously (bind/listen happen before the thread starts) so the
    caller can decide whether that is fatal -- for the main app it is not, see
    `app.py`'s `App.run()`.

    `apply_call` is optional: without one, an apply request is answered with a refusal
    instead of being served.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # No SO_REUSEADDR: on Windows it does not mean what it means on POSIX -- it can
        # let a second process silently bind the same port a listener is already using,
        # instead of raising. That would defeat the one thing app.py actually wants from
        # a bind failure here: a clear, loud "something's already on this port."
        sock.bind((host, port))
        sock.listen(_BACKLOG)
    except OSError:
        sock.close()
        raise
    thread = threading.Thread(target=_accept_loop, args=(sock, engine_call, apply_call),
                              name="review-ipc", daemon=True)
    thread.start()
    return Server(sock, thread)


def _accept_loop(sock: socket.socket, engine_call: EngineCall,
                 apply_call: ApplyCall | None = None) -> None:
    log.info("review-ipc: listening on %s", sock.getsockname())
    while True:
        try:
            conn, _addr = sock.accept()
        except OSError:
            log.info("review-ipc: listening socket closed")
            return
        try:
            _handle_one(conn, engine_call, apply_call)
        except Exception:  # noqa: BLE001 -- one bad request must not kill the server
            log.exception("review-ipc: request failed")
        finally:
            conn.close()


def _handle_one(conn: socket.socket, engine_call: EngineCall,
                apply_call: ApplyCall | None = None) -> None:
    header = _recv_header(conn)
    op = str(header.get("op") or OP_DECODE)
    if op == OP_APPLY:
        _handle_apply(conn, header, apply_call)
        return
    if op != OP_DECODE:
        _send(conn, {"ok": False, "error": f"unknown op {op!r}"})
        return
    n_samples = int(header["n_samples"])
    audio = np.frombuffer(_recv_exact(conn, n_samples * 4), dtype="<f4").copy()
    try:
        result = engine_call(audio, header.get("overrides") or {})
    except Exception as exc:  # noqa: BLE001 -- reported to the client, not raised here
        log.exception("review-ipc: engine_call failed")
        result = {"ok": False, "error": str(exc)}
    _send(conn, result)


def _handle_apply(conn: socket.socket, header: dict,
                  apply_call: ApplyCall | None) -> None:
    """The `op="apply"` half of `_handle_one`. No audio follows an apply header, so this
    must not read any -- doing so would block until the client gave up."""
    if apply_call is None:
        _send(conn, {"ok": False, "error": "this instance cannot apply text"})
        return
    try:
        result = apply_call(str(header.get("text") or ""))
    except Exception as exc:  # noqa: BLE001 -- reported to the client, not raised here
        log.exception("review-ipc: apply_call failed")
        result = {"ok": False, "error": str(exc)}
    _send(conn, result)


# ------------------------------------------------------------------ commands (review.py)
# What `send_command` may ask for. "show" and "hide" say what they do; "toggle" leaves the
# decision to the review process, which is the only one that can see whether its window is
# in front right now -- F2 is a toggle, and asking over the wire "are you visible?" and
# then deciding here would be two round trips and a race.
# "archived" is the one the app sends without anybody asking for a window: a dictation
# has just been written to dataset/, and a review process that is up should fold it in
# rather than find out at its next show. It carries the stem and changes nothing about
# whether the window is visible -- see review.py's `_on_archived`.
COMMANDS = ("show", "hide", "toggle", "cleanup", "archived")

# (command, payload dict) -> a JSON-serialisable response dict. review.py's implementation
# only ever queues the command for its render thread and answers immediately: nothing the
# UI does may happen on this thread (Dear PyGui is not thread-safe), and nothing the
# caller wants to know has to wait for the frame that acts on it.
CommandCall = Callable[[str, dict], dict]


def serve_commands(command_call: CommandCall, host: str, port: int) -> Server:
    """Bind, listen, and start the accept loop on a daemon thread. Raises `OSError`
    synchronously on a failed bind, exactly like `serve` -- for review.py a taken port
    means another review process already owns the window, which it handles by handing
    over to that one rather than by starting a second."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        sock.listen(_BACKLOG)
    except OSError:
        sock.close()
        raise
    thread = threading.Thread(target=_command_accept_loop, args=(sock, command_call),
                              name="review-ui", daemon=True)
    thread.start()
    return Server(sock, thread)


def _command_accept_loop(sock: socket.socket, command_call: CommandCall) -> None:
    log.info("review-ui: listening on %s", sock.getsockname())
    while True:
        try:
            conn, _addr = sock.accept()
        except OSError:
            log.info("review-ui: listening socket closed")
            return
        try:
            _handle_one_command(conn, command_call)
        except Exception:  # noqa: BLE001 -- one bad request must not kill the server
            log.exception("review-ui: request failed")
        finally:
            conn.close()


def _handle_one_command(conn: socket.socket, command_call: CommandCall) -> None:
    header = _recv_header(conn)
    command = str(header.get("command", ""))
    if command not in COMMANDS:
        _send(conn, {"ok": False, "error": f"unknown command {command!r}"})
        return
    try:
        result = command_call(command, header)
    except Exception as exc:  # noqa: BLE001 -- reported to the client, not raised here
        log.exception("review-ui: command_call failed")
        result = {"ok": False, "error": str(exc)}
    _send(conn, result)


def send_command(command: str, *, host: str, port: int, timeout: float,
                 **payload: Any) -> dict | None:
    """Ask a running review process to show or hide itself.

    None means there is nothing listening (or it failed to answer) -- the caller's cue to
    spawn a review process rather than an error to report. Never raises, same contract as
    `try_transcribe`.
    """
    if command not in COMMANDS:
        raise ValueError(f"unknown command {command!r}")
    try:
        with _connect(host, port, timeout) as sock:
            _send(sock, {"command": command, **payload})
            response = _recv_header(sock)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        log.info("review-ui: no review window listening (%s)", exc)
        return None
    return response


def _connect(host: str, port: int, timeout: float) -> socket.socket:
    """Connect, then hand the socket over with `timeout` for the exchange itself.

    Two timeouts rather than one, because they bound two unrelated things. Accepting a
    loopback connection takes 0-4 ms whoever is listening, so waiting a decode's 120 s
    for one is only ever waiting to find out that nobody is; the *answer* is what may
    legitimately take that long. Splitting them costs one line and turns "PushToTalk is
    not running" from a two-second stall into half a second -- and the callers that care
    about it most do not even get here any more, because they ask
    `winapi.mutex_exists` first.
    """
    sock = socket.create_connection((host, port), timeout=cfg.REVIEW_CONNECT_TIMEOUT_SEC)
    sock.settimeout(timeout)
    return sock


# ------------------------------------------------------------------ client (review.py)
def send_apply(text: str, *, host: str, port: int, timeout: float) -> dict | None:
    """Ask a running instance to paste `text` over the text it last pasted.

    None means there is nothing listening, or it could not be reached -- the review
    window's cue to say "PushToTalk is not running" rather than an error to raise. Unlike
    `try_transcribe`, a *refusal* (`{"ok": False, ...}`) is returned as-is: the reason is
    the whole message the person needs ("a dictation is in progress", "the target window
    is gone"), and there is no local fallback to hide it behind.

    No `n_samples` in the header, deliberately -- see the module docstring on version
    skew.
    """
    try:
        with _connect(host, port, timeout) as sock:
            _send(sock, {"op": OP_APPLY, "text": text})
            response = _recv_header(sock)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        log.info("review-ipc: no instance to apply through (%s)", exc)
        return None
    return response


def try_transcribe(
    audio: "np.ndarray", overrides: dict, *, host: str, port: int, timeout: float,
) -> dict | None:
    """Ask a running instance's already-loaded model to decode `audio`.

    None on any failure to reach or use it -- not running, connection refused, timed
    out, a malformed reply -- so the caller's fallback is a plain `if result is None`.
    Never raises: every failure mode here is "no shared engine available", not an error
    worth surfacing on its own.
    """
    try:
        with _connect(host, port, timeout) as sock:
            header = {"op": OP_DECODE, "overrides": overrides, "n_samples": len(audio)}
            _send(sock, header, np.asarray(audio, dtype="<f4").tobytes())
            response = _recv_header(sock)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        log.info("review-ipc: no shared engine available (%s)", exc)
        return None
    if not response.get("ok"):
        log.info("review-ipc: shared engine declined: %s", response.get("error"))
        return None
    return response
