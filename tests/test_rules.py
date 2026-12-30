"""Rules about the code itself. A change that breaks one of these needs a very good reason."""
import ast
import re
from pathlib import Path

import applybot
from applybot.store import FROM

CODE = Path(applybot.__file__).parent
# Who may use what leads to an application being sent.
ONLY = {"approve": {"web.py", "rehearse.py"}, "claim": {"worker.py"}, "press_submit": {"worker.py"},
        "launch_persistent_context": {"worker.py"}, "_update": {"store.py"}, "Permit": {"store.py"}}


def test_only_these_files_come_near_the_submit_button():
    used = {name: set() for name in ONLY}
    for path in CODE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
            if name in ONLY:
                used[name].add(path.name)
        # Reaching the jobs table past Store is how a rule would be missed. And only Store.db(write=True) waits its turn.
        if path.name != "store.py":
            for node in ast.walk(tree):
                assert not (isinstance(node, ast.Constant) and isinstance(node.value, str)
                            and ("UPDATE jobs" in node.value or "BEGIN" in node.value)), path
    assert used == ONLY


def test_the_weekly_check_can_only_rehearse():
    """It opens real forms by itself, so it gets no other way to them than rehearse.run, which blocks every write."""
    tree = ast.parse((CODE.parent / "scripts/canary.py").read_text(encoding="utf-8"))
    modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
        {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert modules == {"__future__", "os", "sys", "tempfile", "pathlib", "yaml", "applybot"}
    uses = {(n.value.id, n.attr) for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    ours = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "applybot" for a in n.names}
    assert ours == {"config", "finder", "links", "rehearse"} and {name for of, name in uses if of == "rehearse"} == {"run"}
    assert {name for of, name in uses if of == "finder"} == {"fetch", "from_feed", "read_board"}  # all of them only read


def test_a_name_that_starts_with_an_underscore_stays_in_its_file():
    ours = {path.stem for path in CODE.glob("*.py")}
    for path in CODE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            assert not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id in ours and node.attr.startswith("_")), f"{path.name}, line {node.lineno}"


def test_the_diagram_in_the_docs_shows_only_moves_that_exist():
    text = (CODE.parent / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    real = {(start, end) for end, starts in FROM.items() for start in starts} \
        | {("questions", "approved"), ("ready", "approved"), ("approved", "submitting")}  # Store.approve and Store.claim
    drawn = set(re.findall(r"^ +(\w+) --> (\w+):", text, re.M))
    assert drawn and drawn <= real and {end for _, end in drawn} == {"approved", "submitting", *FROM}
