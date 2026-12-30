"""Find internships, fill the application, and submit only what you approve."""
from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import platform
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import webbrowser
from importlib import metadata
from pathlib import Path

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from . import config, finder, links, log
from .answers import files_to_add, missing
from .net import BadReply
from .store import BY_HAND, NewerFile, Store, one_line

LEAVE = 10  # seconds that closing the browser may take when you stop
# Everything that a bad connection or a surprising reply can raise.
BAD_REPLY = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError)


class Stop(Exception):
    """Something the person can fix. Shown as is, without a traceback."""


def network(err: Exception, what: str) -> str:
    if isinstance(err, urllib.error.HTTPError):
        return f"{what} answered with error {err.code}" + (" (is the name right?)" if err.code == 404 else "")
    if "CERTIFICATE_VERIFY_FAILED" in str(err):
        return (f"could not make a secure connection to {what}. On a Mac with Python from python.org, run "
                "`Install Certificates.command` in the Python folder under Applications.")
    if isinstance(err, http.client.HTTPException):
        return f"the connection to {what} stopped halfway. Try again in a moment."
    if isinstance(err, BadReply):
        return f"{what} sent something I can't read"
    if isinstance(err, OSError):  # includes URLError and timeouts
        return f"could not reach {what}. Are you online?"
    return f"{what} sent something I can't read"


def versions() -> str:
    code = Path(__file__).parents[1]
    commit = ""
    if (code / ".git").exists():
        try:
            commit = subprocess.run(["git", "-C", str(code), "describe", "--always", "--dirty", "--exclude=*"], text=True,
                                    capture_output=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return (f"applybot {metadata.version('applybot')}" + (f" ({commit})" if commit else "")
            + f", Python {platform.python_version()}, Playwright {metadata.version('playwright')}, {platform.platform()}")


class Versions(argparse.Action):
    def __call__(self, parser, *_):
        print(versions())
        parser.exit()


def browser_version(settings: dict) -> str:
    """Open and close a hidden browser, so a missing one is reported before any job is touched."""
    path, channel = settings["browser_path"], settings["browser_channel"]
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**config.browser_options(settings))
            browser.close()
            return f"{'browser_path' if path else channel or 'chromium'} {browser.version}"
    except BrowserError as err:
        raise Stop(_browser_trouble(str(err), path, channel)) from err


def _browser_trouble(text: str, path: str, channel: str) -> str:
    own = config.COMMAND.replace("applybot", "playwright install chromium")
    if "missing dependencies" in text:
        return f"the browser needs system files that are missing. Run: {own} --with-deps"
    if "sandboxing failed" in text or "without --no-sandbox" in text:
        return (f"{channel} could not start its sandbox, which keeps the pages it opens away from your files. Run applybot "
                f"from your own account, not as root. If you already do, run `{own}` and set browser_channel: \"\" in "
                "settings.yaml. That browser works without a sandbox.")
    if channel and not path and "Unsupported chromium channel" in text:
        return (f"browser_channel in settings.yaml is {channel!r}, which is not a browser I know. Use chrome or msedge, "
                f'or run `{own}` and set it to "".')
    if channel and not path and re.search("is not (found|supported)", text):
        return (f"the browser {channel!r} is not installed. Install Google Chrome, or run `{own}` and set "
                'browser_channel: "" in settings.yaml.')
    if "Executable doesn't exist" in text and not path:
        return f"the browser is not installed. Run: {own}"
    return f"the browser did not start: {text.splitlines()[0]}"


def no_screen() -> bool:
    return sys.platform.startswith("linux") and not config.wants_headless() \
        and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def taken(port: int) -> bool:
    # Asking works everywhere. Windows lets two programs listen on one port without an error.
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def only_copy(cfg):
    """Hold this for as long as we run. The system lets go of it even when we are killed or the battery dies."""
    held = open(cfg.home / "running", "a+", encoding="utf-8")
    try:
        held.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise Stop(f"Applybot is already running on {cfg.home}. Use that one, or stop it first.") from None
    return held


def search_trouble(text: str) -> None:
    """The finder names companies and jobs in what it says, so the log only gets the site and the kind of error."""
    print(text)
    site = re.match(r"(feed|greenhouse|ashby|lever)[:/]", text)
    log.trouble(f"search {site[1]}" if site else "search", sys.exc_info()[1])


