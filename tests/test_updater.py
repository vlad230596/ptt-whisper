"""The update check and the update action: git state, the comparison, the state file,
the API fallback, and every reason `apply()` refuses.

**No test here opens a socket or runs git against the real repository.** Every git call
goes through an injected `run` callable, `latest_release` is exercised against a stubbed
`urllib.request.urlopen`, and `apply()` takes its subprocess runner and its
start/stop/status object from the caller. There are tests that assert exactly that
(`test_nothing_here_fetches_for_real`, and
`test_check_never_reaches_the_network_when_fetch_is_given`),
because a suite that quietly started depending on github.com would fail on an aeroplane,
burn a rate limit shared with the whole office, and -- worse, now that there is an
`apply()` -- could stop the owner's running instance or change their working tree.

Every test points `UPDATE_STATE_FILE` at a tmp_path: the suite must not disturb what the
real instance on this machine last learnt.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pushtotalk import config as cfg
from pushtotalk import updater


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "update_state.json"
    monkeypatch.setattr(cfg, "UPDATE_STATE_FILE", str(path))
    return path


class _Build:
    """`version.Build`'s one method this module uses."""

    def __init__(self, version: str) -> None:
        self._version = version

    def short(self) -> str:
        return self._version


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A directory that *looks* like a checkout, with no git in it.

    `is_git_checkout` asks the filesystem for a `.git`, so this is all it takes to put
    the module on its normal path -- and pointing `PROJECT_ROOT` away from the real
    repository is what guarantees a stray real `git` call would operate on an empty
    directory rather than on the owner's tree.
    """
    root = tmp_path / "checkout"
    (root / ".git").mkdir(parents=True)
    monkeypatch.setattr(updater, "PROJECT_ROOT", root)
    return root


@pytest.fixture
def release_install(tmp_path, monkeypatch):
    """The other kind of install: an unpacked release zip, no `.git` anywhere."""
    root = tmp_path / "install"
    root.mkdir()
    monkeypatch.setattr(updater, "PROJECT_ROOT", root)
    return root


def _runner(*answers: tuple[int, str, str]):
    """A `GitRunner` that answers each call in turn and records what it was asked.

    Returns (run, calls). The last answer repeats, so a test that only cares about
    `git status` does not have to spell out the `rev-parse` that may follow it.
    """
    calls: list[tuple[tuple[str, ...], float]] = []
    queue = list(answers)

    def run(args, timeout):
        calls.append((tuple(args), timeout))
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return run, calls


# `git status --porcelain=v2 --branch` output, as the real command produces it. Copied
# from a real run on this checkout rather than invented -- the header names and the `+N
# -M` spelling of branch.ab are the whole thing this parser depends on.
_CLEAN = """# branch.oid b417c76dbfd4ebd0c2682a3006b43c0cc621e565
# branch.head main
# branch.upstream origin/main
# branch.ab +0 -0
"""

def _porcelain(*, head="main", upstream="origin/main", ahead=0, behind=0,
               dirty=False, untracked=0, oid="b417c76dbfd4ebd0c2682a3006b43c0cc621e565"):
    """The same output, built to order. Everything the parser reads is a header line
    except dirtiness, which is the *presence* of a `1`/`2`/`u` line."""
    lines = [f"# branch.oid {oid}", f"# branch.head {head}"]
    if upstream:
        lines.append(f"# branch.upstream {upstream}")
        lines.append(f"# branch.ab +{ahead} -{behind}")
    if dirty:
        lines.append("1 .M N... 100644 100644 100644 8c72d22 8c72d22 CLAUDE.md")
    for index in range(untracked):
        lines.append(f"? untracked{index}.txt")
    return "\n".join(lines) + "\n"


@pytest.fixture
def build(monkeypatch):
    """Pin the build string. Without this these tests would depend on this checkout's own
    `git describe`, which today has no tag reachable at all -- every comparison would come
    back "unknown" and the matrix would prove nothing."""
    def _set(version: str) -> str:
        monkeypatch.setattr(updater, "describe", lambda: _Build(version))
        return version
    return _set


# ------------------------------------------------------------------ parse_version
@pytest.mark.parametrize(("tag", "expected"), [
    ("v1.2.3", (1, 2, 3)),
    ("V1.2.3", (1, 2, 3)),
    ("1.2.3", (1, 2, 3)),
    ("v1.2", (1, 2)),
    ("v0.0.1", (0, 0, 1)),
    ("v10.20.30", (10, 20, 30)),
    ("v1.2.3.4", (1, 2, 3, 4)),
    ("v3", (3,)),                # the `v` says "tag", so a single component is fine
    ("  v1.2.3  ", (1, 2, 3)),
])
def test_a_version_tag_parses(tag: str, expected: tuple[int, ...]) -> None:
    assert updater.parse_version(tag) == expected


@pytest.mark.parametrize("tag", [
    "",
    "v",
    "nightly",
    "v1.2.3-rc1",      # orderable in principle, deliberately not guessed at here
    "release-2026",
    "2026-09-07",
    "v1..2",
    "v1.2.",
    "abcdef1",
    "b417c76",         # this checkout's own build string today
])
def test_an_unorderable_tag_is_none_rather_than_a_guess(tag: str) -> None:
    assert updater.parse_version(tag) is None


def test_a_bare_all_digit_hash_is_not_read_as_a_version() -> None:
    """A `git describe --always` with no tag reachable gives an abbreviated hash, and a
    7-character hex hash is all digits about 3.7% of the time (0.625**7) -- one commit in
    27. Read as a version it would be 1234567, greater than every real release, and would
    report "up to date" on a checkout that has no idea what it is."""
    assert updater.parse_version("1234567") is None
    # ...while an honest single-component *tag* still parses, because the `v` says so.
    assert updater.parse_version("v1234567") == (1234567,)


# ------------------------------------------------------------------ parse_build
@pytest.mark.parametrize(("text", "version", "ahead", "dirty"), [
    ("v1.2.3", (1, 2, 3), 0, False),
    ("v1.2.3-dirty", (1, 2, 3), 0, True),
    ("v1.2.3-4-gabc1234", (1, 2, 3), 4, False),
    ("v1.2.3-4-gabc1234-dirty", (1, 2, 3), 4, True),
    ("v1.2.3-40-gdeadbeef", (1, 2, 3), 40, False),
    ("b417c76", None, 0, False),
    ("b417c76-dirty", None, 0, True),
    ("", None, 0, False),
])
def test_a_describe_string_comes_apart(text, version, ahead, dirty) -> None:
    assert updater.parse_build(text) == updater.BuildId(version, ahead, dirty)


def test_parse_build_never_raises_on_nonsense() -> None:
    """It is fed whatever `git describe` said, and this must not be a place a startup can
    die."""
    for text in ("-dirty", "---", "-1-g", "v1.2.3-x-gabc1234", "g1234567"):
        assert isinstance(updater.parse_build(text), updater.BuildId)


# ------------------------------------------------------------------ compare
@pytest.mark.parametrize(("build_version", "tag", "verdict"), [
    # --- there is genuinely something newer
    ("v1.2.3", "v1.2.4", updater.UPDATE_AVAILABLE),
    ("v1.2.3", "v1.3.0", updater.UPDATE_AVAILABLE),
    ("v1.2.3", "v2.0.0", updater.UPDATE_AVAILABLE),
    ("v1.2.3-dirty", "v1.2.4", updater.UPDATE_AVAILABLE),
    # A build past an *older* tag is still behind a newer one: `git describe` picks the
    # nearest reachable tag, so this build provably does not contain v1.3.0.
    ("v1.2.3-4-gabc1234", "v1.3.0", updater.UPDATE_AVAILABLE),
    ("v1.9", "v1.10", updater.UPDATE_AVAILABLE),          # not a string comparison
    # --- exactly the release
    ("v1.2.3", "v1.2.3", updater.UP_TO_DATE),
    ("v1.2.3-dirty", "v1.2.3", updater.UP_TO_DATE),
    ("v1.2", "v1.2.0", updater.UP_TO_DATE),               # padded, not compared by length
    # --- past the release: the state the owner is in most of the time
    ("v1.2.3-4-gabc1234", "v1.2.3", updater.UP_TO_DATE),
    ("v1.2.3-1-gabc1234-dirty", "v1.2.3", updater.UP_TO_DATE),
    # --- ahead of it outright (a tag pushed with no release yet, or one deleted upstream)
    ("v1.3.0", "v1.2.3", updater.UP_TO_DATE),
    ("v2.0.0-7-gabc1234", "v1.9.9", updater.UP_TO_DATE),
    # --- nothing to compare
    ("b417c76", "v1.2.3", updater.UNKNOWN),               # no tag reachable here
    ("b417c76-dirty", "v1.2.3", updater.UNKNOWN),
    ("v1.2.3", "nightly", updater.UNKNOWN),               # unorderable release tag
    ("v1.2.3", "v2.0-rc1", updater.UNKNOWN),
    ("v1.2.3", "", updater.UNKNOWN),
    ("v1.2.3", None, updater.UNKNOWN),
    ("b417c76", None, updater.UNKNOWN),
])
def test_the_comparison_matrix(build_version, tag, verdict) -> None:
    got, why = updater.compare(build_version, tag)
    assert got == verdict, why
    assert why, "every verdict has to be able to explain itself"


def test_a_working_copy_past_the_latest_release_is_never_told_to_update() -> None:
    """The single most important case in this module: several commits past the tag that
    was released is *ahead* of it, and nagging there would make the badge worthless."""
    for ahead in (1, 2, 40):
        verdict, why = updater.compare(f"v1.2.3-{ahead}-gabc1234", "v1.2.3")
        assert verdict == updater.UP_TO_DATE
        assert f"{ahead} commit" in why


def test_an_untagged_tree_says_unknown_not_update_available() -> None:
    verdict, why = updater.compare("b417c76-dirty", "v9.9.9")
    assert verdict == updater.UNKNOWN
    assert "no tag reachable" in why


def test_dirty_is_mentioned_but_never_changes_the_verdict() -> None:
    clean, clean_why = updater.compare("v1.2.3", "v1.2.3")
    dirty, dirty_why = updater.compare("v1.2.3-dirty", "v1.2.3")
    assert clean == dirty == updater.UP_TO_DATE
    assert "local edits" in dirty_why and "local edits" not in clean_why


def test_a_malformed_release_tag_does_not_produce_a_badge() -> None:
    """Guessing upward would put news in the tray on the strength of a string nobody
    parsed."""
    for tag in ("nightly", "latest", "v", "2026.09.07-build"):
        verdict, _why = updater.compare("v1.0.0", tag)
        assert verdict != updater.UPDATE_AVAILABLE


def test_compare_is_pure() -> None:
    """No state file, no network, no clock -- it is the one part of this that has to be
    provable by reading it."""
    first = updater.compare("v1.2.3-4-gabc", "v1.2.4")
    assert updater.compare("v1.2.3-4-gabc", "v1.2.4") == first


# ------------------------------------------------------------------ Status
def test_status_news_is_empty_unless_there_is_news() -> None:
    assert updater.Status(updater.UP_TO_DATE, "v1.2.3").news() == ""
    assert updater.Status(updater.UNKNOWN, "v1.2.3").news() == ""
    assert updater.Status(updater.AHEAD, "v1.2.3", behind=0, ahead=2).news() == ""
    assert updater.Status(updater.DIVERGED, "v1.2.3", behind=3, ahead=2).news() == ""
    assert updater.Status(updater.UPDATE_AVAILABLE, "v1.2.3",
                          source=updater.FROM_RELEASE,
                          tag="v1.3.0").news() == "update v1.3.0 available"
    assert updater.Status(updater.UPDATE_AVAILABLE, "b417c76", behind=3,
                          upstream="origin/main").news() == "3 commits behind origin/main"
    assert updater.Status(updater.UPDATE_AVAILABLE, "b417c76", behind=1,
                          upstream="origin/main").news() == "1 commit behind origin/main"


def test_status_available_is_only_the_one_verdict() -> None:
    assert updater.Status(updater.UPDATE_AVAILABLE, "b").available
    assert not updater.Status(updater.UP_TO_DATE, "b").available
    assert not updater.Status(updater.UNKNOWN, "b").available


def test_status_line_carries_the_url_only_when_it_is_actionable() -> None:
    available = updater.Status(updater.UPDATE_AVAILABLE, "v1.2.3", "newer",
                               updater.FROM_RELEASE,
                               tag="v1.3.0", url="https://example/r")
    assert "https://example/r" in available.line()
    current = updater.Status(updater.UP_TO_DATE, "v1.2.3", "the latest",
                             updater.FROM_RELEASE,
                             tag="v1.2.3", url="https://example/r")
    assert "https://example/r" not in current.line()


# ------------------------------------------------------------------ latest_release
class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _serve(monkeypatch, payload, *, capture: dict | None = None):
    def fake_urlopen(request, timeout=None):
        if capture is not None:
            capture["url"] = request.full_url
            capture["headers"] = dict(request.header_items())
            capture["timeout"] = timeout
        if isinstance(payload, BaseException):
            raise payload
        return _Response(payload if isinstance(payload, bytes)
                         else json.dumps(payload).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)


def test_a_release_is_read_off_the_three_fields_that_matter(monkeypatch) -> None:
    _serve(monkeypatch, {"tag_name": "v1.3.0", "html_url": "https://example/v1.3.0",
                         "published_at": "2026-09-01T10:00:00Z", "body": "notes"})
    assert updater.latest_release() == updater.Release(
        "v1.3.0", "https://example/v1.3.0", "2026-09-01T10:00:00Z")


def test_the_request_is_anonymous_and_names_itself(monkeypatch) -> None:
    """GitHub rejects a request with no User-Agent, so there has to be one -- and
    deliberately no authorization header and no version of this build in it (see the
    module docstring: this is the project's only outbound request and it carries nothing
    about the machine)."""
    seen: dict = {}
    _serve(monkeypatch, {"tag_name": "v1.0.0"}, capture=seen)
    updater.latest_release(repo="owner/repo", timeout=1.5)
    assert seen["url"] == "https://api.github.com/repos/owner/repo/releases/latest"
    assert seen["timeout"] == 1.5
    headers = {key.lower(): value for key, value in seen["headers"].items()}
    # Exactly two headers, and this is the assertion that keeps it that way: anything
    # added here is something that starts travelling to GitHub.
    assert set(headers) == {"user-agent", "accept"}
    assert headers["user-agent"] == updater.USER_AGENT
    assert "v" not in headers["user-agent"], "the build version must not be sent"


def test_the_default_repo_and_timeout_come_from_config(monkeypatch) -> None:
    seen: dict = {}
    _serve(monkeypatch, {"tag_name": "v1.0.0"}, capture=seen)
    updater.latest_release()
    assert cfg.UPDATE_REPO in seen["url"]
    assert seen["timeout"] == cfg.UPDATE_CHECK_TIMEOUT_SEC


@pytest.mark.parametrize("failure", [
    urllib.error.HTTPError("u", 404, "Not Found", {}, None),   # no releases published
    urllib.error.HTTPError("u", 403, "rate limited", {}, None),
    urllib.error.HTTPError("u", 429, "too many", {}, None),
    urllib.error.HTTPError("u", 500, "server error", {}, None),
    urllib.error.URLError("getaddrinfo failed"),               # no DNS / offline
    TimeoutError("timed out"),
    OSError("connection reset"),
])
def test_every_unhappy_answer_is_a_silent_none(monkeypatch, failure) -> None:
    """An update check is the least important thing this program does; none of these may
    reach a caller, and none of them is an error state on this machine."""
    _serve(monkeypatch, failure)
    assert updater.latest_release() is None


@pytest.mark.parametrize("payload", [
    b"<html>captive portal</html>",   # not JSON at all
    b"",
    [{"tag_name": "v1.0.0"}],         # a list, not the object this endpoint returns
    {"message": "Not Found"},         # GitHub's own error shape, no tag_name
    {"tag_name": ""},
    {"tag_name": "   "},
])
def test_a_response_without_a_usable_tag_is_none(monkeypatch, payload) -> None:
    _serve(monkeypatch, payload)
    assert updater.latest_release() is None


def test_the_url_and_date_are_optional(monkeypatch) -> None:
    """A release with no `html_url`/`published_at` is still a release -- the tag is the
    only field the comparison needs."""
    _serve(monkeypatch, {"tag_name": "v1.3.0"})
    assert updater.latest_release() == updater.Release("v1.3.0", "", "")


def test_a_404_is_logged_as_information_not_as_a_failure(monkeypatch, caplog) -> None:
    """This repository has no releases at all today, so 404 is the *normal* answer and
    must not fill the log with warnings every four hours."""
    _serve(monkeypatch, urllib.error.HTTPError("u", 404, "Not Found", {}, None))
    with caplog.at_level("INFO", logger="pushtotalk.updater"):
        assert updater.latest_release() is None
    assert caplog.records and all(r.levelname == "INFO" for r in caplog.records)


# ------------------------------------------------------------------ the state file
def test_a_missing_state_file_is_nothing_known_yet(state_file) -> None:
    assert not state_file.exists()
    assert updater.read_state() == updater.State()


@pytest.mark.parametrize("contents", [
    "",
    "   ",
    "{",                                  # truncated by a power cut
    "not json at all",
    "[1, 2, 3]",                          # valid JSON, wrong shape
    '"a string"',
    '{"checked_at": "yesterday"}',        # right key, wrong type
    '{"checked_at": true}',
    '{"tag": 3}',
    '{"tag": null, "announced": []}',
])
def test_an_unusable_state_file_degrades_instead_of_raising(state_file, contents) -> None:
    state_file.write_text(contents, encoding="utf-8")
    state = updater.read_state()
    assert isinstance(state, updater.State)
    assert state.checked_at == 0.0 or isinstance(state.checked_at, float)
    assert isinstance(state.tag, str)


def test_a_state_file_round_trips(state_file) -> None:
    written = updater.State(1788767148.5, "v1.3.0", "https://example/r",
                            "2026-09-01T10:00:00Z", "v1.3.0")
    assert updater.write_state(written)
    assert updater.read_state() == written


def test_a_partial_state_file_keeps_what_it_can(state_file) -> None:
    """Written by a newer build, or hand-edited: the keys that are usable are used."""
    state_file.write_text(json.dumps({"tag": "v1.3.0", "extra": "ignored"}),
                          encoding="utf-8")
    state = updater.read_state()
    assert state.tag == "v1.3.0"
    assert state.checked_at == 0.0 and state.announced == ""


def test_writing_to_an_impossible_path_is_false_not_an_exception(tmp_path,
                                                                 monkeypatch) -> None:
    # A directory where the file should be: the write fails and the check goes on.
    blocked = tmp_path / "state"
    blocked.mkdir()
    monkeypatch.setattr(cfg, "UPDATE_STATE_FILE", str(blocked))
    assert updater.write_state(updater.State(1.0, "v1.0.0")) is False


def test_the_state_file_leaves_no_temporaries_behind(state_file) -> None:
    for _ in range(3):
        assert updater.write_state(updater.State(1.0, "v1.0.0"))
    assert [p.name for p in state_file.parent.iterdir()] == [state_file.name]


def test_the_state_file_is_not_settings_json() -> None:
    """The split CLAUDE.md is explicit about: settings.json holds preferences a person
    chose, this holds bookkeeping the feature keeps about itself. Rewriting the file that
    holds the microphone every four hours would blur that."""
    assert cfg.UPDATE_STATE_FILE != cfg.SETTINGS_FILE
    assert cfg.LOG_DIR in cfg.UPDATE_STATE_FILE


# ------------------------------------------------------------------ is_due
def test_a_never_checked_state_is_due_immediately() -> None:
    assert updater.is_due(updater.State(), 4.0, now=1_000_000.0)


def test_nothing_is_due_inside_the_window() -> None:
    state = updater.State(checked_at=1_000_000.0)
    assert not updater.is_due(state, 4.0, now=1_000_000.0 + 3.9 * 3600)


def test_a_check_is_due_once_the_window_has_passed() -> None:
    state = updater.State(checked_at=1_000_000.0)
    assert updater.is_due(state, 4.0, now=1_000_000.0 + 4.0 * 3600)
    assert updater.is_due(state, 4.0, now=1_000_000.0 + 9 * 3600)


def test_a_restart_inside_the_window_does_not_re_check() -> None:
    """The whole reason the state file exists: an instance restarted six times in an
    afternoon asks GitHub once."""
    state = updater.State(checked_at=1_000_000.0)
    assert not any(updater.is_due(state, 4.0, now=1_000_000.0 + minute * 60)
                   for minute in (0, 1, 5, 60, 239))


def test_a_timestamp_from_the_future_is_due_rather_than_never() -> None:
    """A clock that moved, or a state file copied from another machine. The alternative
    is a check that never happens again until the calendar catches up."""
    state = updater.State(checked_at=2_000_000.0)
    assert updater.is_due(state, 4.0, now=1_000_000.0)


def test_a_shorter_interval_is_honoured(state_file) -> None:
    state = updater.State(checked_at=1_000_000.0)
    assert updater.is_due(state, 0.25, now=1_000_000.0 + 16 * 60)
    assert not updater.is_due(state, 0.25, now=1_000_000.0 + 14 * 60)


# ---------------------------------------------------------- check_release() (no .git)
# The API fallback, which only an install with no `.git` reaches. Every test below wears
# the `release_install` fixture for that reason: without it `check()` would dispatch to
# the git path, since the suite runs inside a real checkout.
def _fetch(release: updater.Release | None):
    def fetch(repo=None, timeout=None):
        return release
    return fetch


def test_check_records_what_it_heard(release_install, state_file, build) -> None:
    build("v1.2.3")
    status = updater.check_release(
        fetch=_fetch(updater.Release("v1.3.0", "https://example/r",
                                     "2026-09-01T10:00:00Z")),
        now=1_000_000.0)
    assert status.verdict == updater.UPDATE_AVAILABLE
    assert (status.tag, status.build, status.checked_at) == ("v1.3.0", "v1.2.3",
                                                             1_000_000.0)
    saved = updater.read_state()
    assert (saved.tag, saved.checked_at, saved.announced) == ("v1.3.0", 1_000_000.0, "")


def test_check_never_reaches_the_network_when_fetch_is_given(
        release_install, state_file, build,
        monkeypatch) -> None:
    """The guard that keeps this suite runnable offline -- and keeps it out of a rate
    limit shared with everything else on the IP."""
    def explode(*args, **kwargs):
        raise AssertionError("a test tried to open a socket")

    monkeypatch.setattr(urllib.request, "urlopen", explode)
    build("v1.2.3")
    assert updater.check_release(fetch=_fetch(None)).verdict == updater.UNKNOWN


def test_a_failed_fetch_keeps_the_last_known_answer(
        release_install, state_file, build) -> None:
    """An offline machine must not forget it has an update waiting; only the timestamp
    moves."""
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0", "https://example/r")),
                  now=1_000_000.0)
    status = updater.check_release(fetch=_fetch(None), now=1_020_000.0)
    assert status.verdict == updater.UPDATE_AVAILABLE
    assert status.tag == "v1.3.0" and status.url == "https://example/r"
    assert updater.read_state().checked_at == 1_020_000.0


def test_a_check_preserves_which_version_was_already_announced(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=1.0)
    updater.mark_announced("v1.3.0")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=2.0)
    assert updater.read_state().announced == "v1.3.0"


def test_a_new_version_supersedes_the_announced_one(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=1.0)
    updater.mark_announced("v1.3.0")
    status = updater.check_release(fetch=_fetch(updater.Release("v1.4.0")), now=2.0)
    assert updater.pending_announcement(status) == "v1.4.0"


def test_check_on_an_untagged_build_is_unknown_and_still_recorded(
        release_install, state_file,
        build) -> None:
    build("b417c76-dirty")
    status = updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=5.0)
    assert status.verdict == updater.UNKNOWN
    # Recorded anyway: the tag is still worth remembering, and the moment this checkout
    # grows a reachable tag the same stored answer becomes comparable.
    assert updater.read_state().tag == "v1.3.0"


def test_check_writes_nothing_a_reader_could_choke_on(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=7.0)
    assert json.loads(state_file.read_text(encoding="utf-8"))["tag"] == "v1.3.0"


# ------------------------------------------------------------------ cached_status()
def test_the_cached_answer_survives_a_restart(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0", "https://example/r")),
                  now=1_000_000.0)
    # A "new process": nothing but the state file.
    cached = updater.cached_status()
    assert cached.verdict == updater.UPDATE_AVAILABLE
    assert (cached.tag, cached.checked_at) == ("v1.3.0", 1_000_000.0)


def test_the_cached_answer_is_re_judged_against_this_build(
        release_install, state_file, build) -> None:
    """Stored: what GitHub said. Not stored: what it means -- because that changes the
    moment this checkout moves past the tag. A stored verdict would tell you to update to
    a version you have since built past."""
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=1.0)
    assert updater.cached_status().available
    build("v1.3.0-4-gabc1234")
    assert not updater.cached_status().available


def test_nothing_known_yet_is_unknown_not_up_to_date(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    assert updater.cached_status().verdict == updater.UNKNOWN


# ------------------------------------------------------------------ announcing once
def test_an_available_version_is_announced_once(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    status = updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=1.0)
    assert updater.pending_announcement(status) == "v1.3.0"
    assert updater.mark_announced("v1.3.0")
    assert updater.pending_announcement(status) == ""


def test_nothing_is_announced_when_there_is_no_news(
        release_install, state_file, build) -> None:
    build("v1.3.0")
    status = updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=1.0)
    assert updater.pending_announcement(status) == ""


def test_marking_survives_a_restart(release_install, state_file, build) -> None:
    """Otherwise the same version announces itself at every startup, which is the nagging
    this must not become."""
    build("v1.2.3")
    status = updater.check_release(fetch=_fetch(updater.Release("v1.3.0")), now=1.0)
    updater.mark_announced(status.tag)
    assert updater.pending_announcement(updater.cached_status()) == ""


def test_marking_does_not_disturb_what_was_learnt(
        release_install, state_file, build) -> None:
    build("v1.2.3")
    updater.check_release(fetch=_fetch(updater.Release("v1.3.0", "https://example/r",
                                               "2026-09-01T10:00:00Z")), now=1.0)
    updater.mark_announced("v1.3.0")
    state = updater.read_state()
    assert (state.tag, state.url, state.published, state.checked_at) == (
        "v1.3.0", "https://example/r", "2026-09-01T10:00:00Z", 1.0)


def test_a_failed_mark_is_false_and_shows_the_banner_again(release_install, tmp_path,
                                                            monkeypatch) -> None:
    """The harmless direction: one banner too many rather than a lost one."""
    blocked = tmp_path / "state"
    blocked.mkdir()
    monkeypatch.setattr(cfg, "UPDATE_STATE_FILE", str(blocked))
    assert updater.mark_announced("v1.3.0") is False


# ========================================================== the git path (the normal one)
# Everything below drives `git` through an injected `run`. The one thing none of these may
# do is invoke the real command: this suite runs inside the owner's own checkout, with
# three tasks' worth of uncommitted work in it.


def test_the_real_command_output_parses(checkout) -> None:
    """`_CLEAN` is a verbatim copy of a real `git status --porcelain=v2 --branch` run on
    this checkout, so this is the test that the header names in the parser are the ones
    git actually prints rather than the ones this remembered."""
    state = updater.parse_porcelain(_CLEAN)
    assert state.branch == "main"
    assert state.upstream == "origin/main"
    assert (state.ahead, state.behind) == (0, 0)
    assert state.oid.startswith("b417c76")
    assert not state.detached and not state.dirty


@pytest.mark.parametrize(("ahead", "behind"), [(0, 0), (0, 3), (2, 0), (2, 3), (0, 41)])
def test_the_two_counts_come_off_branch_ab(ahead: int, behind: int) -> None:
    """`+N` is ahead and `-M` is behind, and getting them the wrong way round would make
    every one of the following tests read plausibly and mean the opposite."""
    state = updater.parse_porcelain(_porcelain(ahead=ahead, behind=behind))
    assert (state.ahead, state.behind) == (ahead, behind)


def test_a_detached_head_is_seen_as_detached() -> None:
    state = updater.parse_porcelain(_porcelain(head="(detached)", upstream=""))
    assert state.detached and state.branch == "" and state.upstream == ""


def test_no_upstream_leaves_the_counts_at_zero_rather_than_guessing() -> None:
    """With no upstream git prints no `branch.ab` at all, so 0/0 here means "unknown",
    which is why `compare_commits` checks `upstream` before it looks at the counts."""
    state = updater.parse_porcelain(_porcelain(upstream=""))
    assert state.upstream == "" and (state.ahead, state.behind) == (0, 0)
    assert not state.ok


@pytest.mark.parametrize("line", [
    "1 .M N... 100644 100644 100644 8c72d22 8c72d22 CLAUDE.md",
    "2 R. N... 100644 100644 100644 8c72d22 8c72d22 R100 new.py\told.py",
    "u UU N... 100644 100644 100644 100644 aaa bbb ccc merge.txt",
])
def test_any_tracked_change_makes_the_tree_dirty(line: str) -> None:
    """`1` ordinary, `2` renamed/copied, `u` unmerged -- a conflict in progress is dirty
    too, and it is the one of the three that would make a pull fail outright."""
    state = updater.parse_porcelain(_CLEAN + line + "\n")
    assert state.dirty


def test_untracked_files_are_counted_but_are_not_dirtiness() -> None:
    """The line CLAUDE.md draws: `dirty` means what `git describe --dirty` means, so the
    word says the same thing here as it does in this build's own version string. An
    untracked file only blocks a pull if the pull would overwrite it, and git says so
    itself in that case."""
    state = updater.parse_porcelain(_porcelain(untracked=2))
    assert state.untracked == 2
    assert not state.dirty
    assert updater.compare_commits(state)[0] == updater.UP_TO_DATE


def test_an_initial_repository_has_no_oid_rather_than_a_literal() -> None:
    state = updater.parse_porcelain(_porcelain(oid="(initial)", upstream=""))
    assert state.oid == ""


@pytest.mark.parametrize("text", [
    "",
    "   \n\n",
    "# branch.oid\n",                 # a header with no value
    "# branch.ab +x -y\n",            # counts that are not numbers
    "# nonsense\n",
    "not a porcelain line at all\n",
    "# branch.head\n# branch.upstream\n",
])
def test_the_parser_never_raises_on_what_a_subprocess_might_say(text: str) -> None:
    """It is fed the stdout of a subprocess. A parser that can throw would take the
    watchdog thread with it, and the watchdog is the least important thread here."""
    assert isinstance(updater.parse_porcelain(text), updater.GitState)


# ------------------------------------------------------------------ git_state
def test_no_dot_git_means_not_a_repo_and_asks_git_nothing(release_install) -> None:
    """The release-zip install. Notice that no runner is supplied at all: if `git_state`
    reached for git here the test would run the real one."""
    def explode(args, timeout):
        raise AssertionError("git must not be run when there is no .git")

    state = updater.git_state(run=explode)
    assert state == updater.GitState(repo=False)
    assert not state.ok


def test_a_dot_git_file_counts_as_a_checkout(tmp_path, monkeypatch) -> None:
    """A worktree or a submodule has `.git` as a *file*, and both are real checkouts of
    this project."""
    root = tmp_path / "worktree"
    root.mkdir()
    (root / ".git").write_text("gitdir: ../real/.git", encoding="utf-8")
    monkeypatch.setattr(updater, "PROJECT_ROOT", root)
    assert updater.is_git_checkout()


def test_git_state_reads_the_state_off_one_status_call(checkout) -> None:
    run, calls = _runner((0, _porcelain(behind=0, ahead=0), ""))
    state = updater.git_state(run=run)
    assert state.repo and state.upstream == "origin/main"
    assert [args for args, _timeout in calls] == [
        ("status", "--porcelain=v2", "--branch")]


def test_the_upstream_commit_is_only_asked_for_when_there_is_something_to_pull(
        checkout) -> None:
    """Its only consumer is "which commit have I already put a banner up for", so on a
    checkout that is up to date it would be a subprocess per tick for a string nobody
    reads."""
    run, calls = _runner((0, _porcelain(behind=0), ""))
    assert updater.git_state(run=run).upstream_oid == ""
    assert len(calls) == 1

    run, calls = _runner((0, _porcelain(behind=3), ""), (0, "1a2b3c4\n", ""))
    state = updater.git_state(run=run)
    assert state.upstream_oid == "1a2b3c4"
    assert calls[1][0] == ("rev-parse", "--short", "origin/main")


def test_a_failed_rev_parse_costs_the_oid_and_nothing_else(checkout) -> None:
    run, _calls = _runner((0, _porcelain(behind=3), ""), (128, "", "bad revision"))
    state = updater.git_state(run=run)
    assert state.behind == 3 and state.upstream_oid == ""
    # It still announces, off a key built from the upstream and the count -- see
    # announce_key.
    assert updater.Status(updater.UPDATE_AVAILABLE, "b", behind=3,
                          upstream="origin/main").announce_key() == "origin/main~3"


def test_a_git_that_cannot_answer_is_an_error_not_a_zero_count(checkout) -> None:
    """A corrupt repository, a git that is not installed, a timeout. Reading that as
    "0 behind" would report "up to date" on a checkout nobody could examine."""
    run, _calls = _runner((128, "", "fatal: not a git repository\n"))
    state = updater.git_state(run=run)
    assert state.repo and state.error == "fatal: not a git repository"
    assert not state.ok
    assert updater.compare_commits(state)[0] == updater.UNKNOWN


def test_git_state_uses_the_configured_timeout(checkout) -> None:
    run, calls = _runner((0, _CLEAN, ""))
    updater.git_state(run=run)
    assert calls[0][1] == cfg.UPDATE_GIT_TIMEOUT_SEC


def test_run_git_never_raises_and_never_shows_a_window(monkeypatch) -> None:
    """Two properties in one place because they are checked at the same seam.

    `CREATE_NO_WINDOW` is the flag `version.py` documents at length: this module is
    imported by a process under a windowed interpreter, and a git subprocess without it
    puts a console on screen for as long as it runs. And a timeout or a missing git comes
    back as returncode -1 with the reason in stderr, so every caller has one shape to
    read instead of a try/except of its own.
    """
    import subprocess as sp

    seen: dict = {}

    class _Result:
        returncode = 0
        stdout = "out"
        stderr = ""

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return _Result()

    monkeypatch.setattr(sp, "run", fake_run)
    code, out, _err = updater.run_git(("status",), 3.0, root="D:/nowhere")
    assert (code, out) == (0, "out")
    assert seen["argv"][:3] == ["git", "-C", "D:/nowhere"]
    assert seen["kwargs"]["creationflags"] == updater.CREATE_NO_WINDOW
    assert seen["kwargs"]["timeout"] == 3.0
    assert seen["kwargs"]["env"]["GIT_TERMINAL_PROMPT"] == "0"

    def timeout(argv, **kwargs):
        raise sp.TimeoutExpired(argv, 3.0)

    monkeypatch.setattr(sp, "run", timeout)
    code, _out, err = updater.run_git(("status",), 3.0)
    assert code == -1 and "did not finish" in err

    def missing(argv, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(sp, "run", missing)
    code, _out, err = updater.run_git(("status",), 3.0)
    assert code == -1 and "could not be run" in err


def test_the_no_window_flag_is_the_same_one_version_py_uses() -> None:
    """Two modules, one number, and it is the number Windows actually wants. Kept as a
    test rather than an import so neither module has to depend on the other for a
    constant."""
    from pushtotalk import version

    assert updater.CREATE_NO_WINDOW == version.CREATE_NO_WINDOW == 0x08000000


def test_git_never_gets_a_chance_to_prompt_for_credentials() -> None:
    """A repository wanting a password would otherwise block the watchdog thread on a
    prompt nobody can see -- and on the apply path, block it with the app already
    stopped."""
    assert updater._git_env()["GIT_TERMINAL_PROMPT"] == "0"


# ------------------------------------------------------------------ fetch
def test_a_fetch_is_quiet_and_names_no_refspec(checkout) -> None:
    """No remote and no branch: git then fetches the remote configured for the current
    branch through its own refspec, which is what updates `refs/remotes/origin/*` and
    what a person would have typed."""
    run, calls = _runner((0, "", ""))
    assert updater.fetch(run=run) == (True, "")
    assert calls[0][0] == ("fetch", "--quiet")
    assert calls[0][1] == cfg.UPDATE_FETCH_TIMEOUT_SEC


def test_a_failed_fetch_reports_git_s_own_words(checkout) -> None:
    run, _calls = _runner((128, "", "fatal: unable to access 'https://...': timed out\n"))
    ok, why = updater.fetch(run=run)
    assert not ok and "timed out" in why


def test_the_fetch_timeout_is_explicit_and_overridable(checkout) -> None:
    run, calls = _runner((0, "", ""))
    updater.fetch(run=run, timeout=1.25)
    assert calls[0][1] == 1.25


# ------------------------------------------------------------------ compare_commits
def _state(**kwargs) -> updater.GitState:
    defaults = dict(repo=True, branch="main", upstream="origin/main")
    defaults.update(kwargs)
    return updater.GitState(**defaults)


@pytest.mark.parametrize(("state", "verdict"), [
    # --- there is something to pull, which is the only verdict that badges the tray
    (_state(behind=3), updater.UPDATE_AVAILABLE),
    (_state(behind=1), updater.UPDATE_AVAILABLE),
    (_state(behind=41), updater.UPDATE_AVAILABLE),
    (_state(behind=3, dirty=True), updater.UPDATE_AVAILABLE),
    (_state(behind=3, untracked=5), updater.UPDATE_AVAILABLE),
    # --- nothing to pull
    (_state(), updater.UP_TO_DATE),
    (_state(dirty=True), updater.UP_TO_DATE),
    (_state(ahead=2), updater.AHEAD),
    (_state(ahead=1, dirty=True), updater.AHEAD),
    (_state(ahead=2, behind=3), updater.DIVERGED),
    # --- nothing to compare
    (updater.GitState(repo=False), updater.UNKNOWN),
    (_state(error="fatal: not a git repository"), updater.UNKNOWN),
    (updater.GitState(repo=True, detached=True, oid="abc1234"), updater.UNKNOWN),
    (_state(upstream=""), updater.UNKNOWN),
])
def test_the_commit_comparison_matrix(state, verdict) -> None:
    got, why = updater.compare_commits(state)
    assert got == verdict, why
    assert why, "every verdict has to be able to explain itself"


def test_a_development_machine_is_never_told_it_is_out_of_date() -> None:
    """The constraint this whole vocabulary exists for. Unpushed commits, a diverged
    branch and a dirty tree are the normal states of a machine the owner works on, and
    none of them may produce the one verdict that puts a badge in the tray and a
    clickable Update in the menu."""
    for state in (_state(ahead=4), _state(ahead=4, behind=2), _state(dirty=True),
                  _state(ahead=1, dirty=True)):
        verdict, _why = updater.compare_commits(state)
        assert verdict != updater.UPDATE_AVAILABLE
        status = updater.Status(verdict, "b417c76-dirty")
        assert not status.available and status.news() == ""


def test_being_behind_says_how_far_and_of_what() -> None:
    verdict, why = updater.compare_commits(_state(behind=3))
    assert verdict == updater.UPDATE_AVAILABLE
    assert why == "3 commits behind origin/main"
    assert updater.compare_commits(_state(behind=1))[1] == "1 commit behind origin/main"


def test_diverged_says_so_and_says_nothing_to_pull() -> None:
    """`git pull --ff-only` would refuse, so the wording has to stop somebody waiting for
    a button to fix it."""
    verdict, why = updater.compare_commits(_state(ahead=2, behind=3))
    assert verdict == updater.DIVERGED
    assert "diverged" in why and "nothing to pull" in why
    assert "2 commits here" in why and "3 commits there" in why


def test_ahead_says_nothing_to_pull_too() -> None:
    verdict, why = updater.compare_commits(_state(ahead=2))
    assert verdict == updater.AHEAD
    assert "2 commits ahead of origin/main" in why and "nothing to pull" in why


def test_a_detached_head_and_a_missing_upstream_say_which_one_it_is() -> None:
    _v, detached = updater.compare_commits(
        updater.GitState(repo=True, detached=True, oid="abc1234"))
    _v, orphan = updater.compare_commits(_state(branch="wip", upstream=""))
    assert "detached" in detached
    assert "wip has no upstream" in orphan


def test_local_edits_are_mentioned_but_never_change_the_commit_verdict() -> None:
    clean, clean_why = updater.compare_commits(_state(behind=3))
    dirty, dirty_why = updater.compare_commits(_state(behind=3, dirty=True))
    assert clean == dirty == updater.UPDATE_AVAILABLE
    assert "local edits" in dirty_why and "local edits" not in clean_why


def test_compare_commits_is_pure() -> None:
    state = _state(behind=3, dirty=True)
    assert updater.compare_commits(state) == updater.compare_commits(state)


# ------------------------------------------------------------------ Status, both paths
def test_available_is_one_verdict_out_of_five() -> None:
    assert len(updater.VERDICTS) == 5
    for verdict in updater.VERDICTS:
        status = updater.Status(verdict, "b")
        assert status.available == (verdict == updater.UPDATE_AVAILABLE)


def test_the_announce_key_is_the_commit_on_one_path_and_the_tag_on_the_other() -> None:
    """It has to change when the news changes and stop existing when the news is acted
    on: three new commits announce once, five newer ones announce again, and a pull takes
    `behind` to zero, which ends the question rather than resetting it."""
    git = updater.Status(updater.UPDATE_AVAILABLE, "b", behind=3, upstream="origin/main",
                         upstream_oid="1a2b3c4")
    assert git.announce_key() == "1a2b3c4"
    release = updater.Status(updater.UPDATE_AVAILABLE, "v1.2.3",
                             source=updater.FROM_RELEASE, tag="v1.3.0")
    assert release.announce_key() == "v1.3.0"
    for verdict in (updater.UP_TO_DATE, updater.AHEAD, updater.DIVERGED,
                    updater.UNKNOWN):
        assert updater.Status(verdict, "b", behind=3,
                              upstream_oid="1a2b3c4").announce_key() == ""


# ------------------------------------------------------------------ check_git
def _git_check(**kwargs):
    """`check_git` with both of its injection points filled, so nothing runs git."""
    fetched: list[bool] = []
    answer = kwargs.pop("fetch_ok", (True, ""))
    state = kwargs.pop("state", _state(behind=3, upstream_oid="1a2b3c4"))

    def fetch_fn():
        fetched.append(True)
        return answer

    status = updater.check_git(fetch_fn=fetch_fn, state_fn=lambda: state, **kwargs)
    return status, fetched


def test_a_git_check_fetches_and_then_counts(state_file, checkout, build) -> None:
    build("b417c76-dirty")
    status, fetched = _git_check(now=1_000_000.0)
    assert fetched == [True]
    assert status.verdict == updater.UPDATE_AVAILABLE
    assert (status.behind, status.upstream, status.source) == (3, "origin/main",
                                                               updater.FROM_GIT)
    assert status.checked_at == 1_000_000.0


def test_a_git_check_records_only_when_it_fetched_not_what_it_found(
        state_file, checkout, build) -> None:
    """The counts are deliberately *not* cached: they live in `.git`, where a 42 ms
    `git status` reads the current truth. Caching them would create a second answer that
    could disagree with the repository."""
    build("b417c76")
    _status, _fetched = _git_check(now=1_000_000.0)
    saved = updater.read_state()
    assert saved.checked_at == 1_000_000.0
    assert (saved.tag, saved.url, saved.published) == ("", "", "")


def test_a_failed_fetch_still_reports_what_is_already_on_disk(
        state_file, checkout, build) -> None:
    """An offline machine keeps reporting the three commits the last successful fetch
    told it about; only the clock moves, so the next attempt is four hours away."""
    build("b417c76")
    status, _fetched = _git_check(fetch_ok=(False, "could not resolve host"),
                                  now=2_000_000.0)
    assert status.verdict == updater.UPDATE_AVAILABLE and status.behind == 3
    assert updater.read_state().checked_at == 2_000_000.0


def test_a_git_check_preserves_which_commit_was_already_announced(
        state_file, checkout, build) -> None:
    build("b417c76")
    status, _fetched = _git_check(now=1.0)
    assert updater.pending_announcement(status) == "1a2b3c4"
    assert updater.mark_announced("1a2b3c4")
    assert updater.pending_announcement(status) == ""
    # A later check must not forget it.
    status, _fetched = _git_check(now=2.0)
    assert updater.pending_announcement(status) == ""


def test_newer_commits_supersede_the_announced_one(state_file, checkout,
                                                   build) -> None:
    build("b417c76")
    updater.mark_announced("1a2b3c4")
    status, _fetched = _git_check(state=_state(behind=5, upstream_oid="9f8e7d6"))
    assert updater.pending_announcement(status) == "9f8e7d6"


# ------------------------------------------------------------------ check() dispatch
def test_check_takes_the_git_path_in_a_checkout(state_file, checkout, build,
                                                monkeypatch) -> None:
    """And it must not touch the API at all there -- that is the entire point of the
    change: no request, so no shared rate limit to be out of."""
    build("b417c76")
    monkeypatch.setattr(updater, "fetch", lambda root=None: (True, ""))
    monkeypatch.setattr(updater, "git_state",
                        lambda root=None: _state(behind=2, upstream_oid="abc"))

    def explode(*args, **kwargs):
        raise AssertionError("a git checkout must not ask the GitHub API")

    monkeypatch.setattr(updater, "latest_release", explode)
    monkeypatch.setattr(urllib.request, "urlopen", explode)
    status = updater.check()
    assert status.source == updater.FROM_GIT and status.behind == 2


def test_check_falls_back_to_the_api_with_no_dot_git(state_file, release_install,
                                                      build, monkeypatch) -> None:
    build("v1.2.3")
    monkeypatch.setattr(updater, "latest_release",
                        lambda repo=None, timeout=None: updater.Release("v1.3.0"))

    def explode(args, timeout):
        raise AssertionError("there is no .git to fetch into")

    monkeypatch.setattr(updater, "run_git", lambda *a, **k: explode(a, 0))
    status = updater.check()
    assert status.source == updater.FROM_RELEASE and status.tag == "v1.3.0"


# ------------------------------------------------------------------ cached_status, git
def test_the_git_answer_needs_no_network_at_all(state_file, checkout, build,
                                                 monkeypatch) -> None:
    """The asymmetry the change bought: a restart, a tray click or a menu opening reads
    the *current* counts out of `.git` for nothing, and only the fetch is on a four-hour
    clock."""
    build("b417c76")

    def explode(*args, **kwargs):
        raise AssertionError("cached_status must not fetch")

    monkeypatch.setattr(updater, "fetch", explode)
    updater.write_state(updater.State(checked_at=1_000_000.0))
    status = updater.cached_status(state_fn=lambda: _state(behind=4))
    assert status.verdict == updater.UPDATE_AVAILABLE and status.behind == 4
    # The timestamp still comes from the file: it is when we last *fetched*.
    assert status.checked_at == 1_000_000.0


def test_the_cached_git_answer_follows_the_repository_not_the_file(
        state_file, checkout, build) -> None:
    build("b417c76")
    updater.write_state(updater.State(checked_at=1.0))
    assert updater.cached_status(state_fn=lambda: _state(behind=2)).available
    # Somebody pulled by hand between two ticks. Nothing was fetched and nothing was
    # written, and the answer is already right.
    assert not updater.cached_status(state_fn=lambda: _state()).available


# ========================================================== blockers
def _which(found: bool = True):
    return lambda name: ("C:/uv/uv.exe" if found else None)


def test_a_clean_checkout_with_something_to_pull_has_no_blockers() -> None:
    assert updater.blockers(_state(behind=3), _which()) == []
    assert updater.blockers(_state(behind=3, untracked=4), _which()) == [], \
        "an untracked file is not a refusal -- see GitState's docstring"


@pytest.mark.parametrize(("state", "expected"), [
    (updater.GitState(repo=False), "no .git directory"),
    (_state(error="fatal: bad object"), "git could not read this checkout"),
    (updater.GitState(repo=True, detached=True, oid="abc1234"), "HEAD is detached"),
    (_state(branch="wip", upstream=""), "no upstream branch"),
    (_state(ahead=2, behind=3), "diverged"),
    (_state(behind=3, dirty=True), "uncommitted changes"),
])
def test_every_refusal_says_what_is_in_the_way(state, expected: str) -> None:
    reasons = updater.blockers(state, _which())
    assert reasons, "a blocked state has to name its blocker"
    assert any(expected in reason for reason in reasons), reasons


def test_the_dirty_refusal_is_a_sentence_because_it_is_the_common_case() -> None:
    """The owner's own machine is `-dirty` most of the time, so this refusal is what the
    Update button does there most days. It has to say what to do about it."""
    reasons = updater.blockers(_state(behind=3, dirty=True), _which())
    assert reasons == ["the working tree has uncommitted changes -- commit or stash "
                       "them first"]


def test_two_problems_are_both_reported() -> None:
    """A tree that is dirty *and* diverged has two problems, and the person is going to
    meet the second one the moment they fix the first."""
    reasons = updater.blockers(_state(ahead=1, behind=2, dirty=True), _which())
    assert len(reasons) == 2
    assert any("diverged" in reason for reason in reasons)
    assert any("uncommitted" in reason for reason in reasons)


def test_the_detached_refusal_abbreviates_the_commit() -> None:
    """Porcelain hands over all forty characters; the refusal is shown in a
    tooltip-sized OSD line, and seven is the form the rest of this project speaks."""
    state = updater.GitState(repo=True, detached=True,
                             oid="b417c76dbfd4ebd0c2682a3006b43c0cc621e565")
    assert updater.blockers(state, _which())[0] == (
        "HEAD is detached at b417c76 -- check out a branch first")


def test_no_dot_git_is_the_only_reason_reported_when_it_applies() -> None:
    """Nothing else is knowable about an install that is not a checkout, and listing
    "no upstream branch" underneath would be noise."""
    assert updater.blockers(updater.GitState(repo=False), _which(False)) == [
        "this install has no .git directory, so there is nothing to pull "
        "-- download a new copy instead"]


def test_a_missing_uv_is_a_blocker_and_not_a_surprise_halfway_through() -> None:
    """`apply()` stops the running instance before it pulls. A missing `uv` discovered
    after that point would leave the machine with a half-updated checkout and no
    dictation, so everything knowable in advance is asked in advance."""
    reasons = updater.blockers(_state(behind=3), _which(False))
    assert reasons == [updater.UV_MISSING]


def test_blockers_looks_for_uv_on_the_path_by_default(monkeypatch) -> None:
    import shutil

    seen: list[str] = []
    monkeypatch.setattr(shutil, "which", lambda name: seen.append(name) or "uv")
    updater.blockers(_state(behind=3))
    assert seen == ["uv"]


# ========================================================== apply
class _FakeService:
    """`service`'s three-method surface, and a record of what was asked of it.

    The field the tests care about by name is `stops`: a refusal must leave the running
    instance alone, and "printed a refusal" and "printed a refusal after killing
    dictation" are not the same outcome.
    """

    def __init__(self, running: bool = True, stop_ok: bool = True,
                 start_ok: bool = True) -> None:
        self.running = running
        self.stop_ok = stop_ok
        self.start_ok = start_ok
        self.stops = 0
        self.starts = 0

    def is_running(self) -> bool:
        return self.running

    def stop(self) -> tuple[bool, str]:
        self.stops += 1
        if self.stop_ok:
            self.running = False
            return True, "stopped (pid 1234)"
        return False, "WM_CLOSE to pid 1234 was refused"

    def start(self) -> tuple[bool, str]:
        self.starts += 1
        if self.start_ok:
            self.running = True
            return True, "started (pid 5678)"
        return False, "the process was launched but never registered its window"


def _steps(*codes: int):
    """A runner for `apply()`: records each argv and answers with the next exit code."""
    ran: list[list[str]] = []
    queue = list(codes) or [0]

    def run(argv, cwd, report):
        ran.append([str(part) for part in argv])
        report(f"(output of {argv[0]})")
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return run, ran


def _apply(state, *, service=None, codes=(0, 0), uv=True, lines=None):
    control = service if service is not None else _FakeService()
    runner, ran = _steps(*codes)
    said: list[str] = lines if lines is not None else []
    outcome = updater.apply(root="D:/nowhere", report=said.append,
                            state_fn=lambda: state, runner=runner, control=control,
                            which=_which(uv))
    return outcome, control, ran, said


@pytest.mark.parametrize("state", [
    updater.GitState(repo=False),
    _state(error="fatal: bad object"),
    updater.GitState(repo=True, detached=True, oid="abc1234"),
    _state(branch="wip", upstream=""),
    _state(ahead=2, behind=3),
    _state(behind=3, dirty=True),
])
def test_a_refusal_changes_nothing_and_stops_nothing(state) -> None:
    """The property with a test of its own because getting it wrong is unforgivable: the
    owner clicks Update on a dirty tree, and the *only* thing that may happen is a
    message. No stop, no pull, no sync, no restart."""
    outcome, control, ran, said = _apply(state)
    assert not outcome.ok
    assert outcome.reasons and outcome.message
    assert (control.stops, control.starts) == (0, 0)
    assert outcome.stopped is False and outcome.pulled is False
    assert ran == []
    assert all(line.startswith("cannot update:") for line in said)


def test_a_missing_uv_refuses_before_anything_is_stopped() -> None:
    outcome, control, ran, _said = _apply(_state(behind=3), uv=False)
    assert not outcome.ok and outcome.reasons == (updater.UV_MISSING,)
    assert (control.stops, ran) == (0, [])


def test_nothing_to_pull_is_not_a_failure() -> None:
    """Up to date, or ahead of the remote. `git pull` would print "Already up to date"
    and a restart for nothing is worse than no restart."""
    for state in (_state(), _state(ahead=3), _state(dirty=False)):
        outcome, control, ran, said = _apply(state)
        assert outcome.ok and not outcome.pulled
        assert (control.stops, control.starts, ran) == (0, 0, [])
        assert said and "nothing to pull" in said[-1] or "up to date" in said[-1]


def test_the_happy_path_is_stop_pull_sync_start_in_that_order() -> None:
    outcome, control, ran, said = _apply(_state(behind=3))
    assert outcome.ok
    assert (outcome.stopped, outcome.pulled, outcome.synced, outcome.restarted) == (
        True, True, True, True)
    assert control.stops == 1
    assert ran[0][:2] == ["git", "-C"]
    assert ran[0][-2:] == ["pull", "--ff-only"]
    assert ran[1] == ["uv", "sync"]
    assert ran[2] == updater.restart_argv(), "the restart is the third command"
    assert len(ran) == 3
    assert "restarted" in outcome.message


def test_the_restart_is_a_new_process_and_not_this_one() -> None:
    """The bug of 2026-09-09, as a test. Everything in `pushtotalk.*` was imported before
    `git pull`, so a restart run from here uses the *old* `service.pythonw()` -- which is
    how a machine ended up starting the app with the base interpreter and dying on
    `ModuleNotFoundError: No module named 'av'`, one commit after that was fixed.
    """
    outcome, control, ran, _said = _apply(_state(behind=3))
    assert outcome.restarted is True
    assert control.starts == 0, "the update process must not start the app itself"
    assert ran[-1][1:] == ["-m", "pushtotalk", "start"]


def test_the_restart_runs_the_interpreter_this_process_is_running() -> None:
    """`sys.executable` is guaranteed to exist -- we are inside it -- including after a
    `uv sync` that failed. Which interpreter the *app* is then started with is
    `service.pythonw()`'s decision, read from the new code, which is the whole point."""
    assert updater.restart_argv()[0] == sys.executable
    assert updater.restart_argv()[1:] == ["-m", "pushtotalk", "start"]


