"""reviewipc.py's wire protocol and try-then-fall-back contract -- a real loopback
socket (127.0.0.1, an OS-assigned port), no mocking of `socket` itself: this is exactly
what the review window and the main app actually do to each other.
"""

from __future__ import annotations

import socket

import numpy as np
import pytest

from pushtotalk import reviewipc


@pytest.fixture
def audio() -> np.ndarray:
    return np.linspace(-1.0, 1.0, 1600, dtype=np.float32)


def test_round_trip_reaches_the_engine_call_and_returns_its_result(audio) -> None:
    received = []

    def engine_call(got_audio, overrides):
        received.append((got_audio, overrides))
        return {"ok": True, "text": "hello", "raw_text": None, "asr_ms": 12.3,
                "effective_options": {"compute_type": "float16"}}

    server = reviewipc.serve(engine_call, "127.0.0.1", 0)
    try:
        result = reviewipc.try_transcribe(
            audio, {"speech_pad_ms": 600}, host="127.0.0.1", port=server.port,
            timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)

    assert result == {"ok": True, "text": "hello", "raw_text": None, "asr_ms": 12.3,
                      "effective_options": {"compute_type": "float16"}}
    assert len(received) == 1
    got_audio, overrides = received[0]
    assert np.array_equal(got_audio, audio)
    assert overrides == {"speech_pad_ms": 600}


def test_a_declined_response_comes_back_as_none(audio) -> None:
    """The model not being ready yet is a normal, expected answer -- not an exception --
    so the caller's fallback is a plain `if result is None`."""
    server = reviewipc.serve(
        lambda a, o: {"ok": False, "error": "model not loaded yet"}, "127.0.0.1", 0)
    try:
        result = reviewipc.try_transcribe(
            audio, {}, host="127.0.0.1", port=server.port, timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert result is None


def test_an_engine_call_exception_is_reported_not_raised(audio) -> None:
    """A bad request (or a genuine decode failure) must not raise out of
    try_transcribe, and must not kill the server for the next request either."""
    def flaky(a, o):
        raise RuntimeError("boom")

    server = reviewipc.serve(flaky, "127.0.0.1", 0)
    try:
        first = reviewipc.try_transcribe(
            audio, {}, host="127.0.0.1", port=server.port, timeout=5.0)
        assert first is None
        # The accept loop must have survived the exception and be ready for another.
        second = reviewipc.try_transcribe(
            audio, {}, host="127.0.0.1", port=server.port, timeout=5.0)
        assert second is None
    finally:
        server.close()
        server.thread.join(timeout=5.0)


def test_nothing_listening_returns_none_rather_than_raising(audio) -> None:
    """The common case for standalone `ptt review`: no PushToTalk instance running at
    all. Bind-then-close to get a port nothing is listening on any more."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    result = reviewipc.try_transcribe(
        audio, {}, host="127.0.0.1", port=port, timeout=2.0)
    assert result is None


def test_close_stops_the_accept_loop(audio) -> None:
    server = reviewipc.serve(lambda a, o: {"ok": True, "text": "x", "raw_text": None,
                                           "asr_ms": 1.0, "effective_options": {}},
                             "127.0.0.1", 0)
    server.close()
    server.thread.join(timeout=5.0)
    assert not server.thread.is_alive()


def test_serve_raises_when_the_port_is_already_taken() -> None:
    holder = reviewipc.serve(lambda a, o: {"ok": True}, "127.0.0.1", 0)
    try:
        with pytest.raises(OSError):
            reviewipc.serve(lambda a, o: {"ok": True}, "127.0.0.1", holder.port)
    finally:
        holder.close()
        holder.thread.join(timeout=5.0)


# ------------------------------------------------------------------ command channel
# The opposite direction: app.py -> the review process, so F2 can raise a window that is
# already built instead of paying for a new process. Same real-socket treatment as above.
def _free_port() -> int:
    """A port nothing is listening on -- bind, read it back, close."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def test_a_command_reaches_the_handler_and_its_answer_comes_back() -> None:
    seen = []
    server = reviewipc.serve_commands(
        lambda command, payload: seen.append((command, payload)) or {"ok": True},
        "127.0.0.1", 0)
    try:
        response = reviewipc.send_command(
            "toggle", host="127.0.0.1", port=server.port, timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)

    assert response == {"ok": True}
    assert len(seen) == 1
    command, payload = seen[0]
    assert command == "toggle"
    assert payload["command"] == "toggle"


def test_an_unknown_command_is_refused_without_reaching_the_handler() -> None:
    """The wire is checked against COMMANDS on the server side too: a review process
    from a different version must answer something rather than hang."""
    calls = []
    server = reviewipc.serve_commands(lambda c, p: calls.append(c) or {"ok": True},
                                      "127.0.0.1", 0)
    try:
        with socket.create_connection(("127.0.0.1", server.port), timeout=5.0) as sock:
            reviewipc._send(sock, {"command": "self-destruct"})
            response = reviewipc._recv_header(sock)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert response["ok"] is False
    assert calls == []


def test_send_command_rejects_an_unknown_command_before_connecting() -> None:
    with pytest.raises(ValueError):
        reviewipc.send_command("self-destruct", host="127.0.0.1", port=1, timeout=0.1)


def test_no_review_process_listening_returns_none() -> None:
    """How app.py learns there is nothing to talk to and one has to be spawned."""
    assert reviewipc.send_command(
        "show", host="127.0.0.1", port=_free_port(), timeout=2.0) is None


def test_a_handler_exception_is_reported_not_raised() -> None:
    def boom(command, payload):
        raise RuntimeError("the render thread is gone")

    server = reviewipc.serve_commands(boom, "127.0.0.1", 0)
    try:
        response = reviewipc.send_command(
            "show", host="127.0.0.1", port=server.port, timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert response == {"ok": False, "error": "the render thread is gone"}


def test_serve_commands_raises_when_the_port_is_already_taken() -> None:
    """What tells a second `ptt review` that another one already owns the window."""
    holder = reviewipc.serve_commands(lambda c, p: {"ok": True}, "127.0.0.1", 0)
    try:
        with pytest.raises(OSError):
            reviewipc.serve_commands(lambda c, p: {"ok": True}, "127.0.0.1", holder.port)
    finally:
        holder.close()
        holder.thread.join(timeout=5.0)
