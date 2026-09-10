"""Notice that this checkout is behind `origin/main`, and pull it forward on request.

**What "a new version" means here is a commit, not a release.** That is the owner's
decision, made after the first version of this module measured the situation:
`vlad230596/ptt-whisper` has **no tags and no releases at all** -- the owner pushes
commits straight to `main` -- so a release-based check could only ever answer "unknown".
The normal case on every machine the owner uses is also the easy one: the working copy
*is* the checkout (see CLAUDE.md's Layout), so the question can be asked of git directly.

Two paths, therefore, and the first one is the one that runs:

* **A git checkout** (`.git` present): `git fetch` the remote quietly, then count how far
  behind the tracking branch this checkout is. **No GitHub API call at all** -- no rate
  limit, no `urllib`, and it works on a private repository or behind a proxy where the
  API would not. It also reports *ahead* and *diverged*, which a development machine
  genuinely is: a checkout with unpushed commits must never be told it is out of date.
* **No `.git`** (an unpacked release zip): the GitHub releases API, `latest_release()`
  below, unchanged from the first version of this module. It answers "unknown" today
  because there are no releases, and that stays correct. Such an install cannot pull
  itself forward either, so the tray action opens the releases page in a browser instead
  (the owner's call: *"если .git нет — просто открывает страницу релиза"*).

**Why the git path is not just a nicer spelling of the same thing.** The unauthenticated
GitHub API allows 60 requests per hour **per IP**, and on this machine -- behind a
corporate NAT -- `GET /rate_limit` reported `X-RateLimit-Used: 60`,
`X-RateLimit-Remaining: 0` *before this feature existed*, from other traffic sharing the
address. The very first real call of `latest_release()` against the finished code came
back **HTTP 403 in 228 ms**, not the 404 the empty repository would otherwise have given.
`git fetch` speaks to the git endpoints, which have no such shared budget, and it is what
the owner would type by hand anyway.

**`git fetch` is still a network operation and a write into `.git`**, so it keeps
everything the API call had: the same daemon-thread cadence (startup, then every
`update_check_hours`), the same `is_due` gate so an instance restarted six times in an
afternoon fetches once, an explicit timeout (`UPDATE_FETCH_TIMEOUT_SEC`), and
`GIT_TERMINAL_PROMPT=0` plus `stdin=DEVNULL` so a repository wanting credentials fails
fast instead of hanging a background thread on a prompt nobody can see.

**Every git subprocess passes `CREATE_NO_WINDOW`**, for the reason `version.py` documents
at length: this module is imported by a process running under a windowed interpreter, and
a subprocess without that flag puts a console window on screen for as long as it runs.

**Nothing on the *checking* side raises.** An update check is the least important thing
this program does, so a missing git, a DNS failure, an offline machine, a proxy eating
the connection, a rate limit, a repository with no releases and a `.git` that has been
corrupted are all the same thing to every caller: one `log.info` and a `Status` reading
`unknown`. The *applying* side is the opposite -- it is a rare, explicit, user-initiated
action, and it reports every reason it will not proceed.

The state file (`logs/update_state.json`) is bookkeeping this feature keeps about itself
-- when it last fetched, and which upstream commit has already had its banner -- and
deliberately not `settings.json`, which holds preferences a person chose. Note what is
*not* cached on the git path: the behind/ahead counts. Those are read out of the local
repository every time, because they are local, free and cannot go stale.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Protocol, Sequence

from . import config as cfg
from .version import describe

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# See the module docstring, and `version.py`'s own note on the same flag.
CREATE_NO_WINDOW = 0x08000000

# The five answers a check can give. English tokens, the same convention
# `archive.verdict()`'s unreviewed/confirmed/corrected already uses -- anything shown to
# a person is formatted at the call site, not stored.
#
# `ahead` and `diverged` exist because of the constraint that a development machine must
# never be nagged. They are not flavours of "up to date": there *is* a difference between
# this checkout and the remote, and saying "up to date" would be a small lie in the one
# place someone might act on it. Neither is a flavour of "available" either, since
# `git pull --ff-only` has nothing to do in the first case and refuses in the second --
# `available` means precisely "there is something this program could pull".
UPDATE_AVAILABLE = "available"
UP_TO_DATE = "current"
AHEAD = "ahead"
DIVERGED = "diverged"
UNKNOWN = "unknown"
VERDICTS = (UPDATE_AVAILABLE, UP_TO_DATE, AHEAD, DIVERGED, UNKNOWN)

# Which of the two paths in the module docstring produced a `Status`. Worth carrying,
# because the vocabulary differs: `behind`/`upstream` mean something on one, `tag`/`url`
# on the other, and the tray line and the CLI both have to say the right one.
FROM_GIT = "git"
FROM_RELEASE = "release"


# =========================================================== the git path (the normal one)
@dataclass(frozen=True, slots=True)
class GitState:
    """Everything one `git status --porcelain=v2 --branch` says about this checkout.

    One subprocess for all of it, measured at **42-45 ms** over three runs on this
    checkout -- oid, branch, upstream, both counts *and* dirtiness, where the obvious
    spelling (`rev-parse` + `rev-list --count` + `describe --dirty`) would have been
    three or four. `--porcelain=v2` rather than v1 because the `# branch.ab +N -M` header
    only exists there.

    `repo` False means this install has no `.git` at all -- the release-zip case, not an
    error. `error` carries git's own words when there is a `.git` but the command failed
    (a corrupted repository, a git that is not installed, a timeout).

    `dirty` is **tracked** modifications only, deliberately matching what
    `git describe --dirty` reports and therefore what the `-dirty` in this build's own
    version string means -- one word, one meaning, in both places. Untracked files are
    counted separately in `untracked` and are *not* a refusal: `git pull --ff-only` only
    fails on an untracked file it would actually have to overwrite, and refusing on any
    untracked file at all would make the update unusable on a machine with a stray note
    in the tree. If it does fail for that reason, git says so in the console.
    """

    repo: bool = False
    oid: str = ""
    branch: str = ""
    detached: bool = False
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    dirty: bool = False
    untracked: int = 0
    upstream_oid: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        """Whether the counts below can be believed at all."""
        return self.repo and not self.error and not self.detached and bool(self.upstream)


def parse_porcelain(text: str) -> GitState:
    """`git status --porcelain=v2 --branch` output -> a `GitState`. Pure, never raises.

    The header lines are the interesting ones:

        # branch.oid b417c76dbfd4...        or `(initial)` on an empty repository
        # branch.head main                  or `(detached)`
        # branch.upstream origin/main       absent entirely when there is no upstream
        # branch.ab +0 -0                   ahead, behind; absent with no upstream

    and everything after them is a change: `1`/`2` a tracked change, `u` an unmerged
    path (a conflict), `?` an untracked file. A malformed or truncated line is skipped
    rather than raising -- this is fed the output of a subprocess, and a parser that can
    throw would take the watchdog thread with it.

    `repo` is left False here: this function is told nothing about whether a `.git`
    exists, and `git_state()` is what decides that. It sets `repo=True` before parsing.
    """
    oid = branch = upstream = ""
    detached = False
    ahead = behind = untracked = 0
    dirty = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if not line.startswith("# "):
            kind = line[0]
            if kind in ("1", "2", "u"):
                dirty = True
            elif kind == "?":
                untracked += 1
            continue
        parts = line[2:].split()
        if len(parts) < 2:
            continue
        key, value = parts[0], parts[1]
        if key == "branch.oid":
            oid = "" if value.startswith("(") else value
        elif key == "branch.head":
            if value == "(detached)":
                detached = True
            else:
                branch = value
        elif key == "branch.upstream":
            upstream = value
        elif key == "branch.ab":
            for token in parts[1:]:
                try:
                    number = int(token[1:])
                except ValueError:
                    continue
                if token[0] == "+":
                    ahead = number
                elif token[0] == "-":
                    behind = number
    return GitState(repo=True, oid=oid, branch=branch, detached=detached,
                    upstream=upstream, ahead=ahead, behind=behind, dirty=dirty,
                    untracked=untracked)


# What a `run` callable has to look like: the git arguments *after* `git -C <root>`, plus
# a timeout, answering (returncode, stdout, stderr). Injectable everywhere below so that
# no test in this suite runs git against the real repository.
GitRunner = Callable[[Sequence[str], float], "tuple[int, str, str]"]


def _git_env() -> dict[str, str]:
    """The environment every git call here gets.

    `GIT_TERMINAL_PROMPT=0` is the load-bearing one: a repository that wants credentials
    would otherwise block on a prompt, and the two places this runs are a background
    daemon thread (where nobody can see it) and the apply path (where the app has already
    been stopped). Failing fast and saying so is the only useful behaviour.
    """
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def run_git(args: Sequence[str], timeout: float,
            root: str | Path | None = None) -> tuple[int, str, str]:
    """One git subprocess. `(returncode, stdout, stderr)`; never raises.

    A returncode of -1 with the failure in `stderr` covers "git is not installed",
    "git hung and was killed at the timeout" and anything else `subprocess` can throw,
    so every caller has exactly one shape to read.
    """
    argv = ["git", "-C", str(root or PROJECT_ROOT), *args]
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=CREATE_NO_WINDOW, env=_git_env(),
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return -1, "", f"git {' '.join(args)} did not finish in {timeout:g}s"
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", f"git {' '.join(args)} could not be run: {exc}"
    return result.returncode, result.stdout, result.stderr


def is_git_checkout(root: str | Path | None = None) -> bool:
    """Whether this install is a checkout, asked of the filesystem rather than of git.

    `Path(root)/".git"` and not `git rev-parse`, on purpose: an unpacked release zip
    dropped *inside* somebody else's repository would make `git rev-parse` answer about
    **their** repository, and this program would then cheerfully offer to pull it. A
    `.git` that is a *file* rather than a directory counts too -- that is a worktree or a
    submodule, and both are real checkouts of this project.
    """
    return (Path(root or PROJECT_ROOT) / ".git").exists()


def git_state(root: str | Path | None = None, run: GitRunner | None = None,
              timeout: float | None = None) -> GitState:
    """Where this checkout stands relative to its tracking branch. No network. Never raises.

    Reads only what is already in `.git`, so it is local, free (42-45 ms) and can be
    asked as often as anything wants -- which is what lets the behind/ahead counts stay
    out of the state cache entirely.

    The second subprocess, `rev-parse --short`, runs **only when there is something to
    pull**: its only consumer is "which upstream commit have I already put a banner up
    for", and asking for it on a checkout that is up to date would be a subprocess a
    tick per hour for a string nobody reads.
    """
    if not is_git_checkout(root):
        return GitState(repo=False)
    runner = run or (lambda args, seconds: run_git(args, seconds, root))
    seconds = cfg.UPDATE_GIT_TIMEOUT_SEC if timeout is None else timeout
    code, out, err = runner(("status", "--porcelain=v2", "--branch"), seconds)
    if code != 0:
        detail = (err or out).strip().splitlines()
        return GitState(repo=True,
                        error=detail[-1] if detail else f"git status exited {code}")
    state = parse_porcelain(out)
    if state.behind and state.upstream:
        code, out, _err = runner(("rev-parse", "--short", state.upstream), seconds)
        if code == 0:
            state = replace(state, upstream_oid=out.strip())
    return state


def fetch(root: str | Path | None = None, timeout: float | None = None,
          run: GitRunner | None = None) -> tuple[bool, str]:
    """`git fetch --quiet`, the one thing here that touches the network. Never raises.

    No refspec and no remote named: with no arguments git fetches the remote configured
    for the current branch through its own refspec, which is exactly what updates
    `refs/remotes/origin/*` and exactly what a person would have typed. Narrowing it to
    one branch would buy nothing measurable against 783 ms and would need the remote name
    parsed out of `branch.upstream`, which is not reliably splittable on the first slash.

    `--quiet` because nobody is watching: the answer this produces is a tray badge, and
    what matters afterwards is `git_state()`, not git's progress output.
    """
    runner = run or (lambda args, seconds: run_git(args, seconds, root))
    seconds = cfg.UPDATE_FETCH_TIMEOUT_SEC if timeout is None else timeout
    started = time.monotonic()
    code, out, err = runner(("fetch", "--quiet"), seconds)
    elapsed = time.monotonic() - started
    if code != 0:
        detail = (err or out).strip().splitlines()
        message = detail[-1] if detail else f"git fetch exited {code}"
        log.info("update check: git fetch failed after %.1fs (%s)", elapsed, message)
        return False, message
    log.info("update check: git fetch in %.1fs", elapsed)
    return True, ""


def _commits(count: int) -> str:
    return f"{count} commit" if count == 1 else f"{count} commits"


def compare_commits(state: GitState) -> tuple[str, str]:
    """(verdict, why) for a `GitState`. Pure, and the whole judgement lives here.

    Case by case, because the cases are where the bugs would be:

    * **No `.git`** -- `unknown` here; the caller falls back to the releases API.
    * **git could not answer** (not installed, corrupt repository, timeout) -- `unknown`.
    * **Detached HEAD** -- `unknown`. There is no tracking branch to be behind, and
      guessing that "origin/main" is what was meant would be inventing an intent.
    * **No upstream** -- `unknown`. A branch nobody has pushed has nothing to compare to.
    * **Behind and ahead** -- `diverged`. `git pull --ff-only` would refuse, so this must
      not read as `available`; it needs a person, not a button.
    * **Behind only** -- `available`, and this is the one verdict that badges the tray.
    * **Ahead only** -- `ahead`. The normal state of a machine the owner works on, and
      the case the whole vocabulary change exists to get right: there is nothing to pull.
    * **Neither** -- `current`.

    `dirty` never changes the verdict -- uncommitted edits say nothing about what is on
    the remote -- but it is named in the reason, because "up to date (with local edits)"
    is a materially different sentence to read, and because on the owner's own machine it
    is the reason `apply()` will refuse.
    """
    if not state.repo:
        return UNKNOWN, "this install is not a git checkout"
    if state.error:
        return UNKNOWN, f"git could not tell: {state.error}"
    if state.detached:
        return UNKNOWN, ("HEAD is detached, so there is no tracking branch to compare "
                         "against")
    if not state.upstream:
        branch = state.branch or "this branch"
        return UNKNOWN, f"{branch} has no upstream branch to compare against"

    edits = " (with local edits)" if state.dirty else ""
    if state.behind and state.ahead:
        return DIVERGED, (f"{state.branch} and {state.upstream} have diverged -- "
                          f"{_commits(state.ahead)} here, {_commits(state.behind)} "
                          f"there; nothing to pull{edits}")
    if state.behind:
        return UPDATE_AVAILABLE, f"{_commits(state.behind)} behind {state.upstream}{edits}"
    if state.ahead:
        return AHEAD, (f"{_commits(state.ahead)} ahead of {state.upstream} -- "
                       f"nothing to pull{edits}")
    return UP_TO_DATE, f"up to date with {state.upstream}{edits}"


# =========================================================== the API fallback (no .git)
# GitHub rejects a request with no User-Agent outright. Deliberately a constant with no
# version in it (see the module docstring), and deliberately the same string
# `llmclean._download` sends, so there is one name to search for if this ever has to be
# identified in a log somewhere.
USER_AGENT = "ptt-whisper"


@dataclass(frozen=True, slots=True)
class Release:
    """The three fields of GitHub's release JSON this program has any use for."""

    tag: str
    url: str = ""
    published: str = ""