def test_a_restart_that_cannot_be_launched_at_all_falls_back_to_this_process() -> None:
    """`_stream` answers -1 when the command could not be run. An update must never end
    having made no attempt, so the older in-process start is better than nothing."""
    outcome, control, ran, said = _apply(_state(behind=3), codes=(0, 0, -1))
    assert outcome.restarted is True
    assert control.starts == 1
    assert len(ran) == 3
    assert any("from the update process" in line for line in said)


def test_the_pull_is_fast_forward_only_and_never_a_merge() -> None:
    """A divergence has already been refused, and a command with nobody watching the
    merge must fail rather than invent a commit -- including when the remote has been
    rewritten between the check and the pull."""
    _outcome, _control, ran, _said = _apply(_state(behind=3))
    assert "--ff-only" in ran[0]
    assert "merge" not in ran[0] and "--no-ff" not in ran[0] and "--rebase" not in ran[0]


def test_an_instance_that_was_not_running_is_not_started_by_an_update() -> None:
    service = _FakeService(running=False)
    outcome, control, ran, said = _apply(_state(behind=3), service=service)
    assert outcome.ok and outcome.pulled and outcome.synced
    assert (control.stops, control.starts) == (0, 0)
    assert outcome.stopped is False and outcome.restarted is False
    assert len(ran) == 2, "it still pulls and syncs"
    assert "ptt start" in outcome.message
    assert any("nothing running to stop" in line for line in said)


