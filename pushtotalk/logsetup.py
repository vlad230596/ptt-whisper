"""Where `pushtotalk.log` is opened -- and nothing else, on purpose.

**This module exists so that logging can be configured before the application is
imported (2026-09-07).** It used to live in `app.py`, which meant `setup_logging()` was
the first statement of `app.main()` -- and therefore ran *after* every module-level
import in `app.py` had already succeeded. Anything that failed in one of those imports
left no trace at all: no line in `pushtotalk.log`, and, since a `ModuleNotFoundError` is
an ordinary non-zero exit rather than an access violation, no Event Log entry either.
That is how the wrong-interpreter bug in `service.pythonw()` came to be reported as
"the update did not go through" with nothing anywhere to say why.

So it is deliberately stdlib-plus-`config` only, and must stay that way: an import here
that could fail is an import ahead of the log file it exists to open. `cli._run` calls it
first, then imports the app inside a `try` (see `cli._run`), which turns exactly that
class of failure into a logged traceback.
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from . import config as cfg

_configured = False


def setup_logging() -> None:
    """Open `logs/pushtotalk.log` and, if there is a console, mirror to it.

    Idempotent, which it has to be now that there are two callers: `cli._run` calls it
    before importing the app, and `app.main()` still calls it for the sake of every other
    way `main()` is reached (tests, and an embedder). A second call adding a second
    `RotatingFileHandler` would double every line and give two handlers the same file to
    rotate.
    """
    global _configured
    if _configured:
        return
    log_dir = Path(cfg.LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(
        log_dir / "pushtotalk.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    # Only when there is a console to write to -- under pythonw.exe there is not.
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))
        root.addHandler(console)
    _configured = True