def latest_release(repo: str | None = None,
                   timeout: float | None = None) -> Release | None:
    """One GET, or None. Never raises, never blocks longer than `timeout`.

    **Only reached by an install with no `.git`.** A checkout goes through `git fetch`
    instead and never comes here, which is what keeps this program out of the 60/h
    per-IP allowance described in the module docstring.

    None covers every unhappy answer on purpose -- no releases yet (HTTP 404), rate
    limited (403/429), no network, no DNS, a captive portal returning HTML, a proxy
    timing out. The caller cannot do anything different about any of them, and a check
    that could throw would eventually take a thread down with it.
    """
    url = cfg.UPDATE_API.format(repo=repo or cfg.UPDATE_REPO)
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        # Pins the response shape to v3 rather than whatever the default becomes.
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(
            request, timeout=timeout or cfg.UPDATE_CHECK_TIMEOUT_SEC
        ) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        # 404 is the *normal* answer for a repository with no published release (see the
        # module docstring), and 403/429 is the shared-IP rate limit. Both are info, not
        # warnings: nothing is wrong with this machine.
        log.info("update check: HTTP %s from %s", exc.code, url)
        return None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        log.info("update check: %s", exc)
        return None
    except Exception:  # pragma: no cover -- the belt to the braces above
        log.exception("update check failed")
        return None
    if not isinstance(payload, dict):
        log.info("update check: %s did not answer with a JSON object", url)
        return None
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        log.info("update check: %s answered without a tag_name", url)
        return None
    return Release(tag,
                   str(payload.get("html_url") or "").strip(),
                   str(payload.get("published_at") or "").strip())


