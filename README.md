# Applybot

Applybot finds internship postings, opens the real application form, and fills it in from your profile. You check the answers on a page on your own computer. It submits only what you approve.

- **No application is sent without your approval.** You approve one exact set of answers and one résumé file. If the form, an answer or the file changes afterwards, it comes back to you.
- **It doesn't guess.** Answers come from the facts and answers you gave it. Anything else is a question for you. Boxes that ask for your consent are always left to you.
- **It never presses Submit twice.** If the site shows no confirmation, the job goes to "Check these" for you to look into.
- **It doesn't solve or avoid CAPTCHAs**, and it doesn't hide that it is automated.

| Application site | What applybot does |
|---|---|
| Greenhouse, Ashby | Fills the form, and submits it once you approve |
| Lever | Fills the form after you approve, then leaves the window open. You solve the CAPTCHA and submit |
| Workday and everything else | Lists the job so you can apply by hand |

## Before you use it

- **You are responsible for what goes out under your name.** Read every answer before you approve it. Software has bugs, and this is a young project.
- **Some employers screen for automated applications** and may reject them.
- **Some sites' terms restrict automated use.** Check the terms of the sites you apply through and decide for yourself.
- **More is not better.** A few careful applications beat many quick ones, and some companies limit how many roles you can apply to. The daily limits are there for that reason.

## Install

