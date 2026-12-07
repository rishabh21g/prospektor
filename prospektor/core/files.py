import fcntl
import re
import secrets
import shutil
from pathlib import Path
from typing import IO

_ALIVE = ".alive"
_CLAIMED = re.compile(r"\.[0-9a-f]{8}\.partial\.alive$")


def unique_partial(path: Path) -> Path:
    """A sibling temp name no other writer of the same file will pick."""
    return path.with_name(f"{path.name}.{secrets.token_hex(4)}.partial")


def claim_partial(path: Path) -> tuple[Path, IO[str]]:
    """`unique_partial(path)` with a mark that its writer is alive, to hand to `release_partial`.

    The mark is a lock the kernel drops when the process dies, which is how `clear_dead_partials`
    tells what a killed writer left from what a running one is still writing.
    """
    partial = unique_partial(path)
    partial.parent.mkdir(parents=True, exist_ok=True)
    mark = open(f"{partial}{_ALIVE}", "w")
    fcntl.flock(mark, fcntl.LOCK_EX)
    return partial, mark


def release_partial(mark: IO[str]) -> None:
    Path(mark.name).unlink(missing_ok=True)
    mark.close()


def _has_writer(mark: Path) -> bool:
    try:
        with open(mark, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True  # held by its writer, or gone: either way not ours to delete
    return False


def clear_dead_partials(directory: Path, prefix: str) -> None:
    """Delete the claimed partials under `directory` named `prefix...` whose writer was killed,
    with everything written beside them. A killed process runs no `finally`."""
    if not directory.is_dir():
        return
    names = sorted(found.name for found in directory.iterdir())
    for name in names:
        partial = name.removesuffix(_ALIVE)
        if not (name.startswith(prefix) and _CLAIMED.search(name)) or _has_writer(directory / name):
            continue
        for leftover in (directory / other for other in names if other.startswith(partial)):
            if leftover.is_dir() and not leftover.is_symlink():
                shutil.rmtree(leftover, ignore_errors=True)
            else:
                leftover.unlink(missing_ok=True)


def write_atomic(path: Path, text: str) -> None:
    """Replace the file whole: a concurrent reader sees the old content or the new, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = unique_partial(path)
    try:
        partial.write_text(text)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