def test_a_stop_that_fails_aborts_before_the_pull() -> None:
    """Pulling underneath a live process is exactly the state this whole separate-process
    dance exists to avoid."""
    service = _FakeService(stop_ok=False)
    outcome, control, ran, _said = _apply(_state(behind=3), service=service)
    assert not outcome.ok and "could not stop" in outcome.message
    assert ran == [] and control.starts == 0


def test_a_failed_pull_puts_the_app_back() -> None:
    """Leaving the owner with no dictation is a worse outcome than leaving them where
    they were; the failure is on screen and in logs/update.log either way."""
    outcome, control, ran, said = _apply(_state(behind=3), codes=(1, 0))
    assert not outcome.ok and "git pull --ff-only failed" in outcome.message
    assert outcome.pulled is False and outcome.synced is False
    assert [argv for argv in ran if argv[:2] == ["uv", "sync"]] == [], \
        "uv sync must not run after a failed pull"
    assert ran[-1] == updater.restart_argv(), "the app is put back"
    assert (control.stops, len(ran)) == (1, 2)
    assert outcome.restarted is True


def test_a_failed_sync_says_the_code_is_new_and_the_deps_may_not_be() -> None:
    outcome, control, ran, _said = _apply(_state(behind=3), codes=(0, 2, 0))
    assert not outcome.ok
    assert outcome.pulled is True and outcome.synced is False
    assert "uv sync failed" in outcome.message and "code is new" in outcome.message
    assert (control.stops, outcome.restarted) == (1, True)
    assert len(ran) == 3 and ran[-1] == updater.restart_argv()


