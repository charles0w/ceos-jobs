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

`cli.py` starts three parts that share the file. The worker owns the browser, so it is the main thread. The search runs one thread for the feed and one for each site. The review page runs one for each request. Every row has a version, `updated_at`. Whoever changes a row because of what it said gives the version they read, and loses if it has changed since.

All writes go through `Store.db(write=True)`, which waits for as long as another program holds the file. A review page waits 15 seconds and then says so.

## Who owns what

| Module | Owns | Must not |
|---|---|---|
| `answers.py` | From one question to one answer, or to "ask the person" | Know about browsers, files or other questions |
| `plan.py` | All answers of one form: the profile's, what you typed, what you saved | Open a browser |
| `form.py`, `scan.js` | Read, fill, check and press a form, going by what is on the page | Know about jobs or approvals |
| `guard.py` | What may leave the computer before you approve | Let through a write, or anything it does not recognize |
| `worker.py` | The browser and the order of work | Submit without `Store.claim` |
| `store.py` | The rows, the allowed moves, approving and claiming, copies of the file | Open a browser or ask a site |
| `web.py` | The review page: the only place where a person decides | Submit |
| `finder.py` | The feed, the company boards and pasted links, with at least half a second between two requests to one site | Touch a form |
| `filters.py`, `names.py`, `links.py` | What a title says, what a company is called, which site a link belongs to | Ask a site |
| `net.py` | One request: compressed, only when something changed, never more than fits | |
| `postings.py` | The text of a posting, and the sentences about who can apply | Hide or judge a job |
| `rehearse.py` | A practice run on a throwaway queue, behind the guard | Send anything |
| `config.py`, `ask.py` | The three files in your private folder, and the only check of what is in them. First-time questions | |
| `cli.py` | The commands, and the loop that keeps going when something breaks | |
| `log.py` | What happened and when, for a bug report | Hold an answer, a question, a company or the text of an error |

A name that starts with an underscore stays in its file.

## Rules that hold, and what enforces each

| Rule | Enforced by | Tested by |
|---|---|---|
| Nothing is submitted without your approval of this posting, these questions, these answers and this résumé | `Store.claim` compares a fingerprint of all four. It is the only source of the `Permit` that `form.press_submit` needs | `test_the_only_way_to_submitting_is_an_approval_that_holds`, `test_changed_resume_or_answers_void_the_approval` |
| Submit is pressed once per approval | A permit can be spent once, and `approved → submitting` is one atomic step | `test_a_permit_works_once`, `test_two_workers_press_once` |
| What may have been sent is never sent again by itself | After the press, a job can only become submitted, yours or check. Only you can start it over, and it keeps saying that it may have been sent | `test_crash_at_each_step`, `test_a_job_that_may_have_been_sent_keeps_saying_so` |
| No answer is stored on a site before you approve | Forms are read behind `Guard`, which treats every request it does not know as a write. What is typed into a search box does go out, as a read | `test_no_write_gets_past_the_guard` |
| A question is answered only when it is certain | The rules in `answers.py` match a whole question or know every word in it. Otherwise it stays blank and you are asked | `test_question`, for every question in `questions.yaml` |
| Consent is yours | A tick box, or anything that says "I agree", is never filled in from the profile, and an answer saved for one company is not used for another. Only an entry you wrote in `answers.yaml` can do that | `test_agreeing_with_one_company_is_not_agreeing_with_the_next` |
| What you typed is never replaced | `plan.resolve` keeps it, or leaves the question blank and shows what you had written. When the question itself is gone, `plan.without_question` keeps the text on the job's page | `test_what_you_typed_is_not_swapped_for_another_spelling_from_the_profile`, `test_your_words_stay_yours_however_often_the_form_is_read` |
| Trouble with a site is not the job's fault | `Unreachable` leaves the job, and an approval, where they were for a day | `test_no_connection_costs_no_job_and_no_approval` |
| Only you can open the review page | It answers only to this computer's own names, with the key from the terminal | `test_the_page_opens_only_with_the_key`, `test_other_host_names_are_refused` |
| Going back to an older copy of the job list sends nothing again | `Store.back_up` takes the approvals out of the copy | `test_going_back_to_a_copy_sends_nothing_again` |
| One applybot per folder | `cli.only_copy` holds a lock that ends with the program | `test_only_one_copy_runs_on_a_folder` |
| The log can be shown to others | `log.trouble` takes the kind of an error and the places in the code, never its text | `test_nothing_about_you_or_the_employer_is_ever_in_the_log` |

