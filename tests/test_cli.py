"""What a new person runs into: setup, typing mistakes, and a computer that is not ready."""
import http.client
import io
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from applybot import ask, cli, config, finder
from applybot.worker import Worker

from conftest import PROFILE


@pytest.fixture
def run(monkeypatch, capsys):
    """Run a command. A traceback fails the test, because the error would escape."""
    monkeypatch.setenv("APPLYBOT_HEADLESS", "1")
    monkeypatch.setattr(cli, "browser_version", lambda settings: "chrome 1")

    def _run(*args):
        code = cli.main([str(a) for a in args])
        out, err = capsys.readouterr()
        return code, out + err
    return _run


def write(name, text):
    (config.home() / name).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


def edit_profile(**sections):
    write("profile.yaml", yaml.safe_dump({**PROFILE, **sections}))


# -- first steps ----------------------------------------------------------------
def test_first_steps_in_order(run, tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "my home"))
    code, said = run("check")
    assert code == 1 and "init" in said
    code, said = run("init")
    assert code == 0 and "profile.yaml" in said and "check" in said
    code, said = run("check")
    assert code == 1 and "identity.first_name is empty" in said and "resume.pdf" in said
    write("resume.pdf", "%PDF-1.4")
    edit_profile()
    assert run("check") == (0, run("check")[1]) and "Ready to run." in run("check")[1]


def test_versions_come_first_even_when_the_setup_is_wrong(run, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / ".ceos-jobs"))
    code, said = run("check")
    first, log = said.splitlines()[:2]
    assert code == 1 and re.match(r"applybot \d+\.\d+\.\d+( \([\w-]+\))?, Python 3\.\d+\.\d+, Playwright \d+\.", first)
    assert log.endswith(os.path.join("~", ".ceos-jobs", "applybot.log")) and str(tmp_path) not in log
    with pytest.raises(SystemExit) as done:
        run("--version")
    assert not done.value.code


def test_init_never_overwrites(run, cfg):
    before = (cfg.home / "profile.yaml").read_bytes()
    code, said = run("init")
    assert code == 0 and "nothing changed" in said and (cfg.home / "profile.yaml").read_bytes() == before


def test_init_from_a_folder(run, tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "home"))
    code, said = run("init", "--from", tmp_path / "nowhere")
    assert code == 1 and "Nothing was created" in said and not (tmp_path / "home").exists()
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/profile.yaml").write_text("identity: {first_name: Sam}\n")
    assert run("init", "--from", tmp_path / "mine")[0] == 0
    assert config.load().profile["identity"]["first_name"] == "Sam"


def test_home_that_is_a_file_or_an_empty_setting(run, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "file"))
    code, said = run("init")
    assert code == 1 and "not a folder" in said
    monkeypatch.setenv("APPLYBOT_HOME", "")  # must not mean "the current folder", which may be a public repo
    assert config.home() == Path("~/.ceos-jobs").expanduser()


# -- values stay as typed --------------------------------------------------------
def test_values_stay_as_typed(run, cfg):
    write("profile.yaml", """
identity:
  first_name: Sam
  last_name: Null
  email: sam@example.com
  phone: +14155550134
  zip: 02134
  state_code: ON
education:
  gpa: 3.80
  graduation: 2028-05-15
  graduation_year: 2028
resumes: [resume.pdf]
""")
    profile = config.load().profile
    assert profile["identity"] == dict(first_name="Sam", last_name="Null", email="sam@example.com", phone="+14155550134",
                                       zip="02134", state_code="ON")
    assert profile["education"] == dict(gpa="3.80", graduation="2028-05-15", graduation_year="2028")
    assert run("check")[0] == 0


def test_yes_and_no(cfg):
    write("profile.yaml", 'work:\n  us_authorized: "yes"\n  us_citizen: no\n  needs_sponsorship: "No"\n  over_18:\n')
    assert config.load().profile["work"] == dict(us_authorized=True, us_citizen=False, needs_sponsorship=False, over_18=None)