You need [Google Chrome](https://www.google.com/chrome/) and about ten minutes.

**1. Install uv**, which also takes care of Python.

On macOS or Linux, in a terminal:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Close the terminal and open a new one, so that it finds `uv`.

**2. Get applybot.**

```bash
git clone https://github.com/charles0w/ceos-jobs
cd ceos-jobs
uv sync
```

No git? Choose **Code**, then **Download ZIP** on the GitHub page, unzip it, and `cd` into the folder instead. Run every command below from this folder.

**3. Set up your profile.**

```bash
uv run applybot init
```

It asks for the facts most forms want, such as your name, school and work eligibility, and saves them in a private folder. Press Enter to skip a question.

**4. Check it.**

```bash
uv run applybot check
```

It lists anything missing or mistyped, and tests that the browser starts. Repeat until it says `Ready to run.`

**No Chrome?** Run `uv run playwright install chromium`, then set `browser_channel: ""` in `settings.yaml`. On Linux, add `--with-deps` to that command if the browser does not start.

## Practice first

This fills in a real form and presses the real button, but catches the application on your computer, so the employer never gets it:

```bash
uv run applybot rehearse "link to a Greenhouse or Ashby job"
```

To find such a link, run `uv run applybot find`. The jobs marked `*` are on a site applybot can fill in. If there are none this week, raise `max_age_days` in `settings.yaml` for a moment.

Keep the quotes around the link. It prints each answer and marks the questions you would still have to answer. It does not touch your job list.

Some things still reach the site. Opening the form is an ordinary visit to the page. A box that suggests places or schools while you type sends what is typed into it, such as your city, to get the suggestions.

## Use it

```bash
uv run applybot run
```

Open http://127.0.0.1:8765 and leave the terminal open. Applybot looks for jobs and reads their forms. For each one you answer what it could not, then approve or skip. Above the questions it quotes sentences from the posting about who can apply, such as a graduation date or visa rules. It can miss some, so read the whole posting. Applybot never skips or ranks a job by them. When you approve, a browser window opens and fills in the form. Don't type in that window unless applybot asks you to finish there. Press Ctrl+C in the terminal to stop.

| Command | What it does |
|---|---|
| `uv run applybot init` | Create your private folder. Never overwrites a file |
| `uv run applybot init --from <folder>` | The same, copying settings files you already have |
| `uv run applybot check` | Say what is missing from your setup |
| `uv run applybot find` | List matching jobs from the shared list and `watch` without queueing them. `*` marks the ones applybot can fill in |
| `uv run applybot add "<link>" ...` | Queue jobs you found yourself. You can also paste links on the page |
| `uv run applybot rehearse "<link>"` | The same practice run as above |
| `uv run applybot run` | Find, fill, and submit what you approve |

## Settings

Your private folder is `.ceos-jobs` in your home folder. It starts with a dot, so your file browser may hide it. To open a file in it:

| System | Command |
|---|---|
| macOS | `open -e ~/.ceos-jobs/profile.yaml` |
| Windows (PowerShell) | `notepad $HOME\.ceos-jobs\profile.yaml` |
| Linux | `xdg-open ~/.ceos-jobs/profile.yaml` |

| File | What it holds |
|---|---|
| `profile.yaml` | Your facts, and where your résumé is. You can list several résumés for different job titles |
| `answers.yaml` | Your own answers to extra questions, for one company or all. Three common ones are ready to fill in: pay, relatives and non-competes |
| `settings.yaml` | Which jobs to look for, companies to watch, daily limits |

Each file explains its entries. Start lines with spaces, not tabs. Restart applybot after a change. Applications that still wait for you are then filled in again from the new profile. What you typed for them stays.

Jobs come from two places:

- The [Simplify internship list](https://github.com/SimplifyJobs/Summer2027-Internships), checked every 10 minutes. It covers every kind of site, but usually lists a job a few hours after the employer posts it.
- The Greenhouse, Ashby and Lever boards of every company that list links to, about 1,100, each checked directly every 15 minutes. This finds their new jobs within minutes. Set `watch_feed_boards: false` in `settings.yaml` to turn it off.

A company the list does not know can go under `watch` in `settings.yaml`.

To keep your private folder somewhere else, set the `APPLYBOT_HOME` environment variable to that folder.

## Your data

**What is stored.** Everything is in your private folder, unencrypted: the three files above, your job list with every answer and the text of the postings it read (`applybot.db`), screenshots of filled forms (`screenshots`), and the browser window's own data (`browser`). Delete the folder to delete it all.

**What leaves your computer.**

- To find jobs, applybot reads public lists from GitHub, Greenhouse, Ashby and Lever. Those requests carry nothing about you beyond what any visit does.
- To show you the text of a posting, it asks the same public list for it once each time it reads the form.
- To make a preview, it opens the real form in a hidden browser and types in your answers. It does not submit, attach your résumé, or let the page save what is typed. A box that suggests places or schools still sends what is typed into it, such as your city, to get the suggestions.
- After you approve, your answers and résumé go to the site you are applying on. Some sites, such as Ashby, save each answer as it is typed, before the button is pressed.

There is no account, no tracking and no AI service, and nothing is sent to the author. The review page only answers to your own computer.

This repo is public. Never put your details in it, and don't post your private folder or a `rehearse --json` report in an issue.

## If something goes wrong

| What you see | What to do |
|---|---|
| `command not found: uv` | Open a new terminal. If that doesn't help, install uv again |
| `Fix these first:` | Each line names the file and what to change |
| `the browser 'chrome' is not installed` | Install Chrome, or see "No Chrome?" above |
| `Port 8765 is in use` | Applybot may already be running in another terminal. Otherwise change `port` in `settings.yaml` |
| `could not reach ...` | Check your internet connection. A school or work network may block the site |
| No jobs appear | Try `uv run applybot find`. If it lists nothing, loosen `term`, `categories` or `max_age_days` |
| A job lands in "Finish by hand" or "Check these" | The note on it says why. Look for a confirmation email before you apply again |

Found a bug? [Open an issue](https://github.com/charles0w/ceos-jobs/issues) with the command, the message and your system, without personal details.

To update, run `git pull` and `uv sync`. To uninstall, delete this folder and your private folder.

## For developers

| File | Role |
|---|---|
| `applybot/answers.py` | Question to answer, or to "ask me" |
| `applybot/scan.js`, `form.py` | Read, fill, verify and submit a form |
| `applybot/worker.py` | The approval gate and daily limits |
| `applybot/rehearse.py` | The guard that catches the application during a rehearsal |
| `applybot/finder.py`, `filters.py`, `names.py`, `links.py`, `net.py` | Feed, company boards, pasted links |
| `applybot/postings.py` | The text of a posting, and its sentences about who can apply |
| `applybot/web.py` | Review page, reachable from this computer only |
| `applybot/config.py`, `ask.py`, `cli.py` | Settings, first-time questions, commands |

See [CONTRIBUTING.md](CONTRIBUTING.md) to run the tests. `docs/`, `db/`, `integration/` and `scripts/` hold [design notes](docs/README.md) for a larger project of the author's. Applybot does not use them.

[MIT license](LICENSE). Not affiliated with any site or company named here.