def releases_page(repo: str | None = None) -> str:
    """Where to send a browser when this install cannot update itself."""
    return cfg.UPDATE_RELEASES_PAGE.format(repo=repo or cfg.UPDATE_REPO)


# --------------------------------------------------------------- comparing versions
# What `git describe --tags --always --dirty` can hand us, which is what `version.py`
# publishes and therefore the only thing there is to compare against a release tag:
#
#   v1.2.3               a tag on the nose
#   v1.2.3-4-gabc1234    four commits past that tag
#   abc1234              no tag reachable at all -- this checkout's state today
#   ...-dirty            any of the above with uncommitted edits
_DESCRIBE_SUFFIX = re.compile(r"-(?P<ahead>\d+)-g[0-9a-fA-F]{4,}$")
_NUMERIC = re.compile(r"\d+(?:\.\d+)*")
_DIRTY = "-dirty"


def parse_version(tag: str) -> tuple[int, ...] | None:
    """`v1.2.3` -> (1, 2, 3). None for anything this must not guess about.

    Tolerant of the leading `v` because that is how this project tags, and of a missing
    component (`v1.2` compares equal to `v1.2.0`, see `_pad`). Intolerant of everything
    else -- `v1.2.3-rc1`, `nightly`, `2026-09-07` -- because a version this cannot order
    must produce "unknown", not a guess in either direction.

    The one non-obvious rule: a bare numeric string with **no dot and no `v`** is
    rejected. A `git describe --always` with no tag reachable returns an abbreviated
    commit hash, and a 7-character hex hash is all digits about **3.7%** of the time
    (0.625**7) -- roughly one commit in 27. Without this rule `1234567` would parse as
    version 1234567, compare greater than every real release, and report "up to date" on
    a checkout that has no idea what it is. `v3` is still accepted: the `v` says it is a
    tag and not a hash.
    """
    text = tag.strip()
    tagged = text[:1] in ("v", "V")
    if tagged:
        text = text[1:]
    if not _NUMERIC.fullmatch(text):
        return None
    if not tagged and "." not in text:
        return None
    return tuple(int(part) for part in text.split("."))