# -- mistakes in the files -------------------------------------------------------
@pytest.mark.parametrize("name, text, hint", [
    ("profile.yaml", "identity:\n\tfirst_name: Sam\n", "line 2: the line starts with a tab"),
    ("profile.yaml", "identity:\n  first_name:Sam\n  email: x\n", "line "),
    ("profile.yaml", "identity:\n  first_name: Sam\n last_name: Lee\n", "line 3"),
    ("profile.yaml", 'resumes:\n  - path: "C:\\Users\\sam\\resume.pdf"\n', "single quotes"),
    ("profile.yaml", b"identity:\n  first_name: Ren\xe9\n", "save it as UTF-8"),
    ("profile.yaml", "just some words\n", "expected lines like"),
    ("profile.yaml", "- a\n- b\n", "expected lines like"),
    ("profile.yaml", "identity: Sam\n", "`identity:` must be on its own line"),
    ("profile.yaml", "identity:\n  first_name: No\n", "Put it in quotes"),
    ("profile.yaml", "identity:\n  first_name: [Sam]\n", "single value"),
    ("profile.yaml", "identity:\n  first_name:\n    last_name: Lee\n", "spaces at the start"),
    ("profile.yaml", "identity:\n  first_name: “Sam”\n", "curly quotes"),
    ("profile.yaml", "work:\n  us_citizen: green card\n", "must be true or false"),
    ("profile.yaml", "work:\n  needs_sponsorship: [true]\n", "must be true or false"),
    ("profile.yaml", "how_heard:\n  - Other: a friend\n", "how_heard has a colon in it"),
    ("profile.yaml", "how_heard:\n  Other: a friend\n", "how_heard has a colon in it"),
    ("profile.yaml", "past_employers:\n  - Initech Capital: 2025\n", "past_employers has a colon in it"),
    ("profile.yaml", "past_employers: [Yes]\n", "Put it in quotes"),
    ("profile.yaml", "education:\n  major:\n    - Computer Science: AI track\n", "education.major has a colon in it"),
    ("profile.yaml", "education:\n  degree: [[Bachelor's]]\n", "education.degree"),
    ("profile.yaml", 'identity:\n  first_name: "Sma\\u001b[D"\n', "first_name has a character you can't see"),
    ("answers.yaml", '- match: why\n  answer: "a\\u0000b"\n', "answer has a character you can't see"),
    ("answers.yaml", "- match: why\n  answer:\n    - Because: I like it\n", "has a colon in it"),
    ("profile.yaml", "resumes:\n  - match: quant\n", "path: resume.pdf"),
    ("profile.yaml", "resumes:\n  - path: a.pdf\n    match: '('\n", "not a valid search pattern"),
    ("answers.yaml", "- match: why\n", "needs both"),
    ("answers.yaml", "- answer: Yes\n", "needs both"),
    ("answers.yaml", "why us: because\n", "needs both"),
    ("answers.yaml", "- match: '*why'\n  answer: x\n", "not a valid search pattern"),
    ("answers.yaml", "some text", "needs both"),
    ("settings.yaml", "- a\n", "expected lines like"),
    ("settings.yaml", "port: abc\n", "port must be a number"),
    ("settings.yaml", "port: 80\n", "port must be"),
    ("settings.yaml", "port: yes\n", "port must be a number"),
    ("settings.yaml", "max_submitted_per_day: nan\n", "must be a number"),
    ("settings.yaml", "max_submitted_per_day: -1\n", "must be a number"),
    ("settings.yaml", "watch_minutes: 0\n", "5 or more"),
    ("settings.yaml", "title_exclude: '('\n", "not a valid search pattern"),
    ("settings.yaml", "us_only: maybe\n", "true or false"),
    ("settings.yaml", "term:\n", "term is empty"),
    ("settings.yaml", "watch:\n  workday: [intel]\n", "can only check"),
    ("settings.yaml", "watch: stripe\n", "needs company names"),
    ("settings.yaml", "watch:\n  ashby: ['replit, notion']\n", "use the company's name"),
    ("settings.yaml", "watch:\n  greenhouse: ['https://stripe.com/jobs']\n", "use the company's name"),
    ("settings.yaml", "watch:\n  greenhouse: ['https://jobs.ashbyhq.com/replit']\n", "use the company's name"),
    ("settings.yaml", "already_applied: [https://jobs.ashbyhq.com/replit]\n", "already_applied"),
])
def test_mistakes_are_explained(run, cfg, name, text, hint):
    write(name, text)
    for command in ("check", "find", "run"):
        code, said = run(command)
        assert code == 1 and hint in said and name in said, said


def test_forgiving_where_the_meaning_is_clear(cfg):
    write("profile.yaml", "identity:\npast_employers: Initech\nhow_heard: Other\nresumes: resume.pdf\n")
    write("answers.yaml", "match: relatives\nanswer: No\n")
    write("settings.yaml", b"\xef\xbb\xbfport: '9000'\nskip_companies: 3M\nmax_age_days: 0.5\nterm: 2027\nwatch:\n  greenhouse: abc\n  lever:\n")
    cfg = config.load()
    assert cfg.profile["past_employers"] == ["Initech"] and cfg.profile["resumes"] == [{"path": "resume.pdf"}]
    assert cfg.answers == [{"match": "relatives", "answer": False}]
    s = cfg.settings
    assert (s["port"], s["skip_companies"], s["max_age_days"], s["term"]) == (9000, ["3M"], 0.5, "2027")
    assert s["watch"] == {"greenhouse": ["abc"], "lever": []}


