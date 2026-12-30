"""What `run` did and when, for finding out what went wrong. Made to be shown to others.

So it never holds what you typed, what a form asked, a company, a file name or the text of an error, which can quote
all of these. An error is written down as its kind and the places in the code it passed through."""
from __future__ import annotations

import logging
import os
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

NAME, SIZE, OLDER = "applybot.log", 1_000_000, 2  # the file, and how many older ones are kept next to it
_log = logging.getLogger("applybot log")  # not "applybot": Flask writes whole error texts to names below that
_log.setLevel(logging.INFO)
_log.propagate = False
_log.addHandler(logging.NullHandler())  # nothing is written until start()


class File(RotatingFileHandler):
    def _open(self):
        return open(self.baseFilename, self.mode, encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600))

    def handleError(self, record):
        pass  # a full disk is reported where it matters


def start(home: Path) -> None:
    file = File(home / NAME, maxBytes=SIZE, backupCount=OLDER)
    file.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    _log.addHandler(file)


def stop() -> None:
    for file in [h for h in _log.handlers if isinstance(h, File)]:
        _log.removeHandler(file)
        file.close()


def say(text: str) -> None:
    """Only ever numbers and words from our own code."""
    _log.info("%s", text)


def trouble(where: str, err: BaseException | None) -> None:
    say(f"{where}: {_shape(err)}")


def _shape(err: BaseException | None) -> str:
    said = []
    while err and len(said) < 4:
        codes = [getattr(err, name, None) for name in ("sqlite_errorname", "code", "errno")]
        code = next((c for c in codes if isinstance(c, int) or str(c).startswith("SQLITE_")), "")
        steps = [f"{Path(f.f_code.co_filename).name}:{line} {f.f_code.co_name}" for f, line in traceback.walk_tb(err.__traceback__)]
        said.append(f"{type(err).__name__} {code}".strip() + f" ({' > '.join(steps[-15:])})")
        err = err.__cause__ or err.__context__
    return ", after ".join(said) or "a message, no error"