def look_once(store, settings: dict) -> None:
    try:
        if added := finder.sweep(store, settings, log=search_trouble):
            print(f"{added} new job{'s' if added > 1 else ''}")
            log.say(f"search: {added} new")
    except Exception as err:  # one bad round must not end the search
        print(f"Looking for jobs failed, will try again: {err}", file=sys.stderr)
        log.trouble("search", err)


def copy_daily(store) -> None:
    """Not only at the start, because `run` goes on for months."""
    try:
        store.back_up_daily()
    except Exception as err:
        print(f"Could not make today's copy of your job list, will try again: {err}", file=sys.stderr)
        log.trouble("daily copy", err)


def keep_working(worker) -> None:
    """One step after another, for months. Trouble that lasts, like a full disk, only makes it wait longer in between."""
    from .worker import why
    wait = 30
    while True:
        try:
            result = worker.step()
            worker.trouble, wait = None, 30
            if result is None:
                time.sleep(2)
            continue
        except Exception as err:  # for example, Chrome was updating. A pressed Submit is never retried.
            said = why(err).splitlines()[0]
            worker.trouble = (worker.trouble[0] if worker.trouble else time.time()), said
            print(f"{time.strftime('%H:%M')} Something went wrong, will try again: {said}", file=sys.stderr)
            log.trouble("step", err)
        try:
            worker.recover()
        except Exception as err:
            log.trouble("recover", err)
        time.sleep(wait)
        wait = min(wait * 2, 600)


def _leave() -> None:
    """Playwright waits half a minute for a browser that does not close, and for one that hangs, forever."""
    log.say("stopped: the browser did not close")
    print("\nStopped.")
    os._exit(0)


