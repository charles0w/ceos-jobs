"""The loop that reads forms, and submits the ones you approved. Nothing else submits."""
from __future__ import annotations

import functools
import mimetypes
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from . import finder, form, links, log, postings
from .answers import as_list, files_to_add, missing
from .config import Config, ConfigError, browser_options, wants_headless
from .guard import Guard, who_you_are
from .plan import may_read, resolve, same_question, without_question
from .store import BY_HAND, STATUS, Store, bytes_hash, file_hash, holds, midnight, still


VIEW = {"width": 1100, "height": 900}
SETTLE = 1200     # ms for a page to finish drawing its form


TRY_AGAIN = 300  # seconds until a form that could not be reached is tried again
GIVE_UP = 288    # and how many times: a day of trying, however long the computer sleeps in between
IN_A_ROW = 3     # after so many it is the connection or the site, so the others wait too, and go one at a time
HOLD = 60        # seconds between those
KEEP_PREVIEWS = 30 * 86400


class Unreachable(Exception):
    """No answer from the site, or a "busy" one. That says nothing about the job, so it keeps its place."""


class Closed(form.FormError):
    """The employer took the posting down."""


def notify(text: str) -> None:
    print(text)
    if sys.platform == "darwin":
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        'display notification (item 1 of argv) with title "Applybot"', "-e", "end run", text],
                       check=False, capture_output=True)


def window_closed(err: Exception) -> bool:
    return type(err).__name__ == "TargetClosedError"


def why(err: Exception) -> str:
    if isinstance(err, (form.FormError, ConfigError, Unreachable)):
        return str(err)[:1].upper() + str(err)[1:]
    if isinstance(err, OSError) and err.filename:
        return f"{err.filename} could not be read ({err.strerror})."
    if window_closed(err):
        return "The browser window was closed."
    return f"{type(err).__name__}: {(str(err).splitlines() or [''])[0]}"


def logged(step):
    """One line in the log for each form that is read or sent."""
    @functools.wraps(step)
    def timed(self, job: dict) -> str:
        began, result = time.monotonic(), "ended with an error"
        try:
            result = step(self, job)
            return result
        finally:
            log.say(f"job {job['id']} {job['ats']} {step.__name__}: {result}, {time.monotonic() - began:.1f} s")
    return timed


