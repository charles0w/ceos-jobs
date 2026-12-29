"""applybot init | check | find | add <link> | rehearse <link> | run"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

from . import config, finder
from .store import Store


def _run(cfg, store) -> None:
    from werkzeug.serving import make_server

    from .web import create
    from .worker import Worker

    port = cfg.settings["port"]
    server = make_server("127.0.0.1", port, create(cfg, store), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def look():
        while True:
            if added := finder.sweep(store, cfg.settings):
                print(f"{added} new job{'s' if added > 1 else ''}")
            time.sleep(30)

    threading.Thread(target=look, daemon=True).start()
    print(f"Review applications at http://localhost:{port}  (Ctrl+C to stop)")
    with Worker(cfg, store) as worker:
        while True:
            if worker.step() is None:
                time.sleep(2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="applybot", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="create your private folder")
    p.add_argument("--from", dest="source", type=Path, help="copy profile.yaml, answers.yaml, settings.yaml from here")
    sub.add_parser("check", help="say what is missing from your setup")
    sub.add_parser("find", help="list matching jobs without queueing them")
    p = sub.add_parser("add", help="queue one or more job links")
    p.add_argument("links", nargs="+")
    p = sub.add_parser("rehearse", help="fill and submit a real form without sending anything")
    p.add_argument("link")
    p.add_argument("--json", type=Path, help="also write the full report, including what would have been sent")
    sub.add_parser("run", help="find, fill, and submit what you approve")
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            made = config.init(args.source)
            print(f"{config.home()}: " + (f"created {', '.join(made)}" if made else "already set up, nothing changed"))
            return 0
        cfg = config.load()
        trouble = config.problems(cfg)
        if args.command in ("check", "run", "rehearse") and trouble:
            print("Fix these first:\n" + "\n".join(f"  - {t}" for t in trouble))
            return 1
        if args.command == "check":
            print("Ready to run.")
            return 0
        if args.command == "find":
            rows, _ = finder.fetch(cfg.settings["feed_url"])
            items = finder.from_feed(rows, cfg.settings)
            for ats, boards in (cfg.settings.get("watch") or {}).items():
                for board in boards or []:
                    try:
                        items += finder.from_board(ats, board, cfg.settings)
                    except OSError as err:
                        print(f"{ats}/{board}: {err} (is the name right?)", file=sys.stderr)
            for i in sorted(items, key=lambda i: -(i["posted_at"] or 0)):
                print(f"{i['company']} | {i['title']} | {'; '.join(i['places'])} | {i['url']}")
            print(f"{len(items)} matching jobs")
            return 0
        if args.command == "rehearse":
            from . import rehearse
            report = rehearse.run(cfg, args.link)
            if args.json:
                args.json.write_text(json.dumps(report, indent=2))
            print(f"{report['company']}, {report['title']}\nResult: {report.get('result', report['prepared'])}"
                  + (f" ({report['note']})" if report["note"] else ""))
            for a in report["answers"]:
                print(f"  {'*' if a['required'] else ' '} {a['label'][:80]}: {a['value'] or '(blank)'}"
                      + (" [sample, needs your answer]" if a["source"] == "sample" else ""))
            print(f"Nothing was sent. {len(report['would_send'])} application request(s) caught.")
            return 0
        store = Store(cfg.home / "applybot.db")
        finder.record_past(store, cfg.settings["already_applied"] or [])
        if args.command == "add":
            for url in args.links:
                print(f"{url}: {finder.add_link(store, url)[1]}")
            return 0
        _run(cfg, store)
    except (config.ConfigError, ValueError) as err:
        print(err, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
