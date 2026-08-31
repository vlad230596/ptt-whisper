"""Which build is running.

The point of `version.py` is that nobody maintains the number by hand, so what is worth
testing is the *resolution order* and the two parsers -- not the value, which is
different on every commit. `resolve()` is deliberately separate from the cached
`describe()` so these can drive it without fighting a module-level cache.
"""

from __future__ import annotations

import pytest

from pushtotalk import version


# ------------------------------------------------------------------ the stamp
def test_a_working_copy_stamp_is_recognised_as_unsubstituted() -> None:
    """The file shipped in the repo still holds the literal `git archive` placeholders.

    This is the whole mechanism by which a checkout is told apart from a release zip: if
    `parse_stamp` ever accepted these, every developer machine would report `$Format:...`
    as its version and git would never be consulted.
    """
    assert version.parse_stamp(version.STAMP_PATH.read_text(encoding="utf-8")) is None


def test_a_substituted_stamp_yields_the_tag_and_its_date() -> None:
    build = version.parse_stamp(
        "describe: v1.2.3\ncommit: abc1234def\ndate: 2026-08-29T12:07:33+03:00\n"
    )
    assert build == version.Build("v1.2.3", "2026-08-29 12:07", "release")


def test_an_untagged_release_falls_back_to_the_short_commit() -> None:
    """`%(describe:tags)` substitutes to nothing in a repo with no tags reachable, which
    is exactly the state this project is in today -- verified against a real
    `git archive`. An empty version string would be worse than a commit."""
    build = version.parse_stamp(
        "describe: \ncommit: 5be73e8281ee17bfe94f0639f374e5af057c8658\n"
        "date: 2026-08-29T00:53:39+03:00\n"
    )
    assert build is not None
    assert build.version == "5be73e8"


def test_a_stamp_with_neither_describe_nor_commit_is_not_a_stamp() -> None:
    assert version.parse_stamp("date: 2026-08-29T00:53:39+03:00\n") is None


def test_comment_lines_and_blank_lines_are_ignored() -> None:
    build = version.parse_stamp(
        "# a comment with no colon-value pair worth reading\n\ndescribe: v9.9.9\n"
    )
    assert build is not None and build.version == "v9.9.9"


# ------------------------------------------------------------------ dates
@pytest.mark.parametrize(
    ("iso", "expected"),
    [
        ("2026-08-29T12:07:33+03:00", "2026-08-29 12:07"),
        ("2026-08-29T00:53:39Z", "2026-08-29 00:53"),
        ("", ""),
        # Passed through rather than dropped: an unexpected shape is still information.
        ("yesterday", "yesterday"),
    ],
)
def test_format_date(iso: str, expected: str) -> None:
    assert version.format_date(iso) == expected


def test_minutes_are_kept_because_several_builds_a_day_is_the_case_that_matters() -> None:
    morning = version.format_date("2026-08-29T09:00:00+03:00")
    evening = version.format_date("2026-08-29T21:30:00+03:00")
    assert morning != evening


# ------------------------------------------------------------------ resolution order
def test_a_release_stamp_wins_over_git(monkeypatch) -> None:
    """A release zip carries no `.git`, but it may well be unpacked *inside* one. What
    is baked in at build time is the answer there, not whatever repo it landed in."""
    monkeypatch.setattr(version, "_from_stamp",
                        lambda: version.Build("v1.2.3", "2026-08-29 12:07", "release"))
    monkeypatch.setattr(version, "_from_git",
                        lambda: version.Build("deadbee", "2020-01-01 00:00", "git"))
    assert version.resolve().source == "release"


def test_git_is_used_when_the_stamp_is_unsubstituted(monkeypatch) -> None:
    monkeypatch.setattr(version, "_from_stamp", lambda: None)
    monkeypatch.setattr(version, "_from_git",
                        lambda: version.Build("deadbee", "2020-01-01 00:00", "git"))
    assert version.resolve().source == "git"


def test_the_declared_package_version_is_the_last_resort(monkeypatch) -> None:
    """No stamp and no git -- a copied directory. Says so rather than inventing a date."""
    monkeypatch.setattr(version, "_from_stamp", lambda: None)
    monkeypatch.setattr(version, "_from_git", lambda: None)
    build = version.resolve()
    assert build.source == "package"
    assert build.date == ""


def test_a_git_failure_degrades_instead_of_raising(monkeypatch) -> None:
    """No git on PATH is an ordinary state on a machine that unpacked a release."""
    monkeypatch.setattr(version, "_git", lambda *a: None)
    assert version._from_git() is None


def test_git_is_never_allowed_to_pop_a_console(monkeypatch) -> None:
    """This module is imported by a process running under a windowed interpreter. A
    subprocess without CREATE_NO_WINDOW there puts a console window on screen -- the
    exact bug `--hide-console` and service.py's flag note exist for."""
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        raise OSError("not today")

    monkeypatch.setattr(version.subprocess, "run", fake_run)
    version._git("describe")
    assert seen["creationflags"] & version.CREATE_NO_WINDOW
    assert seen["timeout"] == version.GIT_TIMEOUT_SEC


# ------------------------------------------------------------------ presentation
def test_short_is_the_version_and_nothing_else() -> None:
    """The commit date is deliberately absent here. It does not change between restarts
    of the same commit, so "version + date" next to a running instance reads like a build
    stamp that never updates -- which is how it was first read. The tray line and
    `ptt status` put the process's own start time there instead."""
    assert version.Build("abc1234", "2026-08-29 12:07").short() == "abc1234"


def test_line_labels_the_date_as_the_commit_and_names_the_source() -> None:
    assert version.Build("v1.2.3", "2026-08-29 12:07", "release").line() == (
        "PushToTalk v1.2.3 (commit 2026-08-29 12:07) [release]"
    )


def test_line_omits_an_empty_date_rather_than_showing_empty_brackets() -> None:
    assert version.Build("0.1.0").line() == "PushToTalk 0.1.0 [package]"


# ------------------------------------------------------------------ how old is it
@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0s"),
        (42, "42s"),
        (59, "59s"),
        (60, "1m"),
        (599, "9m"),
        (3599, "59m"),
        (3600, "1h"),
        (11520, "3h 12m"),
        (86399, "23h 59m"),
        (86400, "1d"),
        (200000, "2d 7h"),
        # A clock that moved backwards must not print a negative age.
        (-5, "0s"),
    ],
)
def test_format_age(seconds: float, expected: str) -> None:
    assert version.format_age(seconds) == expected


def test_format_age_never_prints_a_zero_unit() -> None:
    """`3h 0m` and `1d 0h` are noise -- the question is only ever "roughly how long"."""
    assert version.format_age(3600) == "1h"
    assert version.format_age(86400) == "1d"


def test_describe_is_cached(monkeypatch) -> None:
    """It is called from the tray menu, two window titles and the log line; three
    `git describe` calls per start for an answer that cannot change is waste."""
    monkeypatch.setattr(version, "_cached", None)
    calls = []

    def counted() -> version.Build:
        calls.append(1)
        return version.Build("abc1234")

    monkeypatch.setattr(version, "resolve", counted)
    assert version.describe() is version.describe()
    assert len(calls) == 1


def test_the_real_build_resolves_to_something_usable() -> None:
    """Not an assertion about the value -- it changes every commit -- but about there
    always being one, from one of the three known sources."""
    build = version.describe()
    assert build.version
    assert build.source in ("release", "git", "package")