class Worker:
    def __init__(self, cfg: Config, store: Store, headless: bool | None = None, guard=None):
        self.cfg, self.store, self.guard = cfg, store, guard  # guard: see guard.py
        self.headless = wants_headless() if headless is None else headless
        self.shots = cfg.home / "screenshots"
        self.shots.mkdir(mode=0o700, exist_ok=True)
        self.reader = self.window = None  # hidden browser for reading, visible one for submitting
        self.open_pages: dict[int, object] = {}
        self.unsaid: list[int] = []  # jobs that were read since the last "14 to review"
        self.later: dict[int, tuple[int, float]] = {}  # job: (how many times it could not be reached, when to try again)
        self.missed, self.hold = 0, 0.0  # forms in a row that could not be reached, and until when to leave them all alone
        self.trouble: tuple[float, str] | None = None  # since when nothing works, and why
        self._settle_interrupted()
        self._drop_old_previews()
        for job in store.list("yours", "check"):
            if "browser window" in job["note"]:
                store.move(job["id"], job["status"], as_of=job["updated_at"], note=still(job, (
                    "Applybot was stopped, so the window with the filled-in form is closed. "
                    + ("If you did not submit it there, start it over." if job["status"] == "yours" else
                       "Submit was pressed, but no confirmation was seen. Check your email before trying again."))))

    def _settle_interrupted(self) -> None:
        """If we died around a submit, or could not write down how it ended (a full disk), we cannot know whether it
        went through. Ask, never retry. Nothing else submits, so between two steps no job can really be on its way."""
        for job in self.store.list("submitting"):
            self.store.move(job["id"], "check", only_from=("submitting",),
                            note="Stopped while submitting. Check your email before trying again.")

    def _drop_old_previews(self) -> None:
        """A picture is about 0.6 MB, and nobody looks at these again. The ones taken after sending are kept, as proof."""
        done = {job["id"] for job in self.store.list("submitted", "skipped", brief=True)}
        for picture in self.shots.glob("*-preview.png"):
            try:
                if int(picture.name.split("-")[0]) in done and time.time() - picture.stat().st_mtime > KEEP_PREVIEWS:
                    picture.unlink()
            except (OSError, ValueError):
                pass

    def notes(self) -> list[str]:
        """What to say at the top of the list. The review page asks, from its own thread."""
        out = []
        if self.trouble:
            since, said = self.trouble
            when = time.strftime("%H:%M" if since >= midnight() else "%B %d, %H:%M", time.localtime(since))
            out.append(f"Trouble since {when}: {said} Applybot keeps trying. If this stays, start it again.")
        resting = set(self.later)
        if resting and (n := len(resting & {job["id"] for job in self.store.list("new", "approved", brief=True)})):
            out.append(f"{n} form{'s' if n > 1 else ''} could not be reached. Applybot tries again every few minutes.")
        if n := len(self.open_pages):
            out.append(f"{n} browser window{'s' if n > 1 else ''} with a filled-in form {'are' if n > 1 else 'is'} open. A window "
                       'closes when you press "Mark submitted" or "Skip this job" on the page of its application.')
        return out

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

    def recover(self) -> None:
        """Playwright does its work in a second program. When that one dies, every window goes with it and nothing
        works until there is a new one."""
        try:
            self.pw.request.new_context().dispose()
        except Exception as err:
            if not window_closed(err):
                return  # it is there, so leave the windows alone. You may be busy in one
            self.__exit__()
            self.reader = self.window = None
            self.open_pages.clear()
            self.__enter__()

    def _reading_page(self):
        """Ashby stores answers as they are typed, so reading a form happens behind the guard:
        nothing you wrote goes out before you approve it."""
        if self.reader is None or not self.reader.is_connected():
            self.reader = self._start(lambda: self.pw.chromium.launch(headless=True, **browser_options(self.cfg.settings)))
        context = self.reader.new_context(viewport=VIEW, service_workers="block")
        guard = self.guard or Guard()
        guard.private = who_you_are(self.cfg.profile.get("identity") or {})
        guard.attach(context)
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
                viewport=VIEW, **({"service_workers": "block"} if self.guard else {}),
                **browser_options(self.cfg.settings))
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
        page.set_default_timeout(10000)  # a covered box must not hold everything up for long
        try:
            reply = page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=45000)
        except BrowserError as err:
            if type(err).__name__ == "TimeoutError" or "net::ERR_" in str(err):
                raise Unreachable("The site could not be reached.") from err
            raise
        if reply and (reply.status == 429 or reply.status >= 500):
            raise Unreachable(f"The site is having trouble (error {reply.status}).")
        # A closed posting can lead to the company's job list, which has boxes to type in but nothing to submit.
        button = page.get_by_role("button", name=form.SUBMIT)
        for _ in range(100):
            if button.count() and button.first.is_visible():
                break
            if form.CLOSED.search(page.locator("body").inner_text()):
                raise Closed("this posting is closed")
            page.wait_for_timeout(200)
        else:
            raise form.FormError("no application form on the page (the posting may be closed)")
        page.wait_for_timeout(SETTLE)

    # -- step 1: read and preview --------------------------------------------
    @logged
    def prepare(self, job: dict) -> str:
        if not links.can_fill(job["ats"], job["board"]):
            self.store.move(job["id"], "yours", only_from=("new",), note=BY_HAND)
            return "yours"
        page = self._reading_page()
        saves = form.Saves(page)
        try:
            self._open(page, job)
            posting = self._posting(job)  # Ashby's form page does not show it
            if said := form.forbids(page.locator("body").inner_text()) or form.forbids(posting):
                self.store.move(job["id"], "yours", only_from=("new",), as_of=job["updated_at"], posting=posting,
                                note=still(job, f'This employer does not want automated applications: "{said[:300]}" Apply by hand.'))
                return "yours"
            answers: list[dict] = []
            trouble: list[str] = []
            for _ in range(4):  # answering one question can reveal another
                fields = form.read(page)
                if not fields:
                    raise form.FormError("no questions found on the page")
                # Answering can also turn an optional question into a required one.
                if [(f.key, f.required, f.kind, f.options) for f in fields] == \
                        [(a["key"], a["required"], a["kind"], a["options"]) for a in answers]:
                    break
                answers = resolve(self.cfg, self.store, job, fields)
                trouble = form.fill(page, fields, answers, None, saves)
            resume = self.cfg.resume_for(job["title"])
            page.screenshot(path=self.shots / f"{job['id']}-preview.png", full_page=True)
            status = "questions" if missing(answers) else "ready"
            notes = [job["note"], "Preview: " + "; ".join(trouble) if trouble else ""]
            self.store.move(job["id"], status, only_from=("new",), as_of=job["updated_at"], answers=answers,
                            unused=without_question(job, answers), posting=posting, resume=str(resume),
                            resume_hash=file_hash(resume), prepared_at=job["prepared_at"] or time.time(),
                            note=" ".join(filter(None, notes)))
        except Unreachable as err:
            status = self._put_off(job, err, "new")
        except Exception as err:
            log.trouble(f"job {job['id']}", err)
            status = self._fail(job, err, "new")
        finally:
            try:
                page.context.close()
            except Exception:
                pass  # the browser is gone; the next job starts a new one
        return status

    def _posting(self, job: dict) -> str:
        """The posting's text, to read next to the questions. The form can be filled in without it."""
        if finder.paused(self.store, job["ats"]):
            return job["posting"]
        try:
            return postings.read(job) or job["posting"]
        except Exception as err:  # a site can send anything
            finder.pause_if_busy(self.store, job["ats"], err)
            return job["posting"]

    def _put_off(self, job: dict, err: Exception, was: str) -> str:
        """Wifi drops and laptops wake up offline. Leave the job as it is, approval included, and try again later."""
        tries = self.later.get(job["id"], (0, 0))[0] + 1
        if self.guard or tries > GIVE_UP:  # a rehearsal has no later
            self.later.pop(job["id"], None)
            return self._fail(job, err, was)
        self.missed += 1
        self.later[job["id"]] = tries, time.time() + TRY_AGAIN
        self.hold = time.time() + HOLD if self.missed >= IN_A_ROW else 0
        return "later"

    def _fail(self, job: dict, err: Exception, was: str) -> str:
        # Several failures that are not yours mean that the site has changed: see Store.failing_sites.
        yours = window_closed(err) or isinstance(err, (Closed, Unreachable, ConfigError, OSError))
        self.store.move(job["id"], "failed", only_from=(was,), as_of=job["updated_at"], note=still(job, why(err)),
                        site_failed=not yours)
        return "failed"

    # -- step 2: submit exactly what was approved -----------------------------
    @logged
    def submit(self, job: dict) -> str:
        resume = Path(job["resume"])
        # The file is read once. What was checked here is what gets attached, even if you save a new version meanwhile.
        try:
            data = resume.read_bytes()
        except OSError:
            data = None
        if data is None or not holds(job, bytes_hash(data)) or missing(job["answers"]) \
                or len({a["key"] for a in job["answers"]}) != len(job["answers"]):
            return self._again(job, "Your résumé or answers changed after you approved. Please review again.")
        file = dict(name=resume.name, mimeType=mimetypes.guess_type(resume.name)[0] or "application/octet-stream", buffer=data)
        page, pressed = self._submitting_page(), False
        saves = form.Saves(page)
        try:
            self._open(page, job)
            plan = {a["key"]: a for a in job["answers"]}
            fields, before = [], None
            for _ in range(len(plan) + 2):  # each answer can bring up one more question
                fields = form.read(page, plan)
                keys = {f.key for f in fields}
                changed = {f.key for f in fields if f.key in plan and self._differs(f, plan[f.key])}
                # You approved the form as it looks when filled in, so the first round only fills what it recognizes.
                if before is not None:
                    if changed:
                        return self._again(job, "The form changed after you approved. Please review again.")
                    if keys - set(plan) - before:
                        return self._follow_up(job, page, fields, saves)
                    if keys - saves.attached == before:
                        break
                if trouble := form.fill(page, [f for f in fields if f.key not in changed], job["answers"], file, saves):
                    return self._hand_over(job, page, "Not submitted: " + "; ".join(trouble) +
                                           ". Fix it and submit in the browser window, then mark it submitted here.")
                before = keys - saves.attached
            else:
                return self._hand_over(job, page, "Not submitted: the questions keep changing. "
                                                  "Finish in the browser window, then mark it submitted here.")
            if keys | saves.attached != set(plan):
                return self._again(job, "The form changed after you approved. Please review again.")

            files, assisted = files_to_add(job["answers"]), job["ats"] in links.ASSISTED
            if files or assisted:
                left = ", ".join([f"add the file ({files})"] * bool(files) + ["solve the CAPTCHA"] * assisted)
                return self._hand_over(job, page, f"Filled in and waiting in the browser window. {left[0].upper() + left[1:]}, "
                                                  "press submit, then mark it submitted here.")
            if form.challenged(page):
                return self._hand_over(job, page, "A CAPTCHA appeared. Finish in the browser window.")

            try:
                button = form.submit_button(page)
            except form.FormError as err:
                return self._hand_over(job, page, f"Not submitted: {err}. Finish in the browser window, "
                                                  "then mark it submitted here.")
            # Look once more: a page can still change boxes on its own, for example after reading the résumé.
            checked = form.contents(page)
            fields = form.read(page, plan)
            if {f.key for f in fields} | saves.attached != set(plan):
                return self._again(job, "The form changed after you approved. Please review again.")
            if trouble := form.check(page, fields, job["answers"]):
                return self._hand_over(job, page, "Not submitted: " + "; ".join(trouble.values()) +
                                       ". Fix it and submit in the browser window, then mark it submitted here.")
            # The gate. Only an approved job can pass, and only once.
            permit = self.store.claim(job, bytes_hash(data))
            if permit is None:
                return "skipped"
            pressed = True
            result, words = form.press_submit(page, button, checked, permit)
            self._shot(page, job)
            if result == "submitted":
                self.store.move(job["id"], "submitted", submitted_at=time.time(), note="")
                return "submitted"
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
        except Unreachable as err:  # only opening the page raises it, so nothing was typed yet
            return self._put_off(job, err, "approved")
        except Exception as err:
            log.trouble(f"job {job['id']}", err)
            if pressed:  # we cannot know whether it went through
                self.store.move(job["id"], "check", only_from=("submitting",),
                                note=f"Lost the page after pressing submit ({why(err)}) "
                                     "Check your email before trying again.")
                return "check"
            return self._fail(job, err, "approved")
        finally:
            if self.open_pages.get(job["id"]) is not page:
                try:
                    page.close()
                except Exception:
                    pass

    @staticmethod
    def _differs(f, a: dict) -> bool:
        """Whether the question is no longer the one you approved. A list may gain and lose other choices: the years
        offered for "End date" depend on "Start date"."""
        chosen = as_list(a["value"]) if a["options"] and f.kind != "checkbox" else []
        return f.kind != a["kind"] or bool(f.options) != bool(a["options"]) or not set(chosen) <= set(f.options) or f.help != a.get("help", f.help) or (f.required and not a["required"])

    def _again(self, job: dict, note: str) -> str:
        self.store.move(job["id"], "new", only_from=("approved",), as_of=job["updated_at"], note=still(job, note))
        return "new"

    def _follow_up(self, job: dict, page, fields, saves) -> str:
        """One of your answers brought up a question you have not seen. Add it and ask you again."""
        answers = resolve(self.cfg, self.store, job, fields)
        approved = same_question(job["answers"], answers)
        answers = [approved.get(a["key"], a) for a in answers]
        there = {a["key"] for a in answers}  # Greenhouse takes the résumé question away once it is attached
        answers += [a for a in job["answers"] if a["key"] in saves.attached - there]
        self._shot(page, job, "preview")
        status = "questions" if missing(answers) else "ready"
        self.store.move(job["id"], status, only_from=("approved",), as_of=job["updated_at"], answers=answers,
                        unused=without_question(job, answers), note=still(job, "Not submitted: one of your answers brought up another "
                                                             "question. Please review again."))
        return status

    def _hand_over(self, job: dict, page, note: str, pressed: bool = False) -> str:
        self.open_pages[job["id"]] = page
        self.store.move(job["id"], "yours", only_from=("submitting",) if pressed else ("approved",),
                        as_of=None if pressed else job["updated_at"], note=still(job, note))
        return "yours"

    def _shot(self, page, job: dict, name: str = "after") -> None:
        try:
            page.screenshot(path=self.shots / f"{job['id']}-{name}.png", full_page=True)
        except Exception:
            pass  # a missing picture must not change what happened

    def _close_finished(self) -> None:
        """Close windows you no longer need, so an application you started over is not sent by hand as well.
        And notice the ones you closed yourself."""
        for job_id, page in list(self.open_pages.items()):
            try:
                page.wait_for_timeout(1)  # news from the browser only arrives while we listen
            except Exception:
                pass
            if page.is_closed() or (self.store.get(job_id) or {}).get("status") not in ("yours", "check"):
                del self.open_pages[job_id]
                try:
                    page.close()
                except Exception:
                    pass

    # -- one turn of the loop -------------------------------------------------
    def step(self) -> str | None:
        """Do the most urgent thing: approved first, then anything new. None when idle."""
        self._settle_interrupted()
        self._close_finished()
        s, today, now = self.cfg.settings, midnight(), time.time()
        if now < self.hold <= now + HOLD:
            return None
        away = [i for i, (_, again) in self.later.items() if now < again <= now + TRY_AGAIN]
        if (job := self.store.next("approved", away)) and \
                self.store.count_since("submitted_at", today) < s["max_submitted_per_day"]:
            result = self.submit(job)
            if result != "later":
                self._reached(job)
                notify(f"{STATUS.get(result, 'Changed by you')}: {job['company']}, {job['title']}")  # a name in front could look like an option
            return result
        job = self.store.next("new", away)
        if job and may_read(job, self.store.count_since("prepared_at", today), s["max_prepared_per_day"]):
            result = self.prepare(job)
            if result != "later":
                self._reached(job)
            if result in ("ready", "questions"):
                self.unsaid.append(job["id"])
            return result
        self._say_what_was_read()
        return None

    def _reached(self, job: dict) -> None:
        self.later.pop(job["id"], None)
        self.missed = 0

    def _say_what_was_read(self) -> None:
        """Once for all of them, because 25 forms in a row are one piece of news."""
        jobs = [self.store.get(job_id) for job_id in dict.fromkeys(self.unsaid)]
        self.unsaid = []
        jobs = [job for job in jobs if job["status"] in ("ready", "questions")]  # you may have been faster
        if len(jobs) == 1:
            notify(f"Review: {jobs[0]['company']}, {jobs[0]['title']}")
        elif jobs:
            easy = sum(job["status"] == "ready" for job in jobs)
            notify(f"{len(jobs)} to review" + (f", {easy} need{'s' if easy == 1 else ''} no answers" if easy else ""))
