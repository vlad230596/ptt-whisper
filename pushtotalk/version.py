"""Which build is running, resolved rather than maintained by hand.

The question this answers is the one that comes up while experimenting: *is the instance
in the tray the code I just changed, or the one from this morning?* A hand-edited version
string cannot answer it -- it is only ever right on the commit that bumped it -- so
nothing here is written by a person. Three sources are tried, in order:

* **`_build_stamp.txt`**, when its `$Format:...$` placeholders have been substituted.
  `git archive` does that, and `git archive` is exactly what `release.yml` publishes, so
  a downloaded release knows its own tag without carrying a `.git` directory. In a
  working copy the file still holds the literal placeholders, which is how it is told
  apart from a substituted one (see `_from_stamp`).
* **`git describe`** in the project root -- the normal case here, since the working copy
  *is* the checkout (see CLAUDE.md's Layout section). This is what makes the version
  follow the tag automatically: no tag yet gives the short commit, `v1.2.3` on the nose
  gives `v1.2.3`, and commits past a tag give `v1.2.3-4-gabc1234`. A dirty tree says so.
* **`__version__`**, the declared package version, when there is neither. Honest about
  knowing nothing more precise: `source` reads `"package"` and there is no date.

Two details that are not cosmetic:

* Every `git` call passes `CREATE_NO_WINDOW`. This module is imported by a process that
  usually runs under a windowless interpreter, and a subprocess without that flag pops a
  console window on screen for as long as it runs -- the same family of bug as the one
  documented in `service.pythonw`.
* The result is resolved once and cached. `describe()` is called from the tray menu, the
  window titles and the log line, and shelling out to git three times per start for an
  answer that cannot change mid-process is waste.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import __version__

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STAMP_PATH = Path(__file__).resolve().parent / "_build_stamp.txt"

# Long enough for a cold git on a slow disk, short enough that a hung git never delays
# the tray icon appearing.
GIT_TIMEOUT_SEC = 5.0

CREATE_NO_WINDOW = 0x08000000

# What an unsubstituted `git archive` placeholder looks like in the working copy.
_PLACEHOLDER = "$Format:"


@dataclass(frozen=True, slots=True)
class Build:
    """What is running: a version, when its commit was made, and where that was learnt."""

    version: str
    date: str = ""
    source: str = "package"

    def short(self) -> str:
        """For a window title or a menu item: the version and nothing else.

        The commit date deliberately does *not* come along. It is the same string across
        every restart of the same commit, so a line-up of "version + date" reads like a
        build stamp that is never updating -- which is how the owner first read it. What
        answers "did this instance start five minutes ago or three hours ago" is the
        process's own start time, alongside this; see `format_age` and
        `service.instance_started`.
        """
        return self.version

    def line(self) -> str:
        """For `--version`, the log and `ptt doctor`: everything, labelled.

        The date is named `commit` rather than left bare, because that is what it is --
        when this *code* was written, not when the running instance started, and the two
        were easy to confuse while the label was missing. The source is worth printing
        too: `git` means the number was read from this checkout a moment ago, `release`
        that it was baked in when the zip was built, and `package` that neither was
        available and this is only what `__init__.py` declares.
        """
        dated = f" (commit {self.date})" if self.date else ""
        return f"PushToTalk {self.version}{dated} [{self.source}]"


def _git(*args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SEC, creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("git %s failed: %s", " ".join(args), exc)
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def format_date(iso: str) -> str:
    """`2026-08-29T12:07:33+03:00` -> `2026-08-29 12:07`.

    Minutes, not just the date: several builds a day is the whole point of asking.
    Anything unparseable is passed through rather than dropped -- a date in a shape this
    did not expect is still more informative than an empty string.
    """
    iso = iso.strip()
    if len(iso) >= 16 and iso[10:11] == "T":
        return f"{iso[:10]} {iso[11:16]}"
    return iso


def format_age(seconds: float) -> str:
    """A duration a person can read at a glance: `42s`, `5m`, `3h 12m`, `2d 3h`.

    Two units at most, and never a unit that is zero -- the question being answered is
    "five minutes ago or three hours ago", which needs one significant figure and a
    second only for cross-checking. Negative input (a clock that moved) reads as `0s`
    rather than as something impossible.
    """
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, _ = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"


def parse_stamp(text: str) -> Build | None:
    """A substituted `_build_stamp.txt`, or None if it still holds the placeholders."""
    fields: dict[str, str] = {}
    for raw in text.splitlines():
        key, sep, value = raw.partition(":")
        if not sep:
            continue
        value = value.strip()
        if not value or value.startswith(_PLACEHOLDER):
            continue
        fields[key.strip()] = value
    version = fields.get("describe") or fields.get("commit", "")[:7]
    if not version:
        return None
    return Build(version, format_date(fields.get("date", "")), "release")


def _from_stamp() -> Build | None:
    try:
        text = STAMP_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    return parse_stamp(text)


def _from_git() -> Build | None:
    version = _git("describe", "--tags", "--always", "--dirty")
    if not version:
        return None
    date = _git("log", "-1", "--format=%cI")
    return Build(version, format_date(date or ""), "git")


def resolve() -> Build:
    """Work it out from scratch. `describe()` is the cached entry point callers want."""
    return _from_stamp() or _from_git() or Build(__version__)


_cached: Build | None = None


def describe() -> Build:
    global _cached
    if _cached is None:
        _cached = resolve()
    return _cached