def _run(cfg, store) -> None:
    from werkzeug.serving import make_server

    from .web import create
    from .plan import read_again_if_changed
    from .worker import Worker

    port, once = cfg.settings["port"], secrets.token_urlsafe(32)
    worker = Worker(cfg, store)
    server = make_server("127.0.0.1", port, create(cfg, store, worker.notes, once), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def look():
        while True:
            look_once(store, cfg.settings)
            time.sleep(30)

    def copy():
        while True:
            copy_daily(store)
            time.sleep(3600)

    for job in (look, copy):
        threading.Thread(target=job, daemon=True).start()
    # Not "localhost": another program may answer to that name over IPv6.
    page = f"http://127.0.0.1:{port}/?key="
    print(f"Review applications at {page}{store.meta('page_token')}\n"
          "The link is your key to that page, so keep it to yourself. Press Ctrl+C here to stop.")
    if not config.wants_headless():
        # Other accounts can see which commands run, with the addresses in them. So this key works only once. On Linux they
        # see it before the browser can use it, so there the first visit is with the link above.
        webbrowser.open(page + once if sys.platform in ("darwin", "win32") else page.removesuffix("?key="))
    if cfg.settings["watch_feed_boards"]:
        print("The first round of job boards takes about ten minutes.")
    if again := read_again_if_changed(cfg, store):
        print(f"Your profile or answers changed, so {again} waiting application{'s are' if again > 1 else ' is'} filled in again.")
    patience = threading.Timer(LEAVE, _leave)
    patience.daemon = True
    try:
        with worker:
            try:
                keep_working(worker)
            finally:
                patience.start()
    finally:
        patience.cancel()


def _init(source: Path | None) -> None:
    profile = None
    if source is None and sys.stdin.isatty() and not (config.home() / "profile.yaml").exists():
        try:
            import readline  # noqa: F401 (makes the arrow keys work in input(), as on Windows)
        except ImportError:
            pass
        from .ask import interview
        print(f"This sets up {config.home()}, a private folder on this computer.")
        try:
            wanted = input("Answer a few questions now to fill in your profile? [Y/n] ").strip().lower() in ("", "y", "yes")
        except EOFError:  # nobody is there. Windows calls even its empty device a terminal
            wanted = False
            print()
        if wanted:
            profile = interview(input, print)
    made = config.init(source, profile)
    print(f"{config.home()}: " + (f"created {', '.join(made)}" if made else "already set up, nothing changed"))
    if made:
        print(f"Next: look over profile.yaml in that folder, put your résumé there as resume.pdf unless you already "
              f"gave its place, then run `{config.COMMAND} check`.")


def _find(settings: dict) -> None:
    try:
        rows, _ = finder.fetch(settings["feed_url"])
        items = finder.from_feed(rows, settings)
    except BAD_REPLY as err:
        raise Stop(f"The job feed: {network(err, settings['feed_url'])}") from err
    for ats, boards in settings["watch"].items():
        for board in boards:
            try:
                items += finder.from_board(ats, board, settings)
            except BAD_REPLY as err:
                print(network(err, f"{ats}/{board}"), file=sys.stderr)
    can_fill = lambda i: links.parse(i["url"]).ats in links.AUTO | links.ASSISTED
    for i in sorted(items, key=lambda i: (not can_fill(i), -(i["posted_at"] or 0))):
        print("*" if can_fill(i) else " ", one_line(f"{i['company']} | {i['title']} | {'; '.join(i['places'])} | {i['url']}"))
    print(f"{len(items)} matching job{'' if len(items) == 1 else 's'}, {sum(map(can_fill, items))} on a site applybot can fill in (*). "
          "`run` also checks the companies' own job boards, which takes longer.")


def _add(store: Store, urls: list[str]) -> int:
    failed = 0
    for url in urls:
        try:
            links.parse(url)
        except ValueError as err:
            failed = 1
            print(f"Not added: {err}", file=sys.stderr)
            continue
        try:
            job_id, said = finder.add_link(store, url)
            if said == "added" and store.get(job_id)["note"] == BY_HAND:
                said = 'added under "Apply by hand". Applybot can\'t fill in the forms of this site.'
            print(f"{url}: {said}")
        except BAD_REPLY as err:
            failed = 1
            print(f"Not added: {url}: {network(err, 'the job site')}", file=sys.stderr)
    return failed


def _rehearse(cfg, link: str, out: Path | None) -> None:
    from . import rehearse
    try:
        links.parse(link)
    except ValueError as err:
        raise Stop(str(err)) from err
    if out and not out.absolute().parent.is_dir():
        raise Stop(f"The folder for {out} does not exist.")
    try:
        report = rehearse.run(cfg, link)
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, ValueError) as err:
        said = network(err, "the job site")
        raise Stop(said[0].upper() + said[1:]) from err
    if out:
        out.touch(mode=0o600)
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"{report['company']}, {report['title']}")
    # The site gets no real reply here, so "no confirmation" is the normal end of a rehearsal.
    if report["would_send"] and report.get("result") in ("submitted", "check"):
        print("It worked. The form was filled in and submitted, and the application was caught on this computer.")
    else:
        print(f"It did not get as far as submitting. {_why_it_ended(report, link)}")
    for a in report["answers"]:
        value = ", ".join(a["value"]) if isinstance(a["value"], list) else a["value"]
        label = a["label"] if missing([a]) or a["source"] == "sample" else a["label"][:80]
        print(f"  {'*' if a['required'] else ' '} {label}: {value or '(blank)'}"
              + (" [sample, needs your answer]" if a["source"] == "sample" else
                 " [needs your answer]" if missing([a]) else " [you add this file]" if files_to_add([a]) else ""))
    print("No application was sent.")


def _why_it_ended(report: dict, link: str) -> str:
    """The notes are written for `run`, where there is a browser window and an approval. Here there is neither."""
    if report.get("result") in ("new", "questions", "ready"):
        return ("After a sample answer, the form asks something more. Put your own answers to the marked questions in "
                "answers.yaml, then try again.")
    if report.get("result") in ("submitted", "check"):
        return "The button was pressed, but no application was seen going out, so this form may not work with applybot."
    files = files_to_add(report["answers"])
    note = " ".join(s for s in re.split(r"(?<=\.) ", report["note"].replace(files, ""))  # a label can hold a full stop
                    if not re.search("browser window|mark it submitted", s))
    if not note and files:
        return f"The form was filled in. You add a file yourself ({files}), so the practice ends here."
    if not note and links.parse(link).ats in links.ASSISTED:
        return "The form was filled in. On this site you solve the CAPTCHA and submit yourself, so the practice ends here."
    return note


