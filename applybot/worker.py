"""The loop that reads forms, and submits the ones you approved. Nothing else submits."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from . import form, links
from .answers import Resolver, drop_job_dates, missing
from .config import Config, ConfigError
from .store import Store, file_hash, plan_hash


VIEW = {"width": 1100, "height": 900}


def midnight() -> float:
    return datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def notify(text: str) -> None:
    print(text)
    if sys.platform == "darwin":
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        'display notification (item 1 of argv) with title "Applybot"', "-e", "end run", text],
                       check=False, capture_output=True)


def resolve(cfg: Config, store: Store, job: dict, fields) -> list[dict]:
    r = Resolver(cfg.profile, cfg.answers, store.saved(), job["company"], job["location"])
    answers = [r.answer(f) for f in fields]
    drop_job_dates(answers)
    return [a.dump() for a in answers]


def refresh_waiting(cfg: Config, store: Store) -> None:
    """After you save an answer, fill it in on other applications waiting for the same question."""
    for job in store.list("questions"):
        r = Resolver(cfg.profile, cfg.answers, store.saved(), job["company"], job["location"])
        changed = False
        for a in missing(job["answers"]):
            new = r.answer(form.Field(a["label"], a["kind"], a["required"], a["options"]))
            if new.value is not None:
                a["value"], a["source"], changed = new.value, new.source, True
        if changed:
            store.move(job["id"], "questions" if missing(job["answers"]) else "ready",
                       only_from=("questions",), answers=job["answers"])


class Worker:
    def __init__(self, cfg: Config, store: Store, headless: bool | None = None, guard=None):
        self.cfg, self.store, self.guard = cfg, store, guard  # guard: see rehearse.py
        self.headless = bool(os.environ.get("APPLYBOT_HEADLESS")) if headless is None else headless
        self.shots = cfg.home / "screenshots"
        self.shots.mkdir(exist_ok=True)
        self.reader = self.window = None  # hidden browser for reading, visible one for submitting
        self.open_pages: dict[int, object] = {}
        # If we died around a submit, we cannot know whether it went through. Ask, never retry.
        for job in store.list("submitting"):
            store.move(job["id"], "check", note="Stopped while submitting. Check your email before trying again.")

    # -- browsers -------------------------------------------------------------
    def __enter__(self):
        self.pw = sync_playwright().start()
        return self

    def __exit__(self, *_):
        for browser in (self.reader, self.window):
            try:
                browser and browser.close()
            except Exception:
                pass
        self.pw.stop()

    def _launch_options(self) -> dict:
        if path := self.cfg.settings.get("browser_path"):
            return {"executable_path": path}
        channel = self.cfg.settings.get("browser_channel")
        return {"channel": channel} if channel else {}

    def _reading_page(self):
        if self.reader is None or not self.reader.is_connected():
            self.reader = self.pw.chromium.launch(headless=True, **self._launch_options())
        context = self.reader.new_context(viewport=VIEW, **self._guard_options())
        if self.guard:
            self.guard.attach(context)
        return context.new_page()

    def _guard_options(self) -> dict:
        return {"service_workers": "block"} if self.guard else {}

    def _submitting_page(self):
        def start():
            context = self.pw.chromium.launch_persistent_context(
                str(self.cfg.home / "browser"), headless=self.headless,
                viewport=VIEW, **self._guard_options(), **self._launch_options())
            if self.guard:
                self.guard.attach(context)
            return context
        if self.window is None:
            self.window = start()
        try:
            return self.window.new_page()
        except Exception:  # you closed the window; open a fresh one
            self.window = start()
            return self.window.new_page()

    @staticmethod
    def _open(page, job: dict):
        page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=45000)
        try:
            page.locator("input:visible, textarea:visible").first.wait_for(timeout=20000)
        except Exception:
            raise form.FormError("no application form on the page (the posting may be closed)") from None
        page.wait_for_timeout(1200)

    # -- step 1: read and preview --------------------------------------------
    def prepare(self, job: dict) -> str:
        if job["ats"] not in links.AUTO | links.ASSISTED or not job["board"]:
            self.store.move(job["id"], "yours", only_from=("new",),
                            note="This site is not supported yet. Open it and apply by hand.")
            return "yours"
        page = self._reading_page()
        try:
            self._open(page, job)
            answers: list[dict] = []
            trouble: list[str] = []
            for _ in range(4):  # answering one question can reveal another
                fields = form.read(page)
                if not fields:
                    raise form.FormError("no questions found on the page")
                if [f.key for f in fields] == [a["key"] for a in answers]:
                    break
                answers = resolve(self.cfg, self.store, job, fields)
                trouble = form.fill(page, fields, answers, resume=None)
            resume = self.cfg.resume_for(job["title"])
            page.screenshot(path=self.shots / f"{job['id']}-preview.png", full_page=True)
            status = "questions" if missing(answers) else "ready"
            self.store.move(job["id"], status, only_from=("new",), answers=answers, resume=str(resume),
                            resume_hash=file_hash(resume), prepared_at=time.time(), approved_hash=None,
                            note=" ".join(x for x in (job["note"], "Preview: " + "; ".join(trouble) if trouble else "") if x))
        except (form.FormError, ConfigError, OSError) as err:
            status = self._fail(job, str(err), "new")
        except Exception as err:
            status = self._fail(job, f"{type(err).__name__}: {str(err).splitlines()[0]}", "new")
        finally:
            page.context.close()
        return status

    def _fail(self, job: dict, note: str, was: str) -> str:
        self.store.move(job["id"], "failed", only_from=(was,), note=note, approved_hash=None)
        return "failed"

    # -- step 2: submit exactly what was approved -----------------------------
    def submit(self, job: dict) -> str:
        resume = Path(job["resume"])
        if not job["approved_hash"] or not resume.exists() \
                or plan_hash(job["answers"], file_hash(resume)) != job["approved_hash"]:
            return self._again(job, "Your résumé or answers changed after you approved. Please review again.")
        page, keep = self._submitting_page(), False
        try:
            self._open(page, job)
            plan = {a["key"]: a for a in job["answers"]}
            fields = []
            for _ in range(4):
                fields = form.read(page)
                if any(self._differs(f, plan.get(f.key)) for f in fields):
                    return self._again(job, "The form changed after you approved. Please review again.")
                trouble = form.fill(page, fields, job["answers"], resume)
                if trouble:
                    keep = True
                    return self._hand_over(job, page, "Not submitted: " + "; ".join(trouble) +
                                           ". Fix it and submit in the browser window, then mark it submitted here.")
                if {f.key for f in form.read(page)} == {f.key for f in fields}:
                    break
            if {f.key for f in fields} != set(plan):
                return self._again(job, "The form changed after you approved. Please review again.")

            if job["ats"] in links.ASSISTED:
                keep = True
                return self._hand_over(job, page, "Filled in and waiting in the browser window. "
                                                  "Solve the CAPTCHA, press submit, then mark it submitted here.")
            if form.challenged(page):
                keep = True
                return self._hand_over(job, page, "A CAPTCHA appeared. Finish in the browser window.")

            # The gate. Only an approved job can pass, and only once.
            if not self.store.move(job["id"], "submitting", only_from=("approved",)):
                return "skipped"
            try:
                result = form.press_submit(page)
            except form.FormError as err:  # raised before the click
                self.store.move(job["id"], "failed", only_from=("submitting",), note=str(err), approved_hash=None)
                return "failed"
            except Exception as err:
                self.store.move(job["id"], "check", note=f"Lost the page after pressing submit ({type(err).__name__}). "
                                                         "Check your email before trying again.")
                return "check"
            self._shot(page, job)
            if result == "submitted":
                self.store.move(job["id"], "submitted", submitted_at=time.time(), note="")
                return "submitted"
            keep = True
            if result == "blocked":
                return self._hand_over(job, page, "The site wants a CAPTCHA or an emailed code. "
                                                  "Finish in the browser window, then mark it submitted here.")
            if result == "rejected":
                return self._hand_over(job, page, "The site flagged one or more answers. Fix them in the browser window.")
            self.open_pages[job["id"]] = page
            self.store.move(job["id"], "check", note="Pressed submit but saw no confirmation. Check the browser "
                                                     "window and your email before trying again.")
            return "check"
        except form.FormError as err:
            return self._fail(job, str(err), "approved")
        except Exception as err:
            return self._fail(job, f"{type(err).__name__}: {str(err).splitlines()[0]}", "approved")
        finally:
            if not keep:
                try:
                    page.close()
                except Exception:
                    pass

    @staticmethod
    def _differs(f, a: dict | None) -> bool:
        return a is None or f.kind != a["kind"] or f.options != a["options"] or (f.required and not a["required"])

    def _again(self, job: dict, note: str) -> str:
        self.store.move(job["id"], "new", only_from=("approved",), note=note, approved_hash=None)
        return "new"

    def _hand_over(self, job: dict, page, note: str) -> str:
        self.open_pages[job["id"]] = page
        self.store.move(job["id"], "yours", only_from=("approved", "submitting"), note=note)
        return "yours"

    def _shot(self, page, job: dict) -> None:
        try:
            page.screenshot(path=self.shots / f"{job['id']}-after.png", full_page=True)
        except Exception:
            pass  # a missing picture must not change what happened

    # -- one turn of the loop -------------------------------------------------
    def step(self) -> str | None:
        """Do the most urgent thing: approved first, then anything new. None when idle."""
        s, today = self.cfg.settings, midnight()
        if (job := self.store.next("approved")) and \
                self.store.count_since("submitted_at", today) < s["max_submitted_per_day"]:
            result = self.submit(job)
            notify(f"{job['company']}, {job['title']}: {result}")
            return result
        job = self.store.next("new")
        if job and (job["source"] == "you" or job["note"] or
                    self.store.count_since("prepared_at", today) < s["max_prepared_per_day"]):
            result = self.prepare(job)
            if result in ("ready", "questions"):
                notify(f"Review: {job['company']}, {job['title']}")
            return result
        return None
