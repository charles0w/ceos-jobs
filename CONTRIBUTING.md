# Contributing

```bash
uv sync
uv run playwright install chromium
uv run pytest -n 4
uv run ruff check
```

On Linux, add `--with-deps` if the browser does not start. To use a browser you already have, set `APPLYBOT_TEST_BROWSER` to its full path. The tests run against local copies of forms and never contact a real site.

Local copies stay the same when a real site changes. So once a week, `scripts/canary.py` practises on one open internship on Greenhouse and one on Ashby, with a made-up person and nothing sent, and the end-to-end tests run in the Google Chrome that GitHub installs. When that fails, GitHub emails whoever last changed the schedule. It stops the weekly run after 60 days without a commit: start it again under Actions, "canary".

Waits for real pages are named constants, and the tests shorten them. Mark a test about timing with `@pytest.mark.real_waits`.

## Rules that must not break

- Nothing is submitted without approval of that exact set of answers and résumé.
- Never guess an answer. When a question isn't clearly one we know, leave it to the person.
- Consent boxes are always the person's.
- Never press Submit twice.
- No CAPTCHA solving, and nothing that hides the automation.
- `guard.py` treats any request it does not recognize as a write, and blocks it. Don't loosen that.

## Add an answer rule

The rules are in `applybot/answers.py`. The questions they are tested with are in `tests/questions.yaml`, and each is asked for all the made-up people in `tests/people.py`. If only you need an answer, put it in your own `answers.yaml` instead.

1. Add the question to `tests/questions.yaml` first, word for word from a real form, with the right answer for each person. Write `ask` where the profile does not settle it. Run `uv run pytest tests/test_questions.py` and see it fail.
2. Write the rule until it passes.
3. Add at least two look-alikes with `answer: ask`: questions with nearly the same words that your rule must leave blank. For "Are you at least 18 years old?" these are "Do you have 18 years of experience?" and "Are you at least 18 years old with a valid driver's license?".

A test fails when two topics (permission to work, age, studies and so on) want the same question. Make your rule narrower then. A rule that is not sure returns nothing. A blank costs the person a few seconds, a wrong answer can cost them the job.

- The log holds numbers, kinds of errors and places in the code. Never an answer, a question, a company or the text of an error. See `log.py`.

## Changes

- Start a bug fix with a test that fails.
- To look at a real form, use `uv run applybot rehearse "<link>"`. Never submit a made-up application to an employer.
- Keep real personal details out of code, tests, screenshots and issues. Tests use the made-up Sam Lee in `tests/conftest.py`.
- Open files with `encoding="utf-8"`. Windows uses something else by default.
- Keep code small and plain, and messages short enough to act on.