def test_a_dash_with_nothing_after_it_is_blank(cfg):
    write("profile.yaml", "education:\n  major:\n    -\n    - Physics\npast_employers:\n  -\nhow_heard:\n  -\n")
    write("answers.yaml", "- match: hobbies\n  answer:\n    -\n    - Chess\n")
    cfg = config.load()
    assert cfg.profile["education"]["major"] == ["Physics"] and cfg.answers[0]["answer"] == ["Chess"]
    assert cfg.profile["past_employers"] == cfg.profile["how_heard"] == []


def test_line_breaks_in_an_answer_are_fine(cfg):
    write("answers.yaml", "- match: why\n  answer: |\n    First.\n\n    Second.\n")
    assert config.load().answers[0]["answer"] == "First.\n\nSecond.\n"


def test_search_words_are_matched_to_the_feeds_own(run, cfg):
    write("settings.yaml", "term: autumn  2027\ncategories: [software, ai/ml/data]\ndegree: masters\nbrowser_channel: Chrome\n")
    s = config.load().settings
    assert (s["term"], s["categories"], s["degree"]) == ("Fall 2027", ["Software", "AI/ML/Data"], "Master's")
    assert s["browser_channel"] == "chrome"
    assert "feed" not in run("check")[1]


@pytest.mark.parametrize("text, hint", [
    ("term: Sumer 2027\n", "like Summer 2027"),
    ("term: 2027\n", "like Summer 2027"),
    ("categories: [Sofware]\n", "no categories 'Sofware'"),
    ("categories: []\n", "categories is empty"),
    ("categories: Software, Sofware\n", "no categories 'Sofware'"),
    ("categories:\n", "categories is empty"),
])
def test_search_words_the_feed_does_not_have(run, cfg, text, hint):
    write("settings.yaml", text)
    code, said = run("check")
    assert code == 0 and hint in said, said


@pytest.mark.parametrize("text", ["", "# nothing here\n", "\n\n"])
def test_empty_files(run, cfg, text):
    for name in config.FILES:
        write(name, text)
    code, said = run("check")
    assert code == 1 and "identity.first_name is empty" in said and "no résumé" in said


@pytest.mark.parametrize("sections, hint", [
    (dict(identity={**PROFILE["identity"], "email": "sam at example"}), "email address"),
    (dict(identity={**PROFILE["identity"], "phone": "555"}), "phone number"),
    (dict(work=dict(us_citizen=True, needs_sponsorship=True)), "One of those answers is wrong"),
    (dict(resumes=[{"path": "resme.pdf"}]), "that folder has empty.pdf, resume.pdf"),
    (dict(resumes=[{"path": "resume.pages"}]), "Save it as a PDF"),
    (dict(resumes=[{"path": "empty.pdf"}]), "empty file"),
    (dict(resumes=[{"path": "."}]), "not found"),
])
def test_doubtful_answers_stop_the_run(run, cfg, monkeypatch, sections, hint):
    monkeypatch.setattr(cli, "taken", lambda port: False)  # your own applybot may be running next to the tests
    write("resume.pages", "x")
    write("empty.pdf", "")
    edit_profile(**sections)
    code, said = run("run")
    assert code == 1 and hint in said, said


def test_resume_path_with_spaces_and_home(run, cfg, monkeypatch, tmp_path):
    (tmp_path / "My Files").mkdir()
    (tmp_path / "My Files/Sam Lee.pdf").write_text("%PDF-1.4")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    edit_profile(resumes=[{"path": "~/My Files/Sam Lee.pdf"}])
    assert run("check")[0] == 0
    assert config.load().resume_for("Intern") == tmp_path / "My Files/Sam Lee.pdf"


def test_typos_are_pointed_out(run, cfg):
    edit_profile(identity={**PROFILE["identity"], "linkdin": "x"})
    write("settings.yaml", "max_submited_per_day: 1\ncategories: [softwear]\n")
    code, said = run("check")
    assert code == 0 and "Did you mean linkedin?" in said and "Did you mean max_submitted_per_day?" in said
    assert "no categories 'softwear'" in said


@pytest.mark.parametrize("work, asked", [
    (dict(us_authorized=True, us_citizen=True, needs_sponsorship=False, over_18=True), set()),
    (dict(us_authorized=True, us_citizen=False, needs_sponsorship=False, over_18=True), {"permanent_resident", "us_person"}),
    (dict(us_authorized=True, us_citizen=False, needs_sponsorship=True), {"permanent_resident", "us_person", "needs_sponsorship_now", "over_18"}),
])
def test_what_follows_from_your_answers_is_not_called_blank(cfg, work, asked):
    edit_profile(work=work)
    note = next(n for n in config.notes(config.load()) if "blank" in n)
    assert set(re.findall(r"work\.(\w+)", note)) == asked