def test_a_start_that_fails_is_reported_rather_than_hidden() -> None:
    """A start that *ran* and failed is not retried in this process: the fallback would
    be the older code, which is exactly what the spawn exists to get away from."""
    outcome, control, _ran, said = _apply(_state(behind=3), codes=(0, 0, 1))
    assert outcome.ok and outcome.restarted is False
    assert control.starts == 0
    assert "ptt start" in outcome.message
    assert any("could not start PushToTalk again (exit 1)" in line for line in said)


def test_every_line_reaches_the_caller_and_the_outcome() -> None:
    """The caller streams them to a console *and* to logs/update.log, so a transcript
    exists even for a window nobody watched -- and `Outcome.lines` is the same list, for
    a caller that would rather have it at the end."""
    outcome, _control, _ran, said = _apply(_state(behind=3))
    assert said == list(outcome.lines)
    assert any(line.startswith("$ ") for line in said) is False, \
        "the '$ command' echo comes from _stream, which a test runner replaces"
    assert any("3 commits behind" in line for line in said)


def test_apply_reports_before_it_acts() -> None:
    """The first thing said is what it is about to do, so a console that dies in the
    middle still says which pull it was."""
    _outcome, _control, _ran, said = _apply(_state(behind=3))
    assert "pulling origin/main into main" in said[0]