def command(args) -> int:
    if args.command == "init":
        _init(args.source)
        return 0
    if args.command == "check":  # first, because these help most when something else is wrong
        where = config.home() / log.NAME
        print(f"{versions()}\nLog of `run`: {'~' / where.relative_to(Path.home()) if where.is_relative_to(Path.home()) else where}")
    cfg = config.load()
    if args.command == "find":
        _find(cfg.settings)
        return 0
    if args.command != "add":
        trouble = config.problems(cfg)
        if args.command == "run":
            port = cfg.settings["port"]
            if taken(port):
                raise Stop(f"Port {port} is in use. If applybot is already running, open the link in its terminal window. "
                           "If not, set another port in settings.yaml.")
        if args.command != "rehearse" and no_screen():
            trouble.append("no screen found, so there is nowhere to show the application forms. Run this on a computer "
                           "with a desktop, or set APPLYBOT_HEADLESS=1 to work without a window.")
        if not cfg.settings["browser_path"] or Path(cfg.settings["browser_path"]).is_file():
            try:
                browser = browser_version(cfg.settings)
            except Stop as err:
                trouble.append(str(err))
        if trouble:
            raise Stop(config.listed(trouble))
        if args.command != "rehearse":
            for note in config.notes(cfg):
                print(f"Note: {note}")
    if args.command == "check":
        print(f"Browser: {browser}\nReady to run.")
    elif args.command == "rehearse":
        _rehearse(cfg, args.link, args.json)
    else:
        held = only_copy(cfg) if args.command == "run" else None  # noqa: F841
        store = Store(cfg.home / "applybot.db")
        if args.command == "run":
            log.start(cfg.home)
            log.say(f"started: {versions()}, {browser}")
            store.back_up_daily()
        finder.record_past(store, cfg.settings["already_applied"])
        if args.command == "add":
            return _add(store, args.links)
        try:
            _run(cfg, store)
        except BaseException as err:
            log.trouble("stopped", err)
            raise
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="applybot", description=__doc__)
    parser.add_argument("--version", action=Versions, nargs=0, help="show the versions to put in a bug report")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    p = sub.add_parser("init", help="create your private folder")
    p.add_argument("--from", dest="source", type=Path, metavar="FOLDER",
                   help="copy profile.yaml, answers.yaml and settings.yaml from this folder")
    sub.add_parser("check", help="say what is missing from your setup")
    sub.add_parser("find", help="list matching jobs without queueing them")
    p = sub.add_parser("add", help="queue one or more job links")
    p.add_argument("links", nargs="+", metavar="link")
    p = sub.add_parser("rehearse", help="practice on a real form without sending an application")
    p.add_argument("link")
    p.add_argument("--json", type=Path, metavar="FILE",
                   help="also write the full report. It holds your personal details, so keep it private")
    sub.add_parser("run", help="find, fill, and submit what you approve")
    args = parser.parse_args(argv)

    # A Windows console can't show every character in a company name. Print a ? rather than stop.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", line_buffering=True)
    try:
        return command(args)
    except (config.ConfigError, Stop) as err:
        print(err, file=sys.stderr)
    except BrowserError as err:
        print(f"The browser stopped working: {str(err).splitlines()[0]}\nRun `{config.COMMAND} check` to test it.",
              file=sys.stderr)
    except NewerFile as err:
        print(err, file=sys.stderr)
    except sqlite3.Error as err:
        file = config.home() / "applybot.db"
        print(f"Could not use {file}: {err}", file=sys.stderr)
        if "malformed" in str(err) or "not a database" in str(err):
            print(f"The file is damaged. If there is a {file.name}.1 next to it, that is a copy from an earlier day: move the "
                  f"damaged file away, with any {file.name}-wal and {file.name}-shm, and rename the copy to {file.name}. "
                  "It does not know what you sent after it was made, so check your email before you approve anything.", file=sys.stderr)
    except OSError as err:
        print(f"Could not finish: {err}", file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        logging.getLogger("asyncio").disabled = True  # the browser we cut off would complain while closing
        print("\nStopped.")
        return 130 if args.command != "run" else 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
