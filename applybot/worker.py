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
from .config import Config, ConfigError, wants_headless
from .rehearse import Guard
from .store import Store, file_hash, plan_hash


VIEW = {"width": 1100, "height": 900}


MAYBE_SENT = "This may already have been sent. Check your email before you apply again."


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
    # Reading a form again must not lose what you typed for this job. You still approve it again.
    typed = {a["key"]: a for a in job["answers"] if a["source"] in ("you", "cleared")}
    for a in answers:
        was = typed.get(a.key)
        if was and (was["source"] == "cleared" or (was["kind"], was["options"]) == (a.kind, a.options)):
            a.value, a.source = was["value"], was["source"]
        if not _fits(a.kind, a.value):
            a.value, a.source = None, "blank"
    _whole_dates(answers)
    return [a.dump() for a in answers]


def _whole_dates(answers) -> None:
    """A month without its year is worse than a blank: Ashby then fills in the current year by itself."""
    parts = {a.key: a for a in answers}
    for a in answers:
        other = parts.get(a.key.replace(" month#", " year#") if " month#" in a.key else a.key.replace(" year#", " month#"))
        if other and other is not a and a.source == "profile" and other.value is None:
            a.value, a.source = None, "blank"


def _fits(kind: str, value) -> bool:
    """A calendar box needs a day. "May 2028" does not name one, so that is for you to answer."""
    return kind != "date" or value is None or form.as_date(value) is not None


def _why(err: Exception) -> str:
    if isinstance(err, (form.FormError, ConfigError)):
        return str(err)
    if type(err).__name__ == "TargetClosedError":
        return "The browser window was closed."
    return f"{type(err).__name__}: {(str(err).splitlines() or [''])[0]}"


def _still(job: dict, note: str) -> str:
    """A job that may already have gone out keeps saying so, whatever happens to it next."""
    return f"{note} {MAYBE_SENT}" if MAYBE_SENT in job["note"] else note


def refresh_waiting(cfg: Config, store: Store) -> None:
    """After you save an answer, fill it in on other applications waiting for the same question."""
    for job in store.list("questions"):
        fields = [form.Field(a["label"], a["kind"], a["required"], a["options"], int(a["key"].rsplit("#", 1)[1]),
                             help=a.get("help", ""))
                  for a in job["answers"]]
        # Only blanks are filled in. One the site did not recognize needs your words, not the profile's again.
        answers = [new if not old["value"] and (new["source"] == "saved" or not old.get("offers")) else old
                   for old, new in zip(job["answers"], resolve(cfg, store, job, fields))]
        if answers != job["answers"]:
            store.move(job["id"], "questions" if missing(answers) else "ready",
                       only_from=("questions",), as_of=job["updated_at"], answers=answers)