def test_template_has_no_notes_of_its_own(run, cfg):
    write("settings.yaml", (config.TEMPLATES / "settings.yaml").read_bytes())
    code, said = run("check")
    assert code == 0 and "ignored" not in said and "the job feed has no" not in said


# -- the computer ----------------------------------------------------------------
def browser_trouble(channel):
    with pytest.raises(cli.Stop) as stopped:
        cli.browser_version({"browser_path": "", "browser_channel": channel})
    return str(stopped.value)


def test_missing_browser_is_explained(cfg):
    assert "Install Google Chrome" in browser_trouble("chrome-canary")
    said = browser_trouble("crome")
    assert "not a browser I know" in said and "Install Google" not in said
    assert re.fullmatch(r"\w+ \d+(\.\d+)+", cli.browser_version(cfg.settings))


def test_an_installed_browser_keeps_its_sandbox():
    assert config.browser_options({"browser_path": "", "browser_channel": "chrome"}) == dict(channel="chrome", chromium_sandbox=True)
    assert config.browser_options({"browser_path": "/x", "browser_channel": "chrome"}) == dict(executable_path="/x")
    assert config.browser_options({"browser_path": "", "browser_channel": ""}) == {}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="only root is refused a sandbox everywhere")
def test_no_sandbox_is_explained(cfg, monkeypatch):
    options = dict(config.browser_options(cfg.settings), chromium_sandbox=True)
    monkeypatch.setattr(config, "browser_options", lambda settings: options)
    assert "not as root" in browser_trouble("chrome")


@pytest.mark.skipif(not os.environ.get("APPLYBOT_TEST_CHANNEL"), reason="needs an installed browser")
def test_the_installed_browser_really_starts_with_its_sandbox(cfg, store):
    """The first run on a new computer: `check`, then the hidden and the visible browser."""
    cfg.settings.update(browser_path="", browser_channel=os.environ["APPLYBOT_TEST_CHANNEL"])
    print(cli.browser_version(cfg.settings))
    with Worker(cfg, store, headless=True) as worker:
        worker._reading_page()
        page = worker._submitting_page()
        page.goto("chrome://version")
        assert "--no-sandbox" not in page.locator("#command_line").inner_text()


def test_missing_playwright_browser_says_how_to_get_it(monkeypatch, tmp_path):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    assert "playwright install chromium" in browser_trouble("")


def test_browser_path_that_does_not_exist(run, cfg):
    write("settings.yaml", "browser_path: /nope/chrome\n")
    code, said = run("check")
    assert code == 1 and "browser_path not found" in said


def test_port_in_use(run, cfg):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        write("settings.yaml", f"port: {busy.getsockname()[1]}\n")
        code, said = run("run")
    assert code == 1 and "in use" in said and "settings.yaml" in said