# ------------------------------------------------------------------ spawn_apply
def test_the_update_process_is_separate_and_gets_a_real_console(monkeypatch) -> None:
    """Three decisions pinned at once, all of them documented in CLAUDE.md:

    * a **separate process**, because the running instance holds its own venv open and
      is about to be stopped by the thing doing the updating;
    * `CREATE_NEW_CONSOLE`, the one deliberate exception to this project's
      no-stray-console work -- git and uv print for minutes and somebody has to see it;
    * the **base** interpreter, not the venv's, so `uv sync` is not asked to replace
      files this process has open.
    """
    from pushtotalk import service

    seen: dict = {}

    def spawn(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return object()

    ok, message = updater.spawn_apply(root="D:/nowhere", spawn=spawn)
    assert ok and message
    assert seen["argv"][1:] == ["-m", "pushtotalk", "update", "--apply", "--pause"]
    assert seen["argv"][0] == str(service.base_python())
    assert seen["kwargs"]["creationflags"] == service.CREATE_NEW_CONSOLE
    assert Path(seen["kwargs"]["cwd"]) == Path("D:/nowhere")


def test_the_update_process_does_not_get_detached_process(monkeypatch) -> None:
    """The flag CLAUDE.md's stray-console decision measured into being the *cause* of a
    visible console: with no console at all on the trampoline, Windows allocates the
    grandchild a fresh one. Here a console is wanted, so it is asked for by name --
    and `DETACHED_PROCESS` must still be absent, asserted by value rather than by
    assuming the number happens to match."""
    from pushtotalk import service

    seen: dict = {}
    updater.spawn_apply(root="D:/nowhere",
                        spawn=lambda argv, **kwargs: seen.update(kwargs))
    assert not seen["creationflags"] & service.DETACHED_PROCESS


def test_a_spawn_that_fails_is_reported_not_raised() -> None:
    def spawn(argv, **kwargs):
        raise OSError("the interpreter is gone")

    ok, message = updater.spawn_apply(root="D:/nowhere", spawn=spawn)
    assert not ok and "the interpreter is gone" in message


# ------------------------------------------------------------------ logs/update.log
def test_the_transcript_is_appended_with_a_timestamp(tmp_path) -> None:
    path = tmp_path / "update.log"
    assert updater.append_log("first", path)
    assert updater.append_log("second", path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].endswith(" first") and lines[1].endswith(" second")
    # A date at the front, so two updates a month apart are told apart.
    assert lines[0][:2] == "20"


def test_the_transcript_is_not_the_app_s_own_rotating_log() -> None:
    """Mechanical, not tidiness: the update runs in a second process while the instance
    that owns pushtotalk.log's RotatingFileHandler is still alive, and two processes on
    one rotating file means a rename that fails when the other holds the handle."""
    assert cfg.UPDATE_LOG_FILE.endswith("update.log")
    assert "pushtotalk.log" not in cfg.UPDATE_LOG_FILE
    assert cfg.LOG_DIR in cfg.UPDATE_LOG_FILE


def test_an_unwritable_transcript_is_false_rather_than_an_exception(tmp_path) -> None:
    blocked = tmp_path / "update.log"
    blocked.mkdir()
    assert updater.append_log("a line", blocked) is False


# ------------------------------------------------------------------ the guard
def test_nothing_here_fetches_for_real(monkeypatch, checkout) -> None:
    """The guard that keeps this suite safe to run on the owner's own machine. Every git
    entry point takes an injected runner, so with `subprocess` disarmed the whole
    decision surface still works -- and if a future edit reaches for the real command,
    this fails instead of pulling somebody's tree."""
    import subprocess as sp

    def explode(*args, **kwargs):
        raise AssertionError("a test tried to run a subprocess")

    monkeypatch.setattr(sp, "run", explode)
    monkeypatch.setattr(sp, "Popen", explode)
    monkeypatch.setattr(urllib.request, "urlopen", explode)

    run, _calls = _runner((0, _porcelain(behind=2), ""), (0, "1a2b3c4", ""))
    state = updater.git_state(run=run)
    assert updater.compare_commits(state)[0] == updater.UPDATE_AVAILABLE
    assert updater.fetch(run=lambda args, timeout: (0, "", "")) == (True, "")
    assert updater.blockers(state, _which()) == []
    runner, ran = _steps(0, 0)
    outcome = updater.apply(root=checkout, state_fn=lambda: state, runner=runner,
                            control=_FakeService(), which=_which())
    assert outcome.ok and len(ran) == 3, "pull, sync and the fresh-process restart"
