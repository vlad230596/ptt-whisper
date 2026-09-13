"""reviewipc.py's wire protocol and try-then-fall-back contract -- a real loopback
socket (127.0.0.1, an OS-assigned port), no mocking of `socket` itself: this is exactly
what the review window and the main app actually do to each other.
"""

from __future__ import annotations

import socket
import threading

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


# ------------------------------------------------------------------ the apply op
# The same review->app port carries two requests now, told apart by the header's `op`:
# the original decode, and "paste this string over the text you last pasted" (F2's repair
# loop). Real sockets here too, for the same reason as above.
def _decode_result() -> dict:
    return {"ok": True, "text": "x", "raw_text": None, "asr_ms": 1.0,
            "effective_options": {}}


def test_an_apply_reaches_the_apply_call_and_its_answer_comes_back() -> None:
    seen = []
    server = reviewipc.serve(
        lambda a, o: _decode_result(), "127.0.0.1", 0,
        apply_call=lambda text: seen.append(text) or {"ok": True, "chars": len(text)})
    try:
        response = reviewipc.send_apply(
            "исправленный текст", host="127.0.0.1", port=server.port, timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)

    assert response == {"ok": True, "chars": len("исправленный текст")}
    assert seen == ["исправленный текст"]


def test_an_apply_refusal_is_returned_rather_than_flattened_to_none() -> None:
    """Unlike `try_transcribe`, whose None means "load your own model", the reason a
    paste was refused *is* the message the person needs to see."""
    server = reviewipc.serve(
        lambda a, o: _decode_result(), "127.0.0.1", 0,
        apply_call=lambda text: {"ok": False, "error": "a dictation is in progress"})
    try:
        response = reviewipc.send_apply("x", host="127.0.0.1", port=server.port,
                                        timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert response == {"ok": False, "error": "a dictation is in progress"}


def test_an_apply_to_a_server_that_cannot_apply_is_refused_not_hung() -> None:
    """`serve` without an `apply_call` -- anything that only wants the decode half."""
    server = reviewipc.serve(lambda a, o: _decode_result(), "127.0.0.1", 0)
    try:
        response = reviewipc.send_apply("x", host="127.0.0.1", port=server.port,
                                        timeout=5.0)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert response is not None and response["ok"] is False


def test_an_apply_call_exception_is_reported_and_the_server_survives_it() -> None:
    def boom(text):
        raise RuntimeError("the worker thread is gone")

    server = reviewipc.serve(lambda a, o: _decode_result(), "127.0.0.1", 0,
                             apply_call=boom)
    try:
        first = reviewipc.send_apply("x", host="127.0.0.1", port=server.port,
                                     timeout=5.0)
        assert first == {"ok": False, "error": "the worker thread is gone"}
        second = reviewipc.send_apply("y", host="127.0.0.1", port=server.port,
                                      timeout=5.0)
        assert second == {"ok": False, "error": "the worker thread is gone"}
    finally:
        server.close()
        server.thread.join(timeout=5.0)


def test_no_instance_listening_returns_none_rather_than_raising() -> None:
    """Standalone `ptt review`: Apply says "PushToTalk is not running" and nothing else
    happens."""
    assert reviewipc.send_apply("x", host="127.0.0.1", port=_free_port(),
                                timeout=2.0) is None


def test_a_header_with_no_op_is_still_a_decode(audio) -> None:
    """Version skew in the direction that matters most: a review window built before the
    apply op sends no `op` at all, and must not be answered "unknown op"."""
    seen = []
    server = reviewipc.serve(
        lambda a, o: seen.append(len(a)) or _decode_result(), "127.0.0.1", 0,
        apply_call=lambda text: {"ok": True})
    try:
        with socket.create_connection(("127.0.0.1", server.port), timeout=5.0) as sock:
            reviewipc._send(sock, {"overrides": {}, "n_samples": len(audio)},
                            audio.astype("<f4").tobytes())
            response = reviewipc._recv_header(sock)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert response["ok"] is True
    assert seen == [len(audio)]


def test_an_unknown_op_is_refused_without_reading_any_audio() -> None:
    """A header claiming an op this build does not have must be answered, not waited on
    -- reading `n_samples` bytes that are never coming would hang the connection."""
    server = reviewipc.serve(lambda a, o: _decode_result(), "127.0.0.1", 0,
                             apply_call=lambda text: {"ok": True})
    try:
        with socket.create_connection(("127.0.0.1", server.port), timeout=5.0) as sock:
            reviewipc._send(sock, {"op": "self-destruct"})
            response = reviewipc._recv_header(sock)
    finally:
        server.close()
        server.thread.join(timeout=5.0)
    assert response["ok"] is False and "self-destruct" in response["error"]


def test_send_apply_leaves_n_samples_out_of_the_header() -> None:
    """Deliberate: an *older* app build reads `n_samples` unconditionally, so omitting it
    makes that server drop the connection (and `send_apply` answer None) instead of
    handing the engine an empty decode and replying `ok` -- which would read here as a
    paste that never happened."""
    headers = []

    def one_shot(sock):
        conn, _ = sock.accept()
        with conn:
            headers.append(reviewipc._recv_header(conn))
            reviewipc._send(conn, {"ok": True})

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    thread = threading.Thread(target=one_shot, args=(listener,), daemon=True)
    thread.start()
    try:
        assert reviewipc.send_apply("x", host="127.0.0.1", port=port,
                                    timeout=5.0) == {"ok": True}
    finally:
        thread.join(timeout=5.0)
        listener.close()

    assert headers[0] == {"op": reviewipc.OP_APPLY, "text": "x"}
    assert "n_samples" not in headers[0]


def test_a_decode_says_which_op_it_is(audio) -> None:
    """The client is explicit even though the server would default to it, so a header on
    the wire can be read without knowing which version wrote it."""
    headers = []

    def one_shot(sock):
        conn, _ = sock.accept()
        with conn:
            header = reviewipc._recv_header(conn)
            headers.append(header)
            reviewipc._recv_exact(conn, int(header["n_samples"]) * 4)
            reviewipc._send(conn, _decode_result())

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    thread = threading.Thread(target=one_shot, args=(listener,), daemon=True)
    thread.start()
    try:
        reviewipc.try_transcribe(audio, {}, host="127.0.0.1", port=port, timeout=5.0)
    finally:
        thread.join(timeout=5.0)
        listener.close()
    assert headers[0]["op"] == reviewipc.OP_DECODE


# ------------------------------------------------------------------ the presence mutex
# Why any of this exists: on this machine a TCP connect to a loopback port nobody is
# listening on is not refused for ~2.01 s, whatever timeout is asked for. "Is a review
# process running" was asked that way, twice per cold open, and was 4 of the 4.7 seconds
# measured between pressing F2 and seeing a window.
def test_a_claimed_mutex_is_visible_and_an_unclaimed_one_is_not() -> None:
    from pushtotalk import winapi as W

    name = "Local\\PushToTalk.Test.Claimed"
    assert W.mutex_exists(name) is False
    assert W.claim_mutex(name) is True
    assert W.mutex_exists(name) is True


def test_asking_does_not_keep_the_object_alive_after_its_owner_exits() -> None:
    """The handle `mutex_exists` opens has to be closed, and this is what goes wrong if
    it is not: the kernel destroys a named object when the *last* handle closes, so a
    prober that kept one would make the object outlive its owner and answer True for the
    rest of this process's life -- and a review window could then never be started
    again."""
    import subprocess
    import sys

    from pushtotalk import winapi as W

    name = "Local\\PushToTalk.Test.Outlives"
    child = subprocess.run(
        [sys.executable, "-c",
         "from pushtotalk import winapi as W;"
         f"print(W.claim_mutex({name!r}))"],
        capture_output=True, text=True, timeout=60,
    )
    assert child.stdout.strip() == "True", child.stderr
    # Asked while the child was alive it would have been True; the child is gone now.
    assert W.mutex_exists(name) is False


def test_the_connect_timeout_is_separate_from_the_exchange_timeout() -> None:
    """Two timeouts, because they bound two unrelated things -- accepting a loopback
    connection takes 0-4 ms whoever is listening, while a decode's answer may take two
    minutes. One value for both meant "PushToTalk is not running" cost the decode's
    timeout to discover."""
    from pushtotalk import config as cfg

    assert cfg.REVIEW_CONNECT_TIMEOUT_SEC < cfg.REVIEW_UI_TIMEOUT_SEC
    assert cfg.REVIEW_CONNECT_TIMEOUT_SEC < cfg.REVIEW_IPC_TIMEOUT_SEC
    # Generous against the measured 0-4 ms, and well under the ~2.01 s this machine takes
    # to refuse a connection to a closed port -- which is the whole point of the split.
    assert 0.1 <= cfg.REVIEW_CONNECT_TIMEOUT_SEC <= 1.0


def test_connect_uses_the_short_timeout_and_then_the_long_one(monkeypatch) -> None:
    import socket

    from pushtotalk import config as cfg
    from pushtotalk import reviewipc

    class _Sock:
        def __init__(self):
            self.timeouts = []

        def settimeout(self, value):
            self.timeouts.append(value)

    made = {}
    sock = _Sock()

    def create_connection(address, timeout=None):
        made["timeout"] = timeout
        return sock

    monkeypatch.setattr(socket, "create_connection", create_connection)
    returned = reviewipc._connect("127.0.0.1", 1234, 120.0)

    assert returned is sock
    assert made["timeout"] == cfg.REVIEW_CONNECT_TIMEOUT_SEC
    assert sock.timeouts == [120.0]