def test_no_screen(run, cfg, monkeypatch):
    for name in ("APPLYBOT_HEADLESS", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    code, said = run("check")
    assert code == 1 and "no screen" in said


@pytest.mark.parametrize("error, hint", [
    (urllib.error.URLError("[Errno 8] nodename nor servname provided"), "Are you online?"),
    (TimeoutError("timed out"), "Are you online?"),
    (urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED]"), "Install Certificates"),
    (urllib.error.HTTPError("u", 404, "x", {}, io.BytesIO()), "404"),
    (http.client.IncompleteRead(b"[", 4991), "stopped halfway"),
    (http.client.BadStatusLine("x"), "stopped halfway"),
    (ConnectionResetError("reset"), "Are you online?"),
    (json.JSONDecodeError("Expecting value", "<html>", 0), "can't read"),
])
def test_no_internet(run, cfg, monkeypatch, error, hint):
    def fetch(*_, **__):
        raise error
    monkeypatch.setattr(finder, "fetch", fetch)
    code, said = run("find")
    assert code == 1 and hint in said


@pytest.mark.parametrize("error, hint", [
    (http.client.IncompleteRead(b"[", 4991), "stopped halfway"),
    (json.JSONDecodeError("Expecting value", "<html>", 0), "can't read"),
    (TimeoutError("timed out"), "Are you online?"),
    (urllib.error.URLError("[Errno 8] nodename nor servname provided"), "Are you online?"),
])
def test_trouble_while_adding_a_link(run, cfg, monkeypatch, error, hint):
    def add_link(*_):
        raise error
    monkeypatch.setattr(finder, "add_link", add_link)
    for command in ("add", "rehearse"):
        code, said = run(command, "https://job-boards.greenhouse.io/acme/jobs/123")
        assert code == 1 and hint in said, said


def test_download_that_stops_halfway(run, cfg, site):
    """The real thing: the server promises 5000 bytes and hangs up after 9."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        def serve():
            conn, _ = server.accept()
            with conn:
                conn.recv(9999)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\n[{\"a\": 1,")
        threading.Thread(target=serve, daemon=True).start()
        write("settings.yaml", f"feed_url: http://127.0.0.1:{server.getsockname()[1]}/feed.json\n")
        code, said = run("find")
    assert code == 1 and "The job feed: " in said, said


def test_the_feed_is_not_blamed_for_an_empty_setting(run, cfg, monkeypatch):
    monkeypatch.setattr(finder, "fetch", lambda *_: ([], None))
    write("settings.yaml", "categories: []\n")
    code, said = run("find")
    assert code == 0 and "0 matching jobs" in said, said


def test_one_bad_link_does_not_stop_the_others(run, cfg):
    code, said = run("add", "hello", "https://jobs.ashbyhq.com/replit", "https://example.com/careers/1")
    assert code == 1 and "not a web link" in said and "watch" in said and "example.com/careers/1: added" in said
    assert "Apply by hand" in said and "can't fill in" in said


def test_rehearse_checks_the_link_and_the_report_folder_first(run, cfg, tmp_path):
    assert "not a web link" in run("rehearse", "hello")[1]
    code, said = run("rehearse", "https://example.com/1", "--json", tmp_path / "no/report.json")
    assert code == 1 and "does not exist" in said


@pytest.mark.parametrize("change, hint, unwanted", [
    (dict(result="check", note="Check your email.", would_send=[{}]), "It worked", "Check your email"),
    (dict(result="submitted", note="", would_send=[{}]), "It worked", "None"),
    (dict(result="failed", note="No choices appeared.", would_send=[]), "did not get as far as submitting. No choices appeared.", "It worked"),
    (dict(prepared="yours", note="This site is not supported yet.", would_send=[]), "not supported yet", "It worked"),
    (dict(result="yours", note="Not submitted: 'GPA' did not keep the answer '4'. Fix it and submit in the browser window, "
                               "then mark it submitted here.", would_send=[]), "did not keep the answer '4'.", "window"),
    (dict(result="new", note="The form changed after you approved. Please review again.", would_send=[]),
     "asks something more", "approved"),
    (dict(result="submitted", note="", would_send=[]), "no application was seen", "It worked"),
])
def test_rehearsal_result_is_in_plain_words(run, cfg, monkeypatch, tmp_path, change, hint, unwanted):
    from applybot import rehearse
    row = dict(kind="checkboxes", required=True, source="sample")
    report = dict(company="Acme", title="Intern",
                  answers=[dict(row, label="Languages", value=["Python", "Go"]), dict(row, label="Why?", value=None)], **change)
    report.setdefault("prepared", "questions")
    monkeypatch.setattr(rehearse, "run", lambda *_: report)
    code, said = run("rehearse", "https://example.com/1", "--json", tmp_path / "r.json")
    assert code == 0 and hint in said and unwanted not in said
    assert "Languages: Python, Go [sample" in said and "Why?: (blank)" in said and "No application was sent." in said
    assert "Nothing was sent" not in said
    assert (tmp_path / "r.json").exists() and (os.name == "nt" or (tmp_path / "r.json").stat().st_mode & 0o77 == 0)


def test_rehearsal_on_a_site_you_submit_yourself(run, cfg, monkeypatch):
    from applybot import rehearse
    monkeypatch.setattr(rehearse, "run", lambda *_: dict(
        company="Acme", title="Intern", prepared="ready", result="yours", would_send=[], answers=[
            dict(label="Name them", kind="text", required=True, value=None, source="blank")],
        note="Filled in and waiting in the browser window. Solve the CAPTCHA, press submit, then mark it submitted here."))
    code, said = run("rehearse", "https://jobs.lever.co/acme/00000000-0000-0000-0000-000000000000")
    assert code == 0 and "you solve the CAPTCHA and submit" in said and "window" not in said and "mark it" not in said
    assert "Name them: (blank) [needs your answer]" in said


def test_rehearsal_of_a_form_that_wants_another_file(run, cfg, monkeypatch):
    from applybot import rehearse
    monkeypatch.setattr(rehearse, "run", lambda *_: dict(
        company="Acme", title="Intern", prepared="ready", result="yours", would_send=[], answers=[
            dict(label="Cover Letter. PDF only", kind="file", required=True, value=None, source="blank")],
        note="Filled in and waiting in the browser window. Add the file (Cover Letter. PDF only), press submit, then mark it submitted here."))
    code, said = run("rehearse", "https://boards.greenhouse.io/acme/jobs/1")
    assert code == 0 and "You add a file yourself (Cover Letter. PDF only), so the practice ends here." in said


def test_damaged_job_list(run, cfg):
    write("applybot.db", "this is not a database " * 50)
    code, said = run("add", "https://example.com/1")
    assert code == 1 and "applybot.db" in said


def test_company_names_a_windows_console_cannot_show(run, cfg, monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(finder, "fetch", lambda *a, **k: ([], None))
    monkeypatch.setattr(finder, "from_feed", lambda *a: [dict(company="株式会社", title="Intern", places=[], url="https://x.example/1", posted_at=1)])
    assert cli.main(["find"]) == 0
    out.seek(0)
    assert "???? | Intern" in out.read()


@pytest.mark.skipif(os.name == "nt", reason="sends a Unix signal")
def test_a_job_can_not_steer_the_terminal(cfg, capsys, monkeypatch):
    monkeypatch.setattr(finder, "fetch", lambda *a, **k: ([], None))
    monkeypatch.setattr(finder, "from_feed", lambda *a: [dict(company="Acme\x1b]0;x\x07", title="Intern\r", places=[], url="https://x.example/1", posted_at=1)])
    assert cli.main(["find"]) == 0
    assert capsys.readouterr().out.startswith("  Acme ]0;x | Intern | | https://x.example/1\n")


@pytest.mark.skipif(os.name == "nt", reason="sends a Unix signal")
def test_start_and_stop(cfg, site):
    """Really start it, load the page, press Ctrl+C the way a terminal does."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    write("settings.yaml", yaml.safe_dump({**cfg.settings, "port": port, "feed_url": site.base + "/feed.json"}))
    site.pages["feed.json"] = "[]"
    p = subprocess.Popen([sys.executable, "-m", "applybot.cli", "run"], text=True, start_new_session=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={**os.environ, "APPLYBOT_HEADLESS": "1", "PYTHONFAULTHANDLER": "1"})
    try:
        said = ""
        while "Ctrl+C" not in said:
            line = p.stdout.readline()
            assert line, said
            said += line
        assert cli.taken(port)
        time.sleep(1)
        os.killpg(p.pid, signal.SIGINT)
        try:
            said += p.communicate(timeout=20)[0]
        except subprocess.TimeoutExpired:  # seen once in a thousand starts. This makes it say where it hangs
            p.send_signal(signal.SIGABRT)
            pytest.fail(said + p.communicate(timeout=20)[0])
    finally:
        p.poll() is None and p.kill()
    assert p.returncode == 0 and "Traceback" not in said and "Stopped." in said, said
    key = re.search(rf"http://127\.0\.0\.1:{port}/\?key=(\S+)", said)[1]
    log = (cfg.home / "applybot.log").read_text(encoding="utf-8")
    assert " started: applybot " in log and " stopped: KeyboardInterrupt" in log and key not in log


@pytest.mark.skipif(os.name == "nt", reason="sends a Unix signal")
def test_stopping_does_not_wait_forever_for_a_browser_that_hangs(cfg, site):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        write("settings.yaml", yaml.safe_dump({**cfg.settings, "port": s.getsockname()[1], "feed_url": site.base + "/feed.json"}))
    p = subprocess.Popen([sys.executable, "-c", "from applybot import cli; cli.LEAVE = 1; cli.main(['run'])"], text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={**os.environ, "APPLYBOT_HEADLESS": "1"})
    helpers = []
    try:
        while "Ctrl+C" not in p.stdout.readline():
            assert p.poll() is None
        time.sleep(2)
        helpers = [int(pid) for pid in subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()]
        assert helpers
        [os.kill(pid, signal.SIGSTOP) for pid in helpers]
        p.send_signal(signal.SIGINT)
        assert p.wait(timeout=15) == 0
    finally:
        [os.kill(pid, signal.SIGKILL) for pid in helpers]
        p.kill()
    assert "Stopped." in p.stdout.read()


def test_the_page_opens_by_itself_with_a_key_that_works_once(cfg, store, monkeypatch, capsys):
    with socket.socket() as one, socket.socket() as two:
        one.bind(("127.0.0.1", 0)), two.bind(("127.0.0.1", 0))
        port, second = one.getsockname()[1], two.getsockname()[1]
    opened, cfg.settings["port"] = [], port
    cfg.settings.update(feed_url="", watch_feed_boards=False)  # the search goes on after the test, and must find nothing
    monkeypatch.delenv("APPLYBOT_HEADLESS", raising=False)
    monkeypatch.setattr(cli, "sys", SimpleNamespace(**{**vars(sys), "platform": "darwin"}))  # Playwright asks sys too
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    monkeypatch.setattr(cli, "look_once", lambda *_: threading.Event().wait())  # or its thread later looks for real
    monkeypatch.setattr(cli, "keep_working", lambda worker: (_ for _ in ()).throw(KeyboardInterrupt))
    for _ in range(2):  # the second time without a window
        with pytest.raises(KeyboardInterrupt):
            cli._run(cfg, store)
        monkeypatch.setenv("APPLYBOT_HEADLESS", "1")
        cfg.settings["port"] = second
    key = store.meta("page_token")
    assert len(opened) == 1 and key not in opened[0] and f"http://127.0.0.1:{port}/?key={key}" in capsys.readouterr().out

    def status():
        page = http.client.HTTPConnection("127.0.0.1", port)
        page.request("GET", opened[0].split(str(port))[1])
        return page.getresponse().status
    assert (status(), status()) == (302, 401)


def test_on_linux_no_key_is_in_a_command_that_other_accounts_can_see(cfg, store, monkeypatch, capsys):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        cfg.settings["port"] = s.getsockname()[1]
    opened = []
    monkeypatch.delenv("APPLYBOT_HEADLESS", raising=False)
    monkeypatch.setattr(cli, "sys", SimpleNamespace(**{**vars(sys), "platform": "linux"}))  # Playwright asks sys too
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    monkeypatch.setattr(cli, "look_once", lambda *_: threading.Event().wait())  # or its thread later looks for real
    monkeypatch.setattr(cli, "keep_working", lambda worker: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        cli._run(cfg, store)
    assert opened == [f"http://127.0.0.1:{cfg.settings['port']}/"]
    assert f"{opened[0]}?key={store.meta('page_token')}" in capsys.readouterr().out


# -- the questions init asks -----------------------------------------------------
def answers(**given):
    """Stand-in for typing: answers by key, Enter for the rest."""
    by_question = {question: given.get(key, "") for _, key, question, _ in ask.QUESTIONS}

    def _ask(prompt):
        question = re.sub(r"( \[yes/no\])?: $", "", prompt)
        return given.get("resume", "") if "résumé" in prompt else by_question[question]
    return _ask


def test_interview_writes_a_working_profile(run, tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "home"))
    resume = tmp_path / "Sam's résumé.pdf"
    resume.write_text("%PDF-1.4")
    text = ask.interview(answers(
        first_name="Sam", last_name="No", email="sam@example.com", phone="+1 415 555 0134", zip="02134", state_code="ON",
        us_authorized="Y", us_citizen="yes", needs_sponsorship="no", school='UC "Berkeley": EECS # 1',
        degree="Bachelor's Degree; Bachelor's", gpa="3.80", graduation="May 2028", resume=f'"{resume}"'), lambda _: None)
    config.init(profile=text)
    cfg = config.load()
    assert cfg.profile["identity"]["last_name"] == "No" and cfg.profile["identity"]["zip"] == "02134"
    assert cfg.profile["identity"]["linkedin"] is None and cfg.profile["identity"]["country"] == "United States"
    assert {k: v for k, v in cfg.profile["work"].items() if v is not None} == dict(
        us_authorized=True, us_citizen=True, needs_sponsorship=False)
    edu = cfg.profile["education"]
    assert edu["school"] == 'UC "Berkeley": EECS # 1' and edu["degree"] == ["Bachelor's Degree", "Bachelor's"]
    assert (edu["gpa"], edu["graduation"], edu["graduation_month"], edu["graduation_year"]) == ("3.80", ["May 2028"], "May", "2028")
    assert cfg.resume_for("Intern") == resume and config.problems(cfg) == []


@pytest.mark.parametrize("typed, month, year", [
    ("May 2028", "May", "2028"), ("dec. 2028", "December", "2028"), ("Sept 2028", "September", "2028"),
    ("Spring 2028", None, None), ("Class 2028", None, None), ("Ma 2028", None, None), ("2028", None, None),
])
def test_graduation_month_is_never_guessed(typed, month, year):
    edu = yaml.safe_load(ask.interview(answers(graduation=typed), lambda _: None))["education"]
    assert (edu["graduation"], edu["graduation_month"], edu["graduation_year"]) == ([typed], month, year)


@pytest.mark.parametrize("junk", ["Sma\x1b[D\x1b[D", "Ren\udce9"])
def test_names_with_stray_characters_are_asked_again(junk):
    typed, said = iter([junk, "Sam"]), []
    text = ask.interview(lambda p: next(typed) if "First name" in p else "", said.append)
    assert yaml.safe_load(text)["identity"]["first_name"] == "Sam" and "again" in " ".join(said)


@pytest.mark.skipif(os.name == "nt", reason="needs a Unix terminal")
def test_arrow_keys_edit_the_line(tmp_path):
    pty = pytest.importorskip("pty")
    pytest.importorskip("readline")
    ours, theirs = pty.openpty()
    pytest.importorskip("termios").tcsetwinsize(theirs, (24, 200))  # wide, so no question is wrapped
    p = subprocess.Popen([sys.executable, "-m", "applybot.cli", "init"], stdin=theirs, stdout=theirs, stderr=theirs,
                         env={**os.environ, "APPLYBOT_HOME": str(tmp_path / "home"), "TERM": "xterm"}, start_new_session=True)
    os.close(theirs)
    said = b""
    try:
        def until(text):
            nonlocal said
            while text not in said:
                assert select.select([ours], [], [], 20)[0], said
                said += os.read(ours, 9999)
            said = said.split(text, 1)[1]
        until(b"[Y/n]")
        os.write(ours, b"y\n")
        until(b"First name: ")
        os.write(ours, b"Sma\x1b[D\x1b[DX\n")
        for _ in range(len(ask.QUESTIONS)):
            until(b": ")
            os.write(ours, b"\n")
        while p.poll() is None and select.select([ours], [], [], 20)[0]:  # macOS keeps it waiting until all is read
            try:
                os.read(ours, 9999)
            except OSError:  # Linux says so when the other end is closed
                break
        assert p.wait(timeout=20) == 0
    finally:
        p.poll() is None and p.kill()
        os.close(ours)
    assert yaml.safe_load((tmp_path / "home/profile.yaml").read_text())["identity"]["first_name"] == "SXma"


def test_a_failed_write_leaves_nothing_behind(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "home"))
    with pytest.raises(UnicodeEncodeError):
        config.init(profile="first_name: Ren\udce9\n")
    assert list((tmp_path / "home").iterdir()) == []
    config.init(profile="identity: {first_name: Sam}\n")
    assert config.load().profile["identity"]["first_name"] == "Sam"
    assert sorted(p.name for p in (tmp_path / "home").iterdir()) == sorted(config.FILES)


