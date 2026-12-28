"""Private settings. Everything personal lives in ~/.ceos-jobs, outside this public repo."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml

TEMPLATES = Path(__file__).parent / "templates"
FILES = ("profile.yaml", "answers.yaml", "settings.yaml")


def home() -> Path:
    return Path(os.environ.get("APPLYBOT_HOME", "~/.ceos-jobs")).expanduser()


@dataclass
class Config:
    home: Path
    profile: dict
    answers: list[dict]
    settings: dict

    def resume_for(self, title: str) -> Path:
        """First résumé whose `match` fits the title; one without `match` is the default."""
        import re
        for entry in self.profile.get("resumes") or []:
            if not entry.get("match") or re.search(entry["match"], title, re.I):
                path = Path(entry["path"]).expanduser()
                return path if path.is_absolute() else self.home / path
        raise ConfigError("no résumé in profile.yaml fits this job (add one without `match` as the default)")


class ConfigError(Exception):
    pass


def init(source: Path | None = None) -> list[str]:
    """Create the private folder. Never overwrites a file that is already there."""
    root = home()
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    made = []
    for name in FILES:
        target = root / name
        if target.exists():
            continue
        given = source / name if source else None
        shutil.copy(given if given and given.exists() else TEMPLATES / name, target)
        target.chmod(0o600)
        made.append(name)
    return made


def load() -> Config:
    root = home()
    data = {}
    for name in FILES:
        path = root / name
        if not path.exists():
            raise ConfigError(f"{path} is missing. Run `applybot init` first.")
        try:
            data[name] = yaml.safe_load(path.read_text()) or {}
        except yaml.YAMLError as err:
            raise ConfigError(f"{path} is not valid YAML: {err}") from err
    defaults = yaml.safe_load((TEMPLATES / "settings.yaml").read_text())
    settings = {**defaults, **data["settings.yaml"]}
    return Config(root, data["profile.yaml"], data["answers.yaml"] or [], settings)


def problems(cfg: Config) -> list[str]:
    """What would stop applications from going out, in plain words."""
    out = []
    identity = cfg.profile.get("identity") or {}
    for key in ("first_name", "last_name", "email", "phone"):
        if not identity.get(key):
            out.append(f"profile.yaml: identity.{key} is empty")
    resumes = cfg.profile.get("resumes") or []
    if not resumes:
        out.append("profile.yaml: no résumé listed under `resumes`")
    elif all(r.get("match") for r in resumes):
        out.append("profile.yaml: add a résumé without `match` as the default")
    for entry in resumes:
        path = Path(entry["path"]).expanduser()
        path = path if path.is_absolute() else cfg.home / path
        if not path.exists():
            out.append(f"résumé not found: {path}")
    return out
