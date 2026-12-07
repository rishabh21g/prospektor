"""The guides in `knowledge/`, added to a task's system prompt so they are cached with it."""

import re
from functools import cache
from importlib.resources import files

GUIDES = ("lead_qualification", "cold_email", "icp_extraction")
_UNFILLED = re.compile(r"\{\{\s*(\w+)\s*\}\}")


@cache
def guide(name: str) -> str:
    """One guide's text. Raises ValueError for a name not in GUIDES."""
    if name not in GUIDES:
        raise ValueError(f"no knowledge guide {name!r}; known: {', '.join(GUIDES)}")
    return (files("prospektor.ai") / "knowledge" / f"{name}.md").read_text(encoding="utf-8").strip()


def system_prompt(instructions: str, *guides: str, **values: str) -> str:
    """The task's instructions, `{{name}}` filled from `values`, then each guide under its own tag.

    Raises ValueError when a `{{name}}` is left unfilled, so a template mistake never reaches a model.
    """
    text = instructions
    for name, value in values.items():
        text = re.sub(r"\{\{\s*" + re.escape(name) + r"\s*\}\}", str(value).replace("\\", "\\\\"), text)
    if left := sorted(set(_UNFILLED.findall(text))):
        raise ValueError(f"unfilled prompt variables: {', '.join(left)}")
    sections = [f'<guide name="{name}">\n{guide(name)}\n</guide>' for name in guides]
    return "\n\n".join([text.strip(), *sections])