def test_every_question_has_a_place_in_the_template():
    text = ask.fill({(section, key): "marker" for section, key, *_ in ask.QUESTIONS}, "x.pdf")
    profile = yaml.safe_load(text)
    assert all(profile[section][key] == "marker" for section, key, *_ in ask.QUESTIONS)
    assert profile["resumes"] == [{"path": "x.pdf"}]


def test_skipping_everything_leaves_the_template(tmp_path):
    template = yaml.safe_load((config.TEMPLATES / "profile.yaml").read_text(encoding="utf-8"))
    assert template["identity"]["country"] is None  # never assumed. The interview says what Enter means
    template["identity"]["country"] = "United States"
    assert yaml.safe_load(ask.interview(lambda _: "", lambda _: None)) == template


def test_unclear_yes_or_no_is_asked_again():
    typed = iter(["maybe", "yes"])
    text = ask.interview(lambda p: next(typed) if "citizen" in p or "Please type" in p else "", lambda _: None)
    assert yaml.safe_load(text)["work"]["us_citizen"] is True


@pytest.mark.skipif(os.name == "nt", reason="paths with backslashes are real there")
def test_dragged_paths():
    assert ask.clean_path("/a/My\\ File.pdf ") == ask.clean_path("'/a/My File.pdf'") == "/a/My File.pdf"


