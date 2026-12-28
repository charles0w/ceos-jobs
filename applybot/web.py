"""The review page. Only reachable from this computer."""
from __future__ import annotations

import secrets
import time
from pathlib import Path

from flask import Flask, abort, flash, redirect, render_template, request, send_file, url_for

from . import finder, links
from .answers import accept, missing, norm
from .config import Config
from .store import Store, file_hash, plan_hash
from .worker import refresh_waiting


def create(cfg: Config, store: Store) -> Flask:
    app = Flask(__name__, template_folder="templates")
    app.secret_key = secrets.token_bytes(32)
    token = secrets.token_urlsafe(32)
    allowed = {f"{h}:{cfg.settings['port']}" for h in ("127.0.0.1", "localhost")}

    @app.before_request
    def only_this_page():
        # Any website can send requests to localhost. The host check and the token make sure
        # that an approval can only come from this page.
        if request.host not in allowed:
            abort(403)
        if request.method == "POST" and not secrets.compare_digest(request.form.get("token", ""), token):
            abort(403)

    @app.context_processor
    def shared():
        return {"token": token, "assisted": links.ASSISTED}

    def find(job_id: int) -> dict:
        return store.get(job_id) or abort(404)

    @app.get("/")
    def index():
        return render_template("index.html", groups=[
            ("Needs your answers", store.list("questions")),
            ("Ready to approve", store.list("ready")),
            ("Finish by hand", store.list("yours")),
            ("Check these", store.list("check", "failed")),
            ("Working on it", store.list("approved", "submitting", "new", limit=50)),
            ("Submitted", store.list("submitted", limit=100)),
        ])

    @app.post("/add")
    def add():
        for line in request.form.get("links", "").split():
            try:
                _, message = finder.add_link(store, line)
                flash(f"{line}: {message}")
            except ValueError as err:
                flash(str(err))
        return redirect(url_for("index"))

    @app.get("/job/<int:job_id>")
    def job(job_id: int):
        item = find(job_id)
        shots = [n for n in ("preview", "after") if (cfg.home / "screenshots" / f"{job_id}-{n}.png").exists()]
        need = {a["key"] for a in missing(item["answers"])}
        ordered = sorted(item["answers"], key=lambda a: (a["key"] not in need, not a["required"]))
        return render_template("job.html", job=item, shots=shots, missing=need, ordered=ordered,
                               resume=Path(item["resume"]).name if item["resume"] else "",
                               previous=store.applied_to(item["company"], job_id))

    @app.get("/shot/<int:job_id>/<name>")
    def shot(job_id: int, name: str):
        if name not in ("preview", "after"):
            abort(404)
        path = cfg.home / "screenshots" / f"{job_id}-{name}.png"
        return send_file(path) if path.exists() else abort(404)

    @app.post("/job/<int:job_id>/save")
    def save(job_id: int):
        item = find(job_id)
        back = redirect(url_for("job", job_id=job_id))
        if item["status"] not in ("ready", "questions"):
            flash("This application has moved on. Nothing was changed.")
            return back
        answers = item["answers"]
        for i, a in enumerate(answers):
            if a["kind"] == "file":
                continue
            given = request.form.getlist(f"a{i}") if a["kind"] == "checkboxes" else request.form.get(f"a{i}", "")
            try:
                value = accept(a, given)
            except ValueError as err:
                flash(str(err))
                return back
            if value != a["value"]:
                a["value"], a["source"] = value, "you" if value else "blank"
            scope = {"company": item["company"].lower(), "all": "*"}.get(request.form.get(f"r{i}", ""))
            if scope and value:
                store.save_answer(f"{scope}|{norm(a['label'])}", value)
        left = missing(answers)
        states = ("ready", "questions")
        if request.form.get("do") == "approve" and not left:
            resume_hash = file_hash(item["resume"])
            if resume_hash != item["resume_hash"]:
                store.move(job_id, "ready", only_from=states, answers=answers, resume_hash=resume_hash)
                flash("Your résumé file changed since the preview. Check it, then approve again.")
                return back
            store.move(job_id, "approved", only_from=states, answers=answers, note="",
                       approved_hash=plan_hash(answers, resume_hash))
            flash(f"Approved: {item['company']}, {item['title']}")
        else:
            store.move(job_id, "questions" if left else "ready", only_from=states, answers=answers)
            if left:
                flash(f"Saved. {len(left)} required answer{'s' if len(left) > 1 else ''} still missing.")
        refresh_waiting(cfg, store)
        return redirect(url_for("index")) if not left else back

    @app.post("/job/<int:job_id>/move")
    def move(job_id: int):
        rules = {  # what you can do from where; submitting is never interrupted
            "skip": ("skipped", ("new", "questions", "ready", "approved", "yours", "failed", "check")),
            "retry": ("new", ("failed", "questions", "ready")),
            "done": ("submitted", ("yours", "check")),
            "retry_unsent": ("new", ("check", "yours")),
        }
        to, origin = rules.get(request.form.get("do", "")) or abort(400)
        extra = {"submitted_at": time.time()} if to == "submitted" else {"approved_hash": None}
        if not store.move(job_id, to, only_from=origin, note="", **extra):
            flash("This application has moved on. Nothing was changed.")
        return redirect(url_for("index"))

    return app
