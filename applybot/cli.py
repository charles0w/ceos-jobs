"""Find internships, fill the application, and submit only what you approve."""
from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
from pathlib import Path

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from . import config, finder, links
from .answers import missing
from .net import BadReply
from .store import NewerFile, Store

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


def browser_trouble(settings: dict) -> str | None:
    """Open and close a hidden browser, so a missing one is reported before any job is touched."""
    path, channel = settings["browser_path"], settings["browser_channel"]
    try:
        with sync_playwright() as pw:
            pw.chromium.launch(**({"executable_path": path} if path else {"channel": channel} if channel else {})).close()
    except BrowserError as err:
        own = config.COMMAND.replace("applybot", "playwright install chromium")
        text = str(err)
        if "missing dependencies" in text:
            return f"the browser needs system files that are missing. Run: {own} --with-deps"
        if channel and not path and "Unsupported chromium channel" in text:
            return (f"browser_channel in settings.yaml is {channel!r}, which is not a browser I know. Use chrome or msedge, "
                    f'or run `{own}` and set it to "".')
        if channel and not path and re.search("is not (found|supported)", text):
            return (f"the browser {channel!r} is not installed. Install Google Chrome, or run `{own}` and set "
                    'browser_channel: "" in settings.yaml.')
        if "Executable doesn't exist" in text and not path:
            return f"the browser is not installed. Run: {own}"
        return f"the browser did not start: {text.splitlines()[0]}"
    return None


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


def _run(cfg, store) -> None:
    from werkzeug.serving import make_server

    from .web import create
    from .plan import read_again_if_changed
    from .worker import Worker

    port = cfg.settings["port"]
    server = make_server("127.0.0.1", port, create(cfg, store), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def look():
        while True:
            try:
                if added := finder.sweep(store, cfg.settings):
                    print(f"{added} new job{'s' if added > 1 else ''}")
            except Exception as err:  # one bad round must not end the search
                print(f"Looking for jobs failed, will try again: {err}", file=sys.stderr)
            time.sleep(30)

    threading.Thread(target=look, daemon=True).start()
    # Not "localhost": another program may answer to that name over IPv6.
    print(f"Review applications at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    if cfg.settings["watch_feed_boards"]:
        print("The first round of job boards takes about five minutes.")
    if again := read_again_if_changed(cfg, store):
        print(f"Your profile or answers changed, so {again} waiting application{'s are' if again > 1 else ' is'} filled in again.")
    with Worker(cfg, store) as worker:
        failures = 0
        while True:
            try:
                idle, failures = worker.step() is None, 0
            except Exception as err:  # for example, Chrome was updating. A pressed Submit is never retried.
                failures += 1
                if failures == 5:
                    raise
                print(f"Something went wrong, will try again: {str(err).splitlines()[0]}", file=sys.stderr)
                time.sleep(30)
                continue
            if idle:
                time.sleep(2)


def _init(source: Path | None) -> None:
    profile = None
    if source is None and sys.stdin.isatty() and not (config.home() / "profile.yaml").exists():
        try:
            import readline  # noqa: F401. Makes the arrow keys work in input(). Windows does that by itself.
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
        print(f"{'*' if can_fill(i) else ' '} {i['company']} | {i['title']} | {'; '.join(i['places'])} | {i['url']}")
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
            print(f"{url}: {finder.add_link(store, url)[1]}")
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
                 " [needs your answer]" if missing([a]) else ""))
    print("No application was sent.")


def _why_it_ended(report: dict, link: str) -> str:
    """The notes are written for `run`, where there is a browser window and an approval. Here there is neither."""
    if report.get("result") in ("new", "questions", "ready"):
        return ("After a sample answer, the form asks something more. Put your own answers to the marked questions in "
                "answers.yaml, then try again.")
    if report.get("result") in ("submitted", "check"):
        return "The button was pressed, but no application was seen going out, so this form may not work with applybot."
    note = " ".join(s for s in re.split(r"(?<=\.) ", report["note"])
                    if not re.search("browser window|mark it submitted", s))
    if not note and links.parse(link).ats in links.ASSISTED:
        return "The form was filled in. On this site you solve the CAPTCHA and submit yourself, so the practice ends here."
    return note


def command(args) -> int:
    if args.command == "init":
        _init(args.source)
        return 0
    cfg = config.load()
    if args.command == "find":
        _find(cfg.settings)
        return 0
    if args.command != "add":
        trouble = config.problems(cfg)
        if args.command == "run":
            port = cfg.settings["port"]
            if taken(port):
                raise Stop(f"Port {port} is in use. If applybot is already running, open http://127.0.0.1:{port}. "
                           "If not, set another port in settings.yaml.")
        if args.command != "rehearse" and no_screen():
            trouble.append("no screen found, so there is nowhere to show the application forms. Run this on a computer "
                           "with a desktop, or set APPLYBOT_HEADLESS=1 to work without a window.")
        if not cfg.settings["browser_path"] or Path(cfg.settings["browser_path"]).is_file():
            trouble += filter(None, [browser_trouble(cfg.settings)])
        if trouble:
            raise Stop(config.listed(trouble))
        if args.command != "rehearse":
            for note in config.notes(cfg):
                print(f"Note: {note}")
    if args.command == "check":
        print("Ready to run.")
    elif args.command == "rehearse":
        _rehearse(cfg, args.link, args.json)
    else:
        held = only_copy(cfg) if args.command == "run" else None  # noqa: F841
        store = Store(cfg.home / "applybot.db")
        if args.command == "run":
            store.back_up_daily()
        finder.record_past(store, cfg.settings["already_applied"])
        if args.command == "add":
            return _add(store, args.links)
        _run(cfg, store)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="applybot", description=__doc__)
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
                  f"damaged file away and rename the copy to {file.name}.", file=sys.stderr)
    except OSError as err:
        print(f"Could not finish: {err}", file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        logging.getLogger("asyncio").disabled = True  # the browser we cut off would complain while closing
        print("\nStopped.")
        return 130 if args.command != "run" else 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