@dataclass(frozen=True, slots=True)
class BuildId:
    """A `git describe` string taken apart: which tag, how far past it, edited or not."""

    version: tuple[int, ...] | None
    ahead: int = 0
    dirty: bool = False


def parse_build(text: str) -> BuildId:
    """Split `version.describe().short()` into its three parts. Never raises.

    `version` is None when no tag was reachable, which is the honest answer for a fresh
    clone or -- today -- for this very checkout, which has no tags at all.
    """
    raw = text.strip()
    dirty = raw.endswith(_DIRTY)
    if dirty:
        raw = raw[: -len(_DIRTY)]
    ahead = 0
    match = _DESCRIBE_SUFFIX.search(raw)
    if match:
        ahead = int(match.group("ahead"))
        raw = raw[: match.start()]
    return BuildId(parse_version(raw), ahead, dirty)


def _pad(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """So `v1.2` and `v1.2.0` compare equal instead of by length."""
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)), b + (0,) * (width - len(b))


def compare(build: str, tag: str | None) -> tuple[str, str]:
    """(verdict, why) for this build against the latest release tag. Pure.

    The API fallback's half of the judgement -- `compare_commits` is the git path's. Only
    three of the five verdicts can come out of here: without a commit graph there is no
    way to tell "ahead" from "diverged", and `git describe`'s nearest-reachable-tag rule
    is what stands in for both.

    The whole judgement, case by case, because the cases are where the bugs are:

    * **No tag on the release side** (none published, or the fetch failed) -- `unknown`.
      There is nothing to be newer than.
    * **A release tag this cannot order** (`nightly`, `v2.0-rc1`) -- `unknown`. Not
      "available": guessing upward would badge the tray icon on the strength of a
      string nobody parsed.
    * **No tag reachable from this build** (`abc1234`, i.e. a checkout with no tags, which
      is what this repository is today) -- `unknown`. A short commit hash carries no order
      relative to `v1.2.3`; claiming either answer would be invention.
    * **The release is numerically newer** -- `available`. Including the case where this
      build sits some commits past an *older* tag: `git describe` picks the nearest
      *reachable* tag, so a build reading `v1.2.3-4-gabc` provably does not contain
      `v1.2.4` -- if it did, describe would have said `v1.2.4-N-g...`.
    * **The release is numerically older** -- `current`. A tag pushed here that has no
      release yet, or a release deleted upstream. Being ahead is not being behind.
    * **Equal, with commits past it** (`v1.2.3-4-gabc` against `v1.2.3`) -- `current`.
      This is the case the owner is in most of the time and the one that must never nag:
      a working copy several commits past the latest release is ahead of it, not behind.
    * **Equal, on the nose** -- `current`.

    `-dirty` never changes the verdict -- uncommitted edits say nothing about which
    release is newer -- but it is mentioned in the reason, because "up to date (with
    local edits)" is a materially different sentence to read.
    """
    mine = parse_build(build)
    edits = " (with local edits)" if mine.dirty else ""

    if not tag:
        return UNKNOWN, "no published release to compare against"
    released = parse_version(tag)
    if released is None:
        return UNKNOWN, f"the latest release is tagged {tag!r}, which is not a version " \
                        "this knows how to order"
    if mine.version is None:
        return UNKNOWN, (f"this build ({build}) has no tag reachable, so there is nothing "
                         f"to compare {tag} against")

    ours, theirs = _pad(mine.version, released)
    if theirs > ours:
        return UPDATE_AVAILABLE, f"{tag} is newer than {build}"
    if theirs < ours:
        return UP_TO_DATE, f"{build} is ahead of the latest release {tag}{edits}"
    if mine.ahead:
        commits = "commit" if mine.ahead == 1 else "commits"
        return UP_TO_DATE, f"{build} is {mine.ahead} {commits} past {tag}{edits}"
    return UP_TO_DATE, f"{build} is the latest release{edits}"


# =========================================================== one answer, either way
@dataclass(frozen=True, slots=True)
class Status:
    """One answer, from either path, whether just fetched or read back locally.

    Immutable, and published to other threads by a single attribute assignment (see
    `app._UpdateWatcher`) -- there is nothing here a reader can catch half-written.

    `source` says which half of the vocabulary is meaningful: `behind`/`ahead`/`branch`/
    `upstream` on `git`, `tag`/`url`/`published` on `release`.
    """

    verdict: str
    build: str
    detail: str = ""
    source: str = FROM_GIT
    behind: int = 0
    ahead: int = 0
    branch: str = ""
    upstream: str = ""
    upstream_oid: str = ""
    dirty: bool = False
    tag: str = ""
    url: str = ""
    published: str = ""
    checked_at: float = 0.0

    @property
    def available(self) -> bool:
        """Whether there is something this program could pull or install.

        Precisely one verdict, which is what keeps the tray badge and the clickable menu
        line honest: `ahead` and `diverged` are differences from the remote but there is
        nothing to fetch forward, and `unknown` is not an invitation to act.
        """
        return self.verdict == UPDATE_AVAILABLE

    def news(self) -> str:
        """The short form a tray tooltip appends -- "" when there is nothing to say.

        Deliberately empty rather than "up to date" for every non-news verdict: the
        tooltip's job is the app's own state, and a permanent "no update" clause would
        take up half of the 127 characters Windows gives it to say nothing.
        """
        if not self.available:
            return ""
        if self.source == FROM_GIT:
            return f"{_commits(self.behind)} behind {self.upstream}"
        return f"update {self.tag} available"

    def line(self) -> str:
        """One line for `ptt update` and the log."""
        where = f" -- {self.url}" if self.available and self.url else ""
        return f"{self.verdict}: {self.detail}{where}"

    def announce_key(self) -> str:
        """What "already announced" is remembered as.

        The upstream commit on the git path, so three new commits announce once and five
        newer ones announce again -- and a pull, which takes `behind` to zero, ends the
        question rather than resetting it. The tag on the release path. Empty when there
        is nothing to announce, which `pending_announcement` reads as "nothing owed".
        """
        if not self.available:
            return ""
        if self.source == FROM_GIT:
            return self.upstream_oid or f"{self.upstream}~{self.behind}"
        return self.tag


