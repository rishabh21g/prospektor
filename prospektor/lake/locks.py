"""The lock an ingest takes on what it writes. Injectable: one host uses files, several use Redis."""

import fcntl
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

# Given a name, a context manager that holds that name's lock while entered.
Lock = Callable[[str], AbstractContextManager[None]]


class FileLocks:
    """One lock per name: `flock` on a file between processes, a mutex between threads of one process."""

    def __init__(self, directory: Path):
        self._directory = directory
        self._threads: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self._guard = threading.Lock()

    @contextmanager
    def __call__(self, name: str) -> Iterator[None]:
        with self._guard:
            mutex = self._threads[name]
        self._directory.mkdir(parents=True, exist_ok=True)
        # flock is held per open file, so threads sharing a process need the mutex as well.
        with mutex, open(self._directory / f"{name.replace('/', '_')}.lock", "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def no_lock(name: str) -> Iterator[None]:
    """For callers that already hold a lock elsewhere. Writes stay safe without it, only wasteful."""
    yield
