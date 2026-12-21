"""Read the application version from the repository pyproject.toml."""

from __future__ import annotations

import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None

PROJECT_FILE = Path(__file__).resolve().parents[1] / "pyproject.toml"


def read_project_version(path: Path = PROJECT_FILE) -> str:
    if tomllib is not None:
        with path.open("rb") as handle:
            version = tomllib.load(handle).get("project", {}).get("version")
    else:
        text = path.read_text(encoding="utf-8")
        match = re.search(r'(?ms)^\[project\].*?^version\s*=\s*["\']([^"\']+)["\']', text)
        version = match.group(1) if match else None
    if not isinstance(version, str) or not version:
        raise RuntimeError(f"Missing project version in {path}")
    return version


APP_VERSION = read_project_version()
