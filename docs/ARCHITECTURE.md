# How applybot is built

One Python program, one SQLite file, one person. It runs on your own computer and has no server, account or cloud part. That is a decision, not a starting point: your answers never leave your computer before you approve them, and there is nothing to operate.

## The path of a job

```
company boards ─┐                                          ┌─ you: answer, approve or skip
shared feed ────┼─ finder ─→ jobs in ─→ worker reads the ─→│   (web)
pasted links ───┘            SQLite     form, behind the   └─→ worker fills the form, checks it
                                        guard, and plan        against the approval, and presses
                                        fills in answers       Submit once
```

Three threads share the file: the worker (it owns the browser, so it is the main thread), the search, and the review page. Every row has a version, `updated_at`. Whoever changes a row says which version they worked from, and loses if it has changed since.

## Who owns what

| Module | Owns | Must not |
|---|---|---|
| `answers.py` | From one question to one answer, or to "ask the person" | Know about browsers, files or other questions |
| `plan.py` | All answers of one form: the profile's, what you typed, what you saved | Open a browser |
| `form.py`, `scan.js` | Read, fill, check and press a form, going by what is on the page | Know about jobs or approvals |
| `guard.py` | What may leave the computer before you approve | Let through anything it does not recognize |
| `worker.py` | The browser and the order of work | Submit without `Store.claim` |
| `store.py` | The rows, the allowed moves, approving and claiming | Know why a job moves |
| `web.py` | The only place where a person decides | Submit |
| `finder.py`, `filters.py`, `names.py`, `links.py`, `net.py` | Finding jobs, politely | Touch a form |
| `postings.py` | The text of a posting, and its sentences about who can apply | Skip or rank a job |
| `rehearse.py` | A practice run on a throwaway queue | Send anything |
| `log.py` | The log: numbers, kinds of errors and places in the code | Hold an answer, a question or a company |
| `config.py`, `ask.py`, `cli.py` | Settings, first-time questions, commands | |

## Rules that hold, and what enforces each

| Rule | Enforced by |
|---|---|
| Nothing is submitted without your approval of this posting, these questions, these answers and this résumé | `Store.claim` compares a fingerprint of all four. It is the only source of the `Permit` that `form.press_submit` needs |
| Submit is pressed once per approval | A permit can be spent once, and `approved → submitting` is one atomic step |
| What was sent is never unknown to you | After the press, a job can only become submitted, yours or check. It never goes back by itself |
| Nothing typed leaves before you approve | Forms are read behind `Guard`, which treats every request it does not know as a write |
| A question is answered only when it is certain | `answers.py` answers when it knows every word of the question. Otherwise it stays blank and you are asked |
| Consent is yours | A tick box, or anything that says "I agree", is never filled in from the profile or for another company |
| What you typed is never replaced | `plan.resolve` keeps it, or leaves the question blank and shows what you had written |
| Trouble with a site is not the job's fault | `Unreachable` leaves the job, and an approval, where they were |

`tests/test_rules.py` reads the source code and fails when another module starts using what leads to a submit. If you need to change that test, stop and think.

## The states of a job

```mermaid
stateDiagram-v2
    [*] --> new: found or pasted
    [*] --> yours: site not supported
    new --> questions: read, something is missing
    new --> ready: read, complete
    questions --> ready: you answered
    ready --> approved: you approved
    questions --> approved: you answered and approved
    approved --> submitting: Store.claim
    submitting --> submitted: the site confirmed
    submitting --> check: no clear answer
    submitting --> yours: the site wants you
    approved --> new: the form or the résumé changed
    approved --> yours: a CAPTCHA, or a box that would not take the answer
    new --> failed: could not be read
    failed --> new: you try again
```

You can also skip a job, bring it back, stop an approved one, or say that you applied yourself. `FROM` in `store.py` is the full list, and `Store.move` refuses everything else.

## Adding things

**An answer rule.** See [CONTRIBUTING.md](../CONTRIBUTING.md). The question goes into the tests first, together with look-alikes that must stay blank. Wording that only you need belongs in your own `answers.yaml`.

**An application site.** First make sure an applicant may use it without an account, and that its form can be rehearsed. Then:

1. `links.py`: recognize its links, and say whether applybot may press Submit (`AUTO`) or leaves that to the person (`ASSISTED`, for sites with a CAPTCHA).
2. `finder.py`: read its public job list, if it has one.
3. `guard.py`: which of its requests are plain reads. Leave out what you are not sure about.
4. `scan.js` and `form.py`: only what its pages do that no other page does. Describe the feature, not the site, because employers put the same forms inside their own pages.
5. Rehearse at least ten real postings of different companies, and compare what was caught with what was approved.

**A column.** Add a step at the end of `STEPS` in `store.py`. Never change an earlier one. The file is copied before it is upgraded.

## Decided against

- **A server, queue or background service.** One person sends a few applications a day, one at a time. With 50,000 jobs the list still opens in 40 ms.
- **A plugin system or a class per site.** Three sites share one reader. A table of site facts is worth having when the fourth one comes.
- **Scoring jobs or skipping them automatically.** Requirements read from a posting are right about 80 to 90% of the time. That is good enough to quote and not good enough to hide a job.
- **Filling in Workday and similar sites.** They need an account per employer. They are listed for you to do by hand.
- **Retrying a submit that got no clear answer.** Only you can find out whether it arrived.
- **An AI service.** Nothing is sent to one, and no answer is generated.
- **Reporting errors to the author.** The log stays on your computer and never contains your answers.