def test_stopping_the_questions_creates_nothing(run, tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    typed = iter(["y", "Sam"])

    def _input(_):
        for line in typed:
            return line
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", _input)
    code, said = run("init")
    assert code == 130 and "Stopped." in said and not (tmp_path / "home").exists()


@pytest.mark.parametrize("section, key, typed, hint", [
    ("identity", "state_code", "California", "two letters"), ("identity", "zip", "9461", "five digits"), ("education", "gpa", "abc", "a number"),
    ("education", "graduation", ["Someday"], "a month and a year"), ("education", "graduation_year", 28, "four digits"),
    ("availability", "start_date", "May 24 2027", "2027-05-24")])
def test_check_points_out_likely_typing_mistakes(cfg, section, key, typed, hint):
    assert not [n for n in config.notes(cfg) if "It should" in n]
    cfg.profile[section][key] = typed
    assert [n for n in config.notes(cfg) if f"{section}.{key}" in n and hint in n]


def test_check_points_out_a_value_cut_off_by_a_comment(cfg):
    path = cfg.home / "profile.yaml"
    path.write_text("identity:\n  street: 12 Main St #4\n  city: Berkeley  # where I live now\n", encoding="utf-8")
    assert [n for n in config.notes(cfg) if "comment" in n] == \
        ["profile.yaml: street was read as '12 Main St', because # starts a comment. Put the whole value in quotes"]


def test_the_examples_in_the_answers_file_work_as_they_are(cfg):
    path = cfg.home / "answers.yaml"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(line.removeprefix("# ") if line.startswith(("# - match: '", '#   answer: "No"')) or "works for me" in line
                              else line for line in lines), encoding="utf-8")
    assert [a["answer"] for a in config.load().answers] == ["The rate in the posting works for me.", "No", "No"]


def test_init_without_anyone_to_answer_still_makes_the_files(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(EOFError))
    assert cli.main(["init"]) == 0 and (tmp_path / "home/profile.yaml").is_file()
