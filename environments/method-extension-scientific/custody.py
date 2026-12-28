"""Exact inventories for the separate Windows scientific runtime."""
from __future__ import annotations

from contextlib import ExitStack
import ctypes
from ctypes import wintypes
from functools import lru_cache
import hashlib
import json
import os
import sys
import threading
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def path_key(path):
    return str(Path(path).resolve(strict=True)).casefold()


def regular_tree(root, *, kinds, directories=None):
    """Inventory exactly the approved Windows roots and reject reparse aliases."""
    def visit(folder):
        if directories is not None:
            directories.add(folder)
        for item in sorted(folder.iterdir()):
            relative = item.relative_to(root)
            if kinds == "base" and relative.parts[:2] == ("Lib", "site-packages"):
                continue
            info = item.lstat()
            require(not getattr(info, "st_file_attributes", 0) & 0x400,
                    f"reparse path in {kinds}: {relative.as_posix()}")
            # CPython's existing cache is outside the admitted import route.
            if kinds == "base" and (item.name == "__pycache__" or item.suffix == ".pyc"):
                continue
            if item.is_dir():
                yield from visit(item)
            else:
                require(item.is_file(), f"nonregular file in {kinds}: {relative.as_posix()}")
                yield relative.as_posix(), item
    if directories is not None:
        directories.add(root)
    if kinds == "base":
        for item in sorted(root.iterdir()):
            if item.parts[-1] in ("Lib", "DLLs"):
                require(not getattr(item.lstat(), "st_file_attributes", 0) & 0x400, "base reparse")
                yield from visit(item)
            elif item.suffix.lower() in (".dll", ".exe", ".zip", "._pth"):
                require(item.is_file() and not getattr(item.lstat(), "st_file_attributes", 0) & 0x400,
                        "invalid base program file")
                yield item.name, item
    else:
        yield from visit(root)


def read_identity(handle):
    digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return [os.fstat(handle.fileno()).st_size, digest]


def inventory(root, kind):
    output = {}
    for rel, path in regular_tree(root, kinds=kind):
        with path.open("rb") as handle:
            output[rel] = read_identity(handle)
    return output


@lru_cache(maxsize=1)
def windows_files():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    return api


class FileInformation(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", wintypes.FILETIME),
                ("accessed", wintypes.FILETIME), ("written", wintypes.FILETIME),
                ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD), ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD)]


def handle_identity(handle):
    info = FileInformation()
    if not windows_files().GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise OSError(ctypes.get_last_error(), "Cannot inspect custody handle")
    require(not info.attributes & 0x400, "reparse custody handle refused")
    return info.volume, info.index_high, info.index_low


def hold_handle(path, *, directory=False):
    api = windows_files()
    flags = 0x00200000 | (0x02000000 if directory else 0)
    handle = api.CreateFileW(str(path), 0x80000000, 1, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), f"Cannot establish write/delete custody: {path}")
    try:
        handle_identity(handle)
    except BaseException:
        api.CloseHandle(handle)
        raise
    return handle