`tests/test_rules.py` reads the source code and fails when another module starts using what leads to a submit. If you need to change that test, stop and think.

## The states of a job

```mermaid
stateDiagram-v2
    [*] --> new: found or pasted
    [*] --> yours: a site applybot can't fill in
    new --> questions: read, something is missing
    new --> ready: read, complete
    new --> yours: the employer wants no automation
    new --> failed: could not be read
    yours --> new: its board was found after all
    questions --> ready: you answered
    questions --> new: you changed your profile
    ready --> new: you changed your profile
    questions --> failed: the posting was taken down
    ready --> failed: the posting was taken down
    questions --> approved: you answered and approved
    ready --> approved: you approved
    approved --> submitting: Store.claim
    approved --> new: the form or the résumé changed
    approved --> questions: an answer brought up another question
    approved --> yours: a CAPTCHA, a file of yours, or a box that would not take the answer
    approved --> failed: something broke before the press
    submitting --> submitted: the site confirmed
    submitting --> check: no clear answer
    submitting --> yours: the site wants you
    yours --> submitted: you sent it by hand
    check --> submitted: you found out that it arrived
    check --> new: you found out that it did not
    failed --> new: you try again
    new --> skipped: you skip it
    skipped --> new: you bring it back
```

A job can be skipped from almost anywhere, comes back to where its answers stand, and can be marked as submitted by you. `FROM` in `store.py` is the full list, and `Store.move` refuses everything else. A test checks that this picture shows nothing that `FROM` does not allow.

**The note of a job is for people.** Code looks for four texts in it, each defined in one place: `BY_HAND` and `MAYBE_SENT` in `store.py`, `LATER` in `finder.py`, `SAID_SO` in `web.py`. It also takes the words "browser window" as a sign that a window with the filled-in form is open. Don't add a fifth. Whether a failure was the site's doing is a column, `site_failed`: four in the last five forms, and the page says that the site may have changed.

## Adding things

**An answer rule.** See [CONTRIBUTING.md](../CONTRIBUTING.md). The question goes into the tests first, together with look-alikes that must stay blank. Wording that only you need belongs in your own `answers.yaml`.

**A setting.** Add it with its usual value and a comment to `templates/settings.yaml`. `config.py` then expects the same kind of value, and fills it in for people whose file does not have it. If it changes which jobs fit, add it to `FILTERS` in `finder.py`, so that the boards are read again when somebody changes it.

**An application site.** First make sure an applicant may use it without an account, and that its form can be rehearsed. Then:

1. `links.py`: recognize its links, and say whether applybot may press Submit (`AUTO`) or leaves that to the person (`ASSISTED`, for sites with a CAPTCHA).
2. `finder.py`: read its public job list, if it has one (`READ`, `board_url`, `company_name`). Name it under `watch` in `templates/settings.yaml`, in `BOARDS` in `config.py` and in `search_trouble` in `cli.py`.
3. `postings.py`: `read` fetches the text of one posting.
4. `guard.py`: which of its requests are plain reads. Leave out what you are not sure about.
5. `scan.js` and `form.py`: only what its pages do that no other page does. Describe the feature, not the site, because employers put the same forms inside their own pages.
6. Rehearse at least ten real postings of different companies, and compare what was caught with what was approved.

**A column.** Add a step at the end of `STEPS` in `store.py`. Never change an earlier one. The file is copied before it is upgraded.

## Decided against

- **A server, queue or background service.** One person sends a few applications a day, one at a time. With 5,000 jobs the list takes about 50 ms to build, and an open page asks for it every 4 seconds.
- **A plugin system or a class per site.** Three sites share one reader. A table of site facts is worth having when the fourth one comes.
- **Scoring jobs or skipping them automatically.** Applybot misses about one sentence in ten about who can apply, and sometimes picks a wrong one. That is good enough to quote and not good enough to hide a job.
- **Filling in Workday and similar sites.** They need an account per employer. They are listed for you to do by hand.
- **Retrying a submit that got no clear answer.** Only you can find out whether it arrived.
- **An AI service.** Nothing is sent to one, and no answer is generated.
- **Reporting errors to the author.** The log stays on your computer.