# --------------------------------------------------------------- the state file
# Beside the log, not in settings.json, and the split is deliberate. settings.json holds
# *preferences* -- things a person chose, which CLAUDE.md is explicit about being the one
# file outside config.py the app writes settings to. "when did I last fetch" and "which
# commit have I already put a banner up for" are neither chosen nor meaningful to edit:
# they are bookkeeping this feature keeps about itself, and mixing them in would mean
# every four hours rewriting the file that holds the microphone. logs/ is where the other
# thing this program writes about itself already lives, and deleting the file costs
# exactly one extra fetch.
@dataclass(frozen=True, slots=True)
class State:
    """What survives a restart: when we last fetched, and what we already said.

    `checked_at` is wall clock (`time.time()`), not monotonic -- it has to mean something
    across process lifetimes, which is the entire reason the file exists. `announced` is
    the `Status.announce_key()` a banner has already been shown for, so a new version is
    announced once rather than every four hours forever.

    `tag`/`url`/`published` are the API fallback's memory of what GitHub said, and are
    left empty on a git checkout -- there, the counts are re-read from the local
    repository instead of cached, because they are local and cannot go stale.
    """

    checked_at: float = 0.0
    tag: str = ""
    url: str = ""
    published: str = ""
    announced: str = ""


def state_path(override: str | Path | None = None) -> Path:
    return Path(override) if override is not None else Path(cfg.UPDATE_STATE_FILE)


def read_state(override: str | Path | None = None) -> State:
    """The file, or an empty `State`. Never raises, never warns loudly.

    Missing, empty, truncated by a power cut, hand-mangled, or holding a JSON array
    instead of an object all mean the same thing: nothing known yet, ask again. Same
    house rule `settings.load()` and `archive.read_meta()` follow, for the same reason --
    a file that only ever held bookkeeping must not be able to break anything.
    """
    file = state_path(override)
    try:
        raw = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return State()
    except OSError as exc:
        log.info("could not read %s (%s); treating it as nothing known yet", file, exc)
        return State()
    try:
        values = json.loads(raw)
    except ValueError:
        log.info("%s is not valid JSON; treating it as nothing known yet", file)
        return State()
    if not isinstance(values, dict):
        return State()

    checked_at = values.get("checked_at")
    if isinstance(checked_at, bool) or not isinstance(checked_at, (int, float)):
        checked_at = 0.0

    def _text(key: str) -> str:
        value = values.get(key)
        return value.strip() if isinstance(value, str) else ""

    return State(float(checked_at), _text("tag"), _text("url"),
                 _text("published"), _text("announced"))