class HeldInventory:
    def __init__(self):
        self.stack = ExitStack()
        self.bound = {}
        self.roots = {}
        self.selected_roots = {}
        self.evidence_roots = {}
        self.git_paths = {}
        self.owner_pid = os.getpid()
        self.owner_thread = threading.get_ident()
        self.live = True

    def __enter__(self):
        self.require_owner()
        return self

    def require_owner(self):
        require(self.live and self.owner_pid == os.getpid()
                and self.owner_thread == threading.get_ident(), "source custody is closed or foreign")

    def __exit__(self, *exception):
        self.require_owner()
        self.live = False
        return self.stack.__exit__(*exception)

    def hold_git_paths(self, root, paths):
        """Hold ordinary Git metadata and object files against writes or deletion."""
        self.require_owner()
        root = Path(root).resolve(strict=True)
        git = root / ".git"
        nodes = {root, git}
        for path in map(Path, paths):
            require(path == root or path.is_relative_to(git), "Git custody path escaped")
            nodes.add(path)
            if path != root:
                nodes.update(parent for parent in path.parents if parent == root or parent.is_relative_to(git))
        for path in sorted(nodes, key=lambda p: len(p.parts)):
            if path not in self.git_paths:
                handle = hold_handle(path, directory=path.is_dir())
                self.stack.callback(windows_files().CloseHandle, handle)
                info = path.stat()
                self.git_paths[path] = (info.st_dev, info.st_ino)
            info = path.stat()
            require((info.st_dev, info.st_ino) == self.git_paths[path], "Git custody identity changed")

    def check(self, root, kind, expected, *, selected=False, hold_directories=True):
        directories = set()
        if selected:
            files = {}
            for rel in expected:
                relative = Path(rel)
                require(not relative.is_absolute() and ".." not in relative.parts, "invalid selected source path")
                path = root / relative
                require(path.resolve(strict=True).parts == path.parts and path.is_file(), "unavailable source path")
                for node in (path, *path.parents):
                    if node == root.parent:
                        break
                    require(not getattr(node.lstat(), "st_file_attributes", 0) & 0x400, "source reparse refused")
                    if node != path:
                        directories.add(node)
                files[rel] = path
        else:
            files = dict(regular_tree(root, kinds=kind, directories=directories))
        root_identity = None
        if hold_directories:
            for directory in sorted(directories):
                handle = hold_handle(directory, directory=True)
                self.stack.callback(windows_files().CloseHandle, handle)
                if directory == root:
                    root_identity = handle_identity(handle)
        require(files.keys() == expected.keys(), f"{kind} inventory differs")
        for index, (rel, path) in enumerate(files.items(), 1):
            lock = hold_handle(path)
            self.stack.callback(windows_files().CloseHandle, lock)
            # Keep the kernel handle, not a CRT file descriptor. Windows' CRT
            # caps simultaneous descriptors below the approved file count.
            with path.open("rb") as handle:
                import msvcrt
                require(handle_identity(lock) == handle_identity(msvcrt.get_osfhandle(handle.fileno())),
                        f"{kind} held handle differs from hashed file: {rel}")
                require(read_identity(handle) == expected[rel], f"{kind} file identity differs: {rel}")
                facts = os.fstat(handle.fileno())
            key = str(path).casefold()
            require(key not in self.bound, f"duplicate custody path: {path}")
            self.bound[key] = (kind, rel, expected[rel], (facts.st_dev, facts.st_ino))
            if index % 1000 == 0:
                print(f"Verified and held {kind} files {index}/{len(files)}", file=sys.stderr)
        if selected and hold_directories and root_identity is not None and kind == "source":
            # Every ancestor below the root and every source file is held with
            # write/delete sharing denied. Retain only after full acquisition.
            self.selected_roots[root] = (root_identity, {rel: row[1] for rel, row in expected.items()})
        if not selected:
            self.roots[kind] = (root, files.keys())
        return root_identity

    def recheck_names(self):
        for kind, (root, keys) in self.roots.items():
            require(dict(regular_tree(root, kinds=kind)).keys() == keys, f"{kind} inventory changed")

    def identify(self, path):
        result = self.bound.get(path_key(path))
        require(result is not None, f"unadmitted origin: {path}")
        current = Path(path).stat()
        require((current.st_dev, current.st_ino) == result[3], f"live origin inode changed: {path}")
        return result[:3]

    def seal_evidence(self, root, references):
        """Hold an exact, independently hash-pinned evidence set for this worker."""
        self.require_owner()
        root = Path(root)
        require(root.is_absolute() and root.resolve(strict=True).parts == root.parts
                and root not in self.evidence_roots, "invalid evidence root")
        expected = {}
        for rel, digest in references.items():
            relative = Path(rel)
            require(not relative.is_absolute() and ".." not in relative.parts
                    and relative.as_posix() == rel, "invalid evidence path")
            size = (root / relative).stat().st_size
            require(0 < size <= 16 * 2**20 and len(digest) == 64
                    and all(ch in "0123456789abcdef" for ch in digest), "invalid evidence identity")
            expected[rel] = [size, digest]
        identity = self.check(root, "i1-evidence", expected, selected=True)
        require(identity is not None, "missing held evidence root identity")
        data = {}
        for rel, (_, digest) in expected.items():
            path = root / rel
            require(self.identify(path)[0:2] == ("i1-evidence", rel), "evidence custody differs")
            raw = path.read_bytes()
            require(hashlib.sha256(raw).hexdigest() == digest, "held evidence bytes differ")
            data[rel] = (digest, raw)
        self.evidence_roots[root] = identity, data

    def read_evidence(self, root, relative, digest):
        self.require_owner()
        proof = self.evidence_roots.get(Path(root))
        if proof is None:
            return None
        identity, data = proof
        if relative not in data:
            return None
        require(data[relative][0] == digest, "held evidence digest differs")
        handle = hold_handle(root, directory=True)
        try:
            require(handle_identity(handle) == identity, "held evidence root changed")
        finally:
            windows_files().CloseHandle(handle)
        return data[relative][1]

    def matched_source_files(self, root, files):
        """Return only exact live source identities protected by our open handles."""
        self.require_owner()
        root = Path(root).resolve(strict=True)
        proof = self.selected_roots.get(root)
        if proof is not None:
            root_identity, held_files = proof
            current = hold_handle(root, directory=True)
            try:
                require(handle_identity(current) == root_identity, "live source root changed")
            finally:
                windows_files().CloseHandle(current)
            matched = set()
            for rel, digest in files.items():
                if rel in held_files:
                    require(held_files[rel] == digest, f"held source identity differs: {rel}")
                    matched.add(rel)
                else:
                    relative = Path(rel)
                    require(not relative.is_absolute() and ".." not in relative.parts
                            and relative.as_posix() == rel, "invalid locked source path")
            return matched
        matched = set()
        for rel, digest in files.items():
            relative = Path(rel)
            require(not relative.is_absolute() and ".." not in relative.parts
                    and relative.as_posix() == rel, "invalid locked source path")
            path = root / relative
            entry = self.bound.get(str(path).casefold())
            if entry is None:
                continue
            kind, actual_rel, identity = self.identify(path)
            require(kind == "source" and actual_rel == rel and identity[1] == digest,
                    f"held source identity differs: {rel}")
            matched.add(rel)
        return matched
