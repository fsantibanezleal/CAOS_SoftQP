"""Conservative full-census storage reservations for governed source generation."""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import os
import stat
import threading
from time import monotonic

from . import contracts as c
from . import phase_inputs as phase

LIMIT = 8 * 2**30
SUPERVISOR_ALLOWANCE = 256 * 2**20
_ACTIVE = ContextVar("softqp_generation_budget", default=None)


def active(*, required=False):
    budget = _ACTIVE.get()
    c.ensure(not required or budget is not None, "scientific generation requires aggregate storage admission")
    return budget


class GenerationBudget:
    """Reserve pending payloads while retaining old files and detecting foreign mutations.

    The conservative census is deliberately inside the operation's measured clock.
    No claim of full-population throughput follows from this implementation.
    """

    def __init__(self, roots, *, output, protected, frontier=None, limit=LIMIT):
        self.limit = limit
        c.ensure(type(limit) is int and 0 < limit <= LIMIT, "invalid generation artifact cap")
        raw = tuple(Path(path) for path in roots)
        c.ensure(raw and all(path.is_absolute() and ".." not in path.parts for path in raw),
                 "generation quota requires exact absolute roots")
        forbidden = tuple(Path(path) for path in protected)
        # Refuse protected ancestors BEFORE either path resolution or traversal.
        c.ensure(not any(a.is_relative_to(b) or b.is_relative_to(a) for a in raw for b in forbidden),
                 "generation quota overlaps protected roots")
        c.ensure(not any(a.is_relative_to(b) or b.is_relative_to(a)
                         for index, a in enumerate(raw) for b in raw[index + 1:]),
                 "generation quota roots overlap")
        c.ensure(any(Path(output).is_relative_to(path) for path in raw),
                 "generation quota omits output root")
        self.roots = tuple(phase._exact_directory(path) for path in raw)
        c.ensure(not any((parent / ".git").exists() for root in self.roots for parent in (root, *root.parents)),
                 "generation quota cannot traverse a repository")
        self.frontier = Path(frontier) if frontier is not None else None
        self.extra = ()
        self.pending_frontier = None
        if self.frontier is not None:
            phase._exact_directory(self.frontier.parent)
            c.ensure(not any(self.frontier.is_relative_to(path) for path in self.roots),
                     "generation frontier must be independently held")
            self.extra = (self.frontier, self.frontier.with_name(self.frontier.name + ".lease"))
            self.pending_frontier = self.frontier.with_name(self.frontier.name + ".pending")
        self.high_water = 0
        self.census_seconds = 0.0
        self.census_count = 0
        self._lock = threading.Lock()
        self.expected = self._census()
        self._cap(self.expected, 0)
        c.ensure(self.pending_frontier is None or self.pending_frontier not in self.expected,
                 "orphaned generation frontier pending file requires independent recovery")

    @staticmethod
    def _identity(path):
        info = phase._path_stat(path)
        c.ensure(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                 "generation quota refuses nonregular files or hardlinks")
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def _census(self):
        started = monotonic()
        files, identities = {}, set()

        def record(path):
            identity = self._identity(path)
            c.ensure(identity[:2] not in identities, "generation quota physical file alias")
            identities.add(identity[:2])
            files[path] = identity

        def directory(path):
            phase._exact_directory(path)
            with os.scandir(path) as entries:
                for entry in entries:
                    child = Path(entry.path)
                    info = phase._path_stat(child)
                    if stat.S_ISDIR(info.st_mode):
                        directory(child)
                    else:
                        record(child)

        for root in self.roots:
            directory(root)
        for path in self.extra:
            record(path)
        if self.pending_frontier is not None and os.path.lexists(self.pending_frontier):
            record(self.pending_frontier)
        self.census_seconds += monotonic() - started
        self.census_count += 1
        return files

    def _cap(self, files, extra):
        total = sum(info[2] for info in files.values()) + extra
        self.high_water = max(self.high_water, total)
        c.ensure(total <= self.limit, "aggregate generation artifact disk budget exceeded")
        return total

    def check(self):
        actual = self._census()
        c.ensure(actual == self.expected, "generation artifact inventory changed outside an owned write")
        return self._cap(actual, 0)

    def _target(self, path):
        path = Path(path)
        c.ensure(path == self.frontier or any(path.is_relative_to(root) for root in self.roots),
                 "generation write lies outside accounted roots")
        phase._exact_directory(path.parent)
        return path

    @contextmanager
    def write(self, path, size):
        with self._exclusive():
            with self._write(path, size):
                yield

    @contextmanager
    def _exclusive(self):
        acquired = self._lock.acquire(blocking=False)
        c.ensure(acquired, "overlapping generation reservation refused")
        try:
            yield
        finally:
            self._lock.release()

    @contextmanager
    def _write(self, path, size):
        target = self._target(path)
        c.ensure(type(size) is int and size >= 0, "invalid generation write reservation")
        self.check()
        self._cap(self.expected, size)
        before = self.expected
        yield
        actual = self._census()
        c.ensure({p: info for p, info in actual.items() if p != target}
                 == {p: info for p, info in before.items() if p != target},
                 "generation artifact inventory changed during an owned write")
        c.ensure(target in actual and actual[target][2] == size,
                 "generation published bytes differ from reservation")
        self._cap(actual, 0)
        self.expected = actual

    def remove(self, paths):
        with self._exclusive():
            self._remove(paths)

    def _remove(self, paths):
        targets = frozenset(self._target(path) for path in paths)
        self.check()
        c.ensure(targets <= self.expected.keys(), "generation cleanup lacks owned file identities")
        before = self.expected
        for path in targets:
            self._unlink_owned(path, before[path])
        actual = self._census()
        c.ensure(actual == {path: info for path, info in before.items() if path not in targets},
                 "generation cleanup changed unowned bytes")
        self.expected = actual

    def _unlink_owned(self, path, expected):
        """Hold a Windows delete handle without write/delete sharing before identity check."""
        import ctypes
        from ctypes import wintypes

        c.ensure(os.name == "nt", "generation cleanup requires owned Windows file handles")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = kernel.CreateFileW
        open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        open_file.restype = wintypes.HANDLE
        close = kernel.CloseHandle
        close.argtypes, close.restype = (wintypes.HANDLE,), wintypes.BOOL
        disposition = kernel.SetFileInformationByHandle
        disposition.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        disposition.restype = wintypes.BOOL
        # GENERIC_READ | DELETE, FILE_SHARE_READ, OPEN_EXISTING, OPEN_REPARSE_POINT.
        handle = open_file(str(path), 0x80010000, 1, None, 3, 0x00200000, None)
        c.ensure(handle != wintypes.HANDLE(-1).value, "generation cleanup file is not exclusively owned")
        try:
            c.ensure(self._identity(path) == expected, "generation cleanup file identity changed")
            delete = wintypes.BOOL(True)
            c.ensure(disposition(handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)),
                     "generation cleanup disposition failed")
        finally:
            close(handle)

    @contextmanager
    def scope(self):
        c.ensure(_ACTIVE.get() is None, "nested generation budget refused")
        token = _ACTIVE.set(self)
        try:
            self.check()
            yield self
            self.check()
        finally:
            _ACTIVE.reset(token)


@contextmanager
def writing(path, size, *, expected_sha256=None, publication="move", overwrite=False):
    budget = active()
    if budget is None:
        yield None
    elif getattr(budget, "policy_version", None) in (3, 4, 5, 6, 7):
        with budget.transaction(path, size, expected_sha256=expected_sha256,
                                publication=publication, overwrite=overwrite) as transaction:
            yield transaction
    else:
        # Historical policy2 controls remain executable; registered policy3 cannot use them.
        with budget.write(path, size):
            yield None