def write_state(state: State, override: str | Path | None = None) -> bool:
    """Temp file plus `os.replace`, so a crash mid-write leaves the previous answer
    rather than a truncated one. False on failure; never raises.

    No `fsync`, unlike `settings.save()` and `archive.append_decode()`: the worst a lost
    write can cost is one extra `git fetch` four hours from now, which is not worth a
    disk flush every time.
    """
    file = state_path(override)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=str(file.parent), prefix=".update-",
                                             suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump({
                    "checked_at": state.checked_at,
                    "tag": state.tag,
                    "url": state.url,
                    "published": state.published,
                    "announced": state.announced,
                }, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            os.replace(temp_name, file)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
    except OSError as exc:
        log.info("could not write %s (%s)", file, exc)
        return False
    return True


def is_due(state: State, hours: float, now: float | None = None) -> bool:
    """Has `hours` passed since the last fetch?

    Two answers that are "yes" for a reason worth naming. **Never checked** (`checked_at`
    of 0, i.e. a fresh machine or a deleted state file) is due immediately -- that is what
    makes "check at startup" true the first time. And a `checked_at` **in the future** is
    due immediately too: the clock moved, or the file was copied from another machine, and
    the alternative is a check that never happens again until the calendar catches up.
    """
    if state.checked_at <= 0:
        return True
    elapsed = (time.time() if now is None else now) - state.checked_at
    if elapsed < 0:
        return True
    return elapsed >= hours * 3600


# --------------------------------------------------------------- the whole check
def _git_status(state: GitState, build: str, checked_at: float) -> Status:
    verdict, detail = compare_commits(state)
    return Status(verdict, build, detail, FROM_GIT,
                  behind=state.behind, ahead=state.ahead, branch=state.branch,
                  upstream=state.upstream, upstream_oid=state.upstream_oid,
                  dirty=state.dirty, checked_at=checked_at)


def cached_status(override: str | Path | None = None,
                  root: str | Path | None = None,
                  state_fn: Callable[[], GitState] | None = None) -> Status:
    """The answer with **no network at all**, which on a checkout is the full answer.

    This is the asymmetry the vocabulary change bought. On the API fallback there is
    nothing to do but re-read what GitHub last said, and re-judge it against *this* build
    -- re-judged rather than stored as a verdict, because what a remembered tag means
    changes the moment this checkout moves past it. On a **git checkout** the counts are
    not remembered at all: `git status` reads them out of `.git` in 42 ms, so a restart,
    a tray click or a menu opening gets the current truth for free and only the *fetch*
    is on a four-hour clock.
    """
    build = describe().short()
    saved = read_state(override)
    if is_git_checkout(root):
        state = state_fn() if state_fn is not None else git_state(root)
        return _git_status(state, build, saved.checked_at)
    verdict, detail = compare(build, saved.tag or None)
    return Status(verdict, build, detail, FROM_RELEASE, tag=saved.tag, url=saved.url,
                  published=saved.published, checked_at=saved.checked_at)


def check_git(*, root: str | Path | None = None,
              override: str | Path | None = None,
              fetch_fn: Callable[[], tuple[bool, str]] | None = None,
              state_fn: Callable[[], GitState] | None = None,
              now: float | None = None) -> Status:
    """Fetch, then count. Never raises.

    A failed fetch is not an error state and does not erase anything: the counts are
    still read afterwards, from whatever the last successful fetch left in
    `refs/remotes/`, so an offline machine keeps reporting the three commits it already
    knew about. Only `checked_at` moves, which means the next attempt is four hours away
    -- the same trade the API path made, and the same reasoning: a machine that goes
    offline for a week must not forget it has an update waiting.

    `fetch_fn`/`state_fn` are injectable so that no test in this suite runs git.
    """
    moment = time.time() if now is None else now
    ok, why = (fetch_fn or (lambda: fetch(root)))()
    if not ok:
        log.info("update check: could not fetch (%s); reporting from what is on disk", why)
    state = state_fn() if state_fn is not None else git_state(root)
    previous = read_state(override)
    write_state(replace(previous, checked_at=moment), override)
    status = _git_status(state, describe().short(), moment)
    log.info("update check: %s", status.detail)
    return status


def check_release(*, repo: str | None = None, timeout: float | None = None,
                  override: str | Path | None = None,
                  fetch: Callable[..., Release | None] | None = None,
                  now: float | None = None) -> Status:
    """Ask GitHub once, record the answer, and say what it means. Never raises.

    The path an install with **no `.git`** takes. `fetch` is injectable so that no test
    in this suite opens a socket.

    A failed fetch does **not** erase what was last learnt: only `checked_at` moves, the
    previous tag stands, and the badge an offline machine is already showing stays where
    it is. The cost of that is one case this cannot distinguish -- a release *deleted*
    upstream reads the same as an unreachable network, so the news would persist. Against
    a machine that goes offline for a week and forgets it has an update waiting, that is
    the better failure.
    """
    fetch = fetch or latest_release
    moment = time.time() if now is None else now
    build = describe().short()
    try:
        release = fetch(repo, timeout)
    except Exception:  # pragma: no cover -- latest_release already swallows everything
        log.exception("update check failed")
        release = None

    previous = read_state(override)
    tag = release.tag if release is not None else previous.tag
    url = release.url if release is not None else previous.url
    published = release.published if release is not None else previous.published
    write_state(State(moment, tag, url, published, previous.announced), override)

    verdict, detail = compare(build, tag or None)
    log.info("update check: %s", detail)
    return Status(verdict, build, detail, FROM_RELEASE, tag=tag, url=url,
                  published=published, checked_at=moment)


def check(*, root: str | Path | None = None, override: str | Path | None = None,
          now: float | None = None) -> Status:
    """The production entry point: whichever of the two paths this install is on.

    Dispatching on `is_git_checkout` rather than on a setting, because it is not a
    preference -- an install either has the machinery to pull itself forward or it does
    not. Tests reach `check_git`/`check_release` directly, where the injection points
    are.
    """
    if is_git_checkout(root):
        return check_git(root=root, override=override, now=now)
    return check_release(override=override, now=now)


def pending_announcement(status: Status, override: str | Path | None = None) -> str:
    """The announce key that still owes the user one banner, or "".

    "Once per newly-discovered version" lives here rather than in a flag on the app
    object, so that it survives a restart: the same version must not announce itself
    again every time the app starts.
    """
    key = status.announce_key()
    if not key:
        return ""
    return key if read_state(override).announced != key else ""


def mark_announced(key: str, override: str | Path | None = None) -> bool:
    """Remember that `key` has had its banner. False if the file could not be written --
    in which case the banner shows once more next time, which is the harmless direction.
    """
    return write_state(replace(read_state(override), announced=key), override)


# =========================================================== applying it
# `git pull --ff-only` + `uv sync` + restart, the owner's own prescription. Everything
# below is the *opposite* contract to the checking half above: an update is rare,
# explicit and user-initiated, so it reports every reason it will not proceed instead of
# degrading quietly, and it exits non-zero when it refuses.
UV_MISSING = ("uv is not on PATH, so the dependencies could not be synced after a pull "
              "-- see deploy/DEPLOY.md")


def blockers(state: GitState,
             which: Callable[[str], str | None] | None = None) -> list[str]:
    """Everything standing in the way of an update, in plain words. Pure given `which`.

    **All** of them, not the first: a tree that is both dirty and diverged has two
    problems and the person is going to meet the second one the moment they fix the
    first. Order runs from the most fundamental outwards.

    `dirty` is here and `untracked` is not -- see `GitState`'s own docstring for why the
    line is drawn between tracked and untracked, and note that this is the refusal the
    owner's own machine will hit most of the time, which is exactly why it has to be a
    sentence and not a failed merge.

    The `uv` check lives here rather than inside `apply()` for a reason worth stating:
    `apply()` **stops the running instance** before it pulls, and a missing `uv`
    discovered after that point would leave the machine with a half-updated checkout and
    no dictation. Everything that can be known in advance is asked in advance.
    """
    reasons: list[str] = []
    if not state.repo:
        reasons.append("this install has no .git directory, so there is nothing to pull "
                       "-- download a new copy instead")
        return reasons
    if state.error:
        reasons.append(f"git could not read this checkout: {state.error}")
        return reasons
    if state.detached:
        # Seven characters, not the forty porcelain hands over: this is a sentence in a
        # tooltip-sized OSD line, and the abbreviation is the form the rest of this
        # project already speaks (see version.py's `git describe --always`).
        where = state.oid[:7] if state.oid else "an unnamed commit"
        reasons.append(f"HEAD is detached at {where} -- check out a branch first")
    elif not state.upstream:
        reasons.append(f"{state.branch or 'this branch'} has no upstream branch -- "
                       "nothing to pull from")
    if state.behind and state.ahead:
        reasons.append(f"{state.branch} and {state.upstream} have diverged "
                       f"({state.ahead} local, {state.behind} remote) -- "
                       "a fast-forward is impossible, sort it out by hand")
    if state.dirty:
        reasons.append("the working tree has uncommitted changes -- commit or stash them "
                       "first")
    if (which or shutil.which)("uv") is None:
        reasons.append(UV_MISSING)
    return reasons


@dataclass(frozen=True, slots=True)
class Outcome:
    """What `apply()` did, in enough detail for a caller to say something true.

    `stopped` is the field with a test on it by name: a refusal must leave the running
    instance alone, and "we printed a refusal" and "we printed a refusal after killing
    dictation" are not the same outcome.
    """

    ok: bool
    message: str
    reasons: tuple[str, ...] = ()
    stopped: bool = False
    pulled: bool = False
    synced: bool = False
    restarted: bool = False
    lines: tuple[str, ...] = ()


def _stream(argv: Sequence[str], cwd: str | Path,
            report: Callable[[str], None]) -> int:
    """Run a command, passing every line it prints to `report` as it arrives.

    Streaming rather than `capture_output`, because the two commands here are `git pull`
    and `uv sync`, the second of which can spend minutes fetching wheels -- a console
    that shows nothing for two minutes and then everything at once is the console this
    feature exists to avoid.

    `stderr` is folded into `stdout` so the order on screen is the order things happened;
    these are third-party tools whose progress goes to stderr and whose results go to
    stdout, and interleaving them correctly matters more here than telling them apart.
    `stdin=DEVNULL` pairs with `GIT_TERMINAL_PROMPT=0`: nothing may block on a prompt.

    **No timeout.** Deliberate, and the argument is not laziness: `uv sync` on a cold
    cache pulls ~2 GB of CUDA wheels, so any wall-clock ceiling would be a guess that
    breaks a legitimately slow install -- and unlike the background fetch, this runs in a
    console somebody is watching, where a hang is visible and closing the window is the
    escape.
    """
    report(f"$ {' '.join(str(part) for part in argv)}")
    try:
        proc = subprocess.Popen(
            [str(part) for part in argv], cwd=str(cwd),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            bufsize=1, env=_git_env(),
        )
    except OSError as exc:
        report(f"could not run {argv[0]}: {exc}")
        return -1
    if proc.stdout is not None:
        for raw in proc.stdout:
            report(raw.rstrip())
    return proc.wait()


class Service(Protocol):
    """The three things `apply()` needs from `service.py`, named as a type.

    `service` itself satisfies it exactly, which is the point: the default *is* the real
    module, so nothing about starting, stopping or finding the instance is restated here
    -- `service.py` already owns that, including both autostarts. A test passes an object
    with the same three methods.

    `is_running` and `stop` run before the pull, so this module's own copy of them is the
    right one by definition. `start` runs *after* it, and is therefore only the fallback
    for a fresh process that could not be launched at all -- see `_restart`.
    """

    def is_running(self) -> bool: ...          # pragma: no cover
    def stop(self) -> tuple[bool, str]: ...    # pragma: no cover
    def start(self) -> tuple[bool, str]: ...   # pragma: no cover


def apply(*, root: str | Path | None = None,
          report: Callable[[str], None] | None = None,
          state_fn: Callable[[], GitState] | None = None,
          runner: Callable[[Sequence[str], str | Path, Callable[[str], None]], int]
          | None = None,
          control: Service | None = None,
          which: Callable[[str], str | None] | None = None) -> Outcome:
    """Stop the app, `git pull --ff-only`, `uv sync`, start it again.

    **This must run in a process that is not the app being replaced.** The running
    instance holds its own venv open -- every CUDA DLL, the interpreter itself -- so it
    cannot sync over its own files, which is why the tray action spawns a separate
    process and returns immediately (see `App._show_update` and `service.base_python`).

    Order, and why it is this order:

    1. **Read the state and refuse if anything is in the way** -- before touching
       anything at all. `blockers()` is asked first precisely so that the common case on
       the owner's own machine (a dirty tree) costs a message and nothing else. Nothing
       is stopped, nothing is pulled.
    2. **Nothing to pull is not a failure.** Up to date, or ahead of the remote: say so
       and return `ok=True`. `git pull` would print "Already up to date" and a restart
       for nothing is worse than no restart.
    3. **Stop the instance if one is running**, and remember that it was -- a machine
       where the app was not running must not have it started by an update. A stop that
       fails aborts the whole thing rather than pulling underneath a live process.
    4. **`git pull --ff-only`.** `--ff-only`, never a merge: a divergence has already
       been refused in step 1, and if the remote has been rewritten in between, failing
       is the only acceptable outcome for a command with no person watching the merge.
    5. **`uv sync`.** After the pull, because that is what the new lockfile came from.
    6. **Start it again if it was running**, and do so even when a step above failed --
       leaving the owner with no dictation is a worse outcome than leaving them on a
       half-updated checkout that at least runs, and the failure is on screen and in
       `logs/update.log` either way. This one step runs in a **new process**, because it
       is the only step whose behaviour must come from the code that was just pulled
       rather than from the copy this process imported before the pull -- see `_restart`.
    """
    root = Path(root or PROJECT_ROOT)
    lines: list[str] = []

    def say(line: str) -> None:
        lines.append(line)
        if report is not None:
            report(line)

    state = state_fn() if state_fn is not None else git_state(root)
    reasons = blockers(state, which)
    if reasons:
        for reason in reasons:
            say(f"cannot update: {reason}")
        return Outcome(False, "; ".join(reasons), tuple(reasons), lines=tuple(lines))

    _verdict, detail = compare_commits(state)
    if not state.behind:
        say(detail)
        return Outcome(True, detail, lines=tuple(lines))
    say(f"{detail} -- pulling {state.upstream} into {state.branch}")

    if control is None:
        # Lazily, so this module stays importable with nothing but the standard library
        # -- which is what lets the update run under the *base* interpreter, outside the
        # venv it is about to `uv sync`. See `service.base_python`.
        from . import service

        control = service

    stopped = False
    if control.is_running():
        ok, message = control.stop()
        say(f"stopping the running instance: {message}")
        if not ok:
            return Outcome(False, f"could not stop the running instance: {message}",
                           lines=tuple(lines))
        stopped = True
    else:
        say("nothing running to stop")

    step = runner or _stream
    code = step(["git", "-C", str(root), "pull", "--ff-only"], root, say)
    if code != 0:
        message = f"git pull --ff-only failed (exit {code})"
        say(message)
        restarted = _restart(control, stopped, say, step=step, root=root)
        return Outcome(False, message, stopped=stopped, restarted=restarted,
                       lines=tuple(lines))

    code = step(["uv", "sync"], root, say)
    if code != 0:
        message = (f"uv sync failed (exit {code}) -- the checkout was pulled, so the "
                   f"code is new and the dependencies may not be")
        say(message)
        restarted = _restart(control, stopped, say, step=step, root=root)
        return Outcome(False, message, stopped=stopped, pulled=True,
                       restarted=restarted, lines=tuple(lines))

    restarted = _restart(control, stopped, say, step=step, root=root)
    message = "updated" + (" and restarted" if restarted else
                           " -- start it with `ptt start`")
    say(message)
    return Outcome(True, message, stopped=stopped, pulled=True, synced=True,
                   restarted=restarted, lines=tuple(lines))


def restart_argv() -> list[str]:
    """The command that starts the instance again, as its own process.

    `sys.executable` rather than the venv's python: this process is running it, so it is
    guaranteed to exist -- including after a `uv sync` that failed and left `.venv` in
    whatever state it left it in -- and `python -m pushtotalk start` needs no third-party
    package to reach `service.start()`, exactly as `service.base_python` documents for
    the update itself. Which interpreter *runs* the restart does not decide which
    interpreter the app is *started with*: `service.pythonw()` resolves that from
    `VENV_DIR`, and resolving it from the new code is the entire point of the spawn.
    """
    return [sys.executable, "-m", "pushtotalk", "start"]


def _restart(control: Service, was_running: bool, say: Callable[[str], None], *,
             step: Callable[[Sequence[str], str | Path, Callable[[str], None]], int],
             root: str | Path) -> bool:
    """Start the instance again, if there was one -- in a **fresh process**.

    **This is the one step of `apply()` that must not run in this process, and the reason
    is mechanical rather than tidy.** Everything in `pushtotalk.*` was imported when the
    update process started, which is *before* `git pull`. So a fix to `service.pythonw`,
    `service.start` or this function itself cannot take effect for the update that
    delivers it -- it is the second-to-last thing the old code does. That is not a
    hypothesis: it is what happened on 2026-09-09, where the commit fixing the restart's
    choice of interpreter was pulled and then the *old* chooser was used to launch the
    app, out of the venv, and it died on `ModuleNotFoundError: No module named 'av'`.
    `python -m pushtotalk start` in a new process reads the code that was just installed,
    so a restart-path fix now lands on the update that ships it.

    It goes through the same `step` runner as the pull and the sync, so the child's own
    "started (pid ...)" reaches the console and `logs/update.log` line by line, the way
    every other command here does.

    **Falls back to this process's `control.start()` only when the command could not be
    launched at all** (`_stream`'s -1) -- an update must never end having made no attempt.
    A start that ran and *failed* (any other non-zero) is not retried: the fallback would
    be the older code, which is what the spawn exists to get away from.

    Never raises: by the time this runs the working tree has already been changed, and an
    exception here would replace a real report with a traceback.
    """
    if not was_running:
        return False
    say("starting PushToTalk again, with the code that was just pulled")
    code = step(restart_argv(), root, say)
    if code == 0:
        return True
    if code == -1:
        return _restart_in_process(control, say)
    say(f"could not start PushToTalk again (exit {code}) -- start it with `ptt start`")
    return False


def _restart_in_process(control: Service, say: Callable[[str], None]) -> bool:
    """The fallback for a fresh process that would not launch: start it from here, with
    this process's own (pre-pull) code. Worse than the spawn for the reason `_restart`
    gives, and better than leaving the owner with no dictation at all."""
    try:
        ok, message = control.start()
    except Exception as exc:  # pragma: no cover -- service.start is not expected to throw
        say(f"could not start PushToTalk again: {exc}")
        return False
    say(f"starting PushToTalk again, from the update process: {message}")
    return ok


def spawn_apply(*, root: str | Path | None = None,
                spawn: Callable[..., object] | None = None) -> tuple[bool, str]:
    """Launch `ptt update --apply --pause` as a separate process, and return at once.

    **It has to be a separate process.** The running instance cannot update itself: its
    own venv and its own files are in use, `service.stop()` is about to end it, and
    something has to outlive that to run `uv sync` and start it again. `App`'s tray
    action therefore spawns this and returns to its action loop -- which also means the
    app's shutdown, when it comes, does not take the updater with it (a Windows child
    outlives its parent; nothing here is in a job object).

    **`CREATE_NEW_CONSOLE`, and that is the documented exception, not a regression.**
    Everything else in this project goes to great lengths to avoid a console window (see
    `service`'s flag note and CLAUDE.md's stray-console decision). This one wants it:
    the operation is rare, user-initiated and multi-minute, and its output is git's and
    uv's, not ours -- there is no OSD line that can carry `uv sync` resolving 200
    packages, and the app that would have shown one is about to be stopped. The console
    is where progress and failure are visible. `--pause` keeps it up afterwards (see
    `cli._update`), and every line also goes to `logs/update.log` for the case where the
    window was closed or nobody was watching.

    **The base interpreter, not the venv's** -- `service.base_python()`, see its
    docstring: a process running out of `.venv` would be holding open the files `uv sync`
    has to replace.
    """
    from . import service

    root = Path(root or PROJECT_ROOT)
    argv = [str(service.base_python()), "-m", "pushtotalk", "update", "--apply",
            "--pause"]
    launch = spawn or subprocess.Popen
    try:
        launch(argv, cwd=str(root), creationflags=service.CREATE_NEW_CONSOLE,
               close_fds=True)
    except OSError as exc:
        log.exception("could not start the updater")
        return False, f"could not start the updater: {exc}"
    log.info("update: spawned %s", " ".join(argv))
    return True, "updating in a new window -- PushToTalk will restart itself"


def append_log(line: str, path: str | Path | None = None) -> bool:
    """Append one line of an update's transcript to `logs/update.log`. Never raises.

    A file of its own rather than `pushtotalk.log`, and the reason is mechanical rather
    than tidiness: the update runs in a *second* process while the instance that owns
    `pushtotalk.log`'s `RotatingFileHandler` is still alive, and two processes on one
    rotating file means a rename that fails when the other holds the handle -- and the
    moment they overlap is exactly the beginning of an update. It is also the single file
    worth handing over whole when an update goes wrong. Plain append, no rotation: a few
    KB per update, a few updates a month.

    Opened and closed per line on purpose. An update is a multi-minute operation and the
    transcript is worth having even if the process dies in the middle of `uv sync`, which
    a buffer flushed at the end would not give.
    """
    file = Path(path or cfg.UPDATE_LOG_FILE)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as stream:
            stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except OSError as exc:
        log.info("could not write %s (%s)", file, exc)
        return False
    return True
