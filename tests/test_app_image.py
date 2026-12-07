"""The Python image's build stage has every file the project's metadata names, or the wheel build fails."""

import fnmatch
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = ROOT / "deploy" / "docker" / "app.Dockerfile"


def _metadata_files() -> list[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    readme = project.get("readme")
    return ([readme] if isinstance(readme, str) else []) + list(project.get("license-files", []))


def _copied_sources() -> set[str]:
    copied = set()
    for line in DOCKERFILE.read_text().splitlines():
        words = line.split()
        if words[:1] == ["COPY"] and not any(word.startswith("--from") for word in words):
            copied.update(word.lstrip("./") for word in words[1:-1] if not word.startswith("--"))
    return copied


def _ignored(path: str) -> bool:
    ignored = False
    for raw in (ROOT / ".dockerignore").read_text().splitlines():
        pattern = raw.strip()
        if not pattern or pattern.startswith("#"):
            continue
        negated = pattern.startswith("!")
        if fnmatch.fnmatch(path, pattern.lstrip("!").lstrip("/")):
            ignored = not negated
    return ignored


def test_the_build_stage_copies_the_readme_and_licence_the_metadata_names():
    files = _metadata_files()
    assert files, "pyproject.toml names no readme or licence file"
    assert set(files) <= _copied_sources()
    assert not [name for name in files if _ignored(name)]
