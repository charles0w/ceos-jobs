# Contributing

```bash
uv sync
uv run playwright install chromium
uv run pytest -n 4
```

On Linux, add `--with-deps` if the browser does not start. To use a browser you already have, set `APPLYBOT_TEST_BROWSER` to its full path. The tests run against local copies of forms and never contact a real site.

## Rules that must not break

- Nothing is submitted without approval of that exact set of answers and résumé.
- Never guess an answer. When a question isn't clearly one we know, leave it to the person.
- Consent boxes are always the person's.
- Never press Submit twice.
- No CAPTCHA solving, and nothing that hides the automation.
- `rehearse.py` treats any request it does not recognize as a write, and blocks it. Don't loosen that.

- The log holds numbers, kinds of errors and places in the code. Never an answer, a question, a company or the text of an error. See `log.py`.

## Changes

- Start a bug fix with a test that fails.
- To look at a real form, use `uv run applybot rehearse "<link>"`. Never submit a made-up application to an employer.
- Keep real personal details out of code, tests, screenshots and issues. Tests use the made-up Sam Lee in `tests/conftest.py`.
- Open files with `encoding="utf-8"`. Windows uses something else by default.
- Keep code small and plain, and messages short enough to act on.
