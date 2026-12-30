"""Rules about the code itself. A change that breaks one of these needs a very good reason."""
import ast
from pathlib import Path

import applybot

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
        # Reaching the jobs table past Store is how a rule would be missed.
        if path.name != "store.py":
            for node in ast.walk(tree):
                assert not (isinstance(node, ast.Constant) and isinstance(node.value, str)
                            and "UPDATE jobs" in node.value), path
    assert used == ONLY