class Worker:
    def __init__(self, cfg: Config, store: Store, headless: bool | None = None, guard=None):
        self.cfg, self.store, self.guard = cfg, store, guard  # guard: see rehearse.py
        self.headless = wants_headless() if headless is None else headless
        self.shots = cfg.home / "screenshots"
        self.shots.mkdir(mode=0o700, exist_ok=True)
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
        """Ashby stores answers as they are typed, so reading a form happens behind the guard:
        nothing you wrote goes out before you approve it."""
        if self.reader is None or not self.reader.is_connected():
            self.reader = self._start(lambda: self.pw.chromium.launch(headless=True, **self._launch_options()))
        context = self.reader.new_context(viewport=VIEW, service_workers="block")
        (self.guard or Guard()).attach(context)
        return context.new_page()

    @staticmethod
    def _start(launch):
        try:
            return launch()
        except Exception as err:
            raise ConfigError("The browser did not start. Close any other applybot window, and check browser_channel "
                              f"and browser_path in settings.yaml.\n{str(err).splitlines()[0]}") from err

    def _submitting_page(self):
        def start():
            context = self.pw.chromium.launch_persistent_context(
                str(self.cfg.home / "browser"), headless=self.headless,
                viewport=VIEW, **({"service_workers": "block"} if self.guard else {}), **self._launch_options())
            if self.guard:
                self.guard.attach(context)
            return context
        if self.window is None:
            self.window = self._start(start)
        try:
            return self.window.new_page()
        except Exception:  # you closed the window; open a fresh one
            self.window = self._start(start)
            return self.window.new_page()

    @staticmethod
    def _open(page, job: dict):
        page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=45000)
        # A closed posting can lead to the company's job list, which has boxes to type in but nothing to submit.
        button = page.get_by_role("button", name=form.SUBMIT)
        for _ in range(100):
            if button.count() and button.first.is_visible():
                break
            if form.CLOSED.search(page.locator("body").inner_text()):
                raise form.FormError("this posting is closed")
            page.wait_for_timeout(200)
        else:
            raise form.FormError("no application form on the page (the posting may be closed)")
        page.wait_for_timeout(1200)

    # -- step 1: read and preview --------------------------------------------
    def prepare(self, job: dict) -> str:
        if job["ats"] not in links.AUTO | links.ASSISTED or not job["board"]:
            self.store.move(job["id"], "yours", only_from=("new",),
                            note="This site is not supported yet. Open it and apply by hand.")
            return "yours"
        page = self._reading_page()
        saves = form.Saves(page)
        try:
            self._open(page, job)
            if said := form.forbids(page):
                self.store.move(job["id"], "yours", only_from=("new",),
                                note=_still(job, f'This employer does not want automated applications: "{said[:300]}" Apply by hand.'))
                return "yours"
            answers: list[dict] = []
            trouble: list[str] = []
            for _ in range(4):  # answering one question can reveal another
                fields = form.read(page)
                if not fields:
                    raise form.FormError("no questions found on the page")
                # Answering can also turn an optional question into a required one.
                if [(f.key, f.required) for f in fields] == [(a["key"], a["required"]) for a in answers]:
                    break
                answers = resolve(self.cfg, self.store, job, fields)
                trouble = form.fill(page, fields, answers, None, saves)
            resume = self.cfg.resume_for(job["title"])
            page.screenshot(path=self.shots / f"{job['id']}-preview.png", full_page=True)
            status = "questions" if missing(answers) else "ready"
            notes = [job["note"], "Preview: " + "; ".join(trouble) if trouble else ""]
            if files := [a["label"] for a in missing(answers) if a["kind"] == "file"]:
                status = "yours"  # only the résumé is ever attached, so this could never be completed here
                notes.append(f"This form also needs a file that only you can add ({', '.join(files)}). Apply by hand.")
            self.store.move(job["id"], status, only_from=("new",), answers=answers, resume=str(resume),
                            resume_hash=file_hash(resume), prepared_at=time.time(), approved_hash=None,
                            note=" ".join(filter(None, notes)))
        except Exception as err:
            status = self._fail(job, _why(err), "new")
        finally:
            try:
                page.context.close()
            except Exception:
                pass  # the browser is gone; the next job starts a new one
        return status

    def _fail(self, job: dict, note: str, was: str) -> str:
        self.store.move(job["id"], "failed", only_from=(was,), as_of=job["updated_at"], note=_still(job, note),
                        approved_hash=None)
        return "failed"

    # -- step 2: submit exactly what was approved -----------------------------
    def submit(self, job: dict) -> str:
        resume = Path(job["resume"])
        if not job["approved_hash"] or missing(job["answers"]) or not resume.exists() \
                or len({a["key"] for a in job["answers"]}) != len(job["answers"]) \
                or plan_hash(job["answers"], file_hash(resume)) != job["approved_hash"]:
            return self._again(job, "Your résumé or answers changed after you approved. Please review again.")
        page, keep, pressed = self._submitting_page(), False, False
        saves = form.Saves(page)
        try:
            self._open(page, job)
            plan = {a["key"]: a for a in job["answers"]}
            fields, before = [], None
            for _ in range(len(plan) + 2):  # each answer can bring up one more question
                fields = form.read(page)
                keys = {f.key for f in fields}
                if any(f.key in plan and self._differs(f, plan[f.key]) for f in fields) or (before is None and keys - set(plan)):
                    return self._again(job, "The form changed after you approved. Please review again.")
                if keys - saves.attached == before:
                    break
                if keys - set(plan):
                    return self._follow_up(job, page, fields)
                if trouble := form.fill(page, fields, job["answers"], resume, saves):
                    keep = True
                    return self._hand_over(job, page, "Not submitted: " + "; ".join(trouble) +
                                           ". Fix it and submit in the browser window, then mark it submitted here.")
                before = keys - saves.attached
            else:
                keep = True
                return self._hand_over(job, page, "Not submitted: the questions keep changing. "
                                                  "Finish in the browser window, then mark it submitted here.")
            if keys | saves.attached != set(plan):
                return self._again(job, "The form changed after you approved. Please review again.")

            if job["ats"] in links.ASSISTED:
                keep = True
                return self._hand_over(job, page, "Filled in and waiting in the browser window. "
                                                  "Solve the CAPTCHA, press submit, then mark it submitted here.")
            if form.challenged(page):
                keep = True
                return self._hand_over(job, page, "A CAPTCHA appeared. Finish in the browser window.")

            try:
                button = form.submit_button(page)
            except form.FormError as err:
                keep = True
                return self._hand_over(job, page, f"Not submitted: {err}. Finish in the browser window, "
                                                  "then mark it submitted here.")
            # Look once more: a page can still change boxes on its own, for example after reading the résumé.
            checked = form.contents(page)
            fields = form.read(page)
            if {f.key for f in fields} | saves.attached != set(plan):
                return self._again(job, "The form changed after you approved. Please review again.")
            if trouble := form.check(page, fields, job["answers"]):
                keep = True
                return self._hand_over(job, page, "Not submitted: " + "; ".join(trouble.values()) +
                                       ". Fix it and submit in the browser window, then mark it submitted here.")
            # The gate. Only an approved job can pass, and only once.
            if not self.store.move(job["id"], "submitting", only_from=("approved",), as_of=job["updated_at"]):
                return "skipped"
            pressed = True
            result, words = form.press_submit(page, button, checked)
            self._shot(page, job)
            if result == "submitted":
                self.store.move(job["id"], "submitted", submitted_at=time.time(), note="")
                return "submitted"
            keep = True
            if result == "changed":
                return self._hand_over(job, page, "Not submitted: the page changed an answer at the last moment. Check it "
                                                  "and submit in the browser window, then mark it submitted here.", pressed)
            if result == "blocked":
                return self._hand_over(job, page, "The site wants a CAPTCHA or an emailed code. "
                                                  "Finish in the browser window, then mark it submitted here.", pressed)
            if result == "rejected":
                return self._hand_over(job, page, f"The site flagged one or more answers{': ' + words if words else ''}. "
                                                  "Fix them in the browser window.", pressed)
            self.open_pages[job["id"]] = page
            self.store.move(job["id"], "check", note=(
                f"The site did not accept it, and said: {words}" if result == "refused" else
                "Pressed submit but saw no confirmation. Check the browser window and your email before trying again."))
            return "check"
        except Exception as err:
            if pressed:  # we cannot know whether it went through
                self.store.move(job["id"], "check", only_from=("submitting",),
                                note=f"Lost the page after pressing submit ({_why(err)}) "
                                     "Check your email before trying again.")
                return "check"
            return self._fail(job, _why(err), "approved")
        finally:
            if not keep:
                try:
                    page.close()
                except Exception:
                    pass

    @staticmethod
    def _differs(f, a: dict) -> bool:
        return f.kind != a["kind"] or f.options != a["options"] or f.help != a.get("help", f.help) or (f.required and not a["required"])

    def _again(self, job: dict, note: str) -> str:
        self.store.move(job["id"], "new", only_from=("approved",), as_of=job["updated_at"], note=_still(job, note),
                        approved_hash=None)
        return "new"

    def _follow_up(self, job: dict, page, fields) -> str:
        """One of your answers brought up a question you have not seen. Add it and ask you again."""
        plan = {a["key"]: a for a in job["answers"]}
        answers = [plan.pop(a["key"], a) for a in resolve(self.cfg, self.store, job, fields)] + list(plan.values())
        self._shot(page, job, "preview")
        status = "questions" if missing(answers) else "ready"
        self.store.move(job["id"], status, only_from=("approved",), as_of=job["updated_at"], answers=answers,
                        approved_hash=None, note=_still(job, "Not submitted: one of your answers brought up another "
                                                             "question. Please review again."))
        return status

    def _hand_over(self, job: dict, page, note: str, pressed: bool = False) -> str:
        self.open_pages[job["id"]] = page
        if pressed:
            self.store.move(job["id"], "yours", only_from=("submitting",), note=note)
        else:
            self.store.move(job["id"], "yours", only_from=("approved",), as_of=job["updated_at"], note=_still(job, note))
        return "yours"

    def _shot(self, page, job: dict, name: str = "after") -> None:
        try:
            page.screenshot(path=self.shots / f"{job['id']}-{name}.png", full_page=True)
        except Exception:
            pass  # a missing picture must not change what happened

    def _close_finished(self) -> None:
        """Close windows you no longer need, so an application you started over is not sent by hand as well."""
        for job_id, page in list(self.open_pages.items()):
            if (self.store.get(job_id) or {}).get("status") not in ("yours", "check"):
                del self.open_pages[job_id]
                try:
                    page.close()
                except Exception:
                    pass

    # -- one turn of the loop -------------------------------------------------
    def step(self) -> str | None:
        """Do the most urgent thing: approved first, then anything new. None when idle."""
        self._close_finished()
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
