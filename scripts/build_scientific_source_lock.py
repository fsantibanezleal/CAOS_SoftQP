"""Produce a source inventory from admitted Git objects, without issuing I1."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import types
from contextlib import contextmanager, ExitStack

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "environments/method-extension-scientific/committed_source.py"
CHECKER = "environments/method-extension-cpu/check_lock.py"


def _git(root, *args):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                            capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError("source-lock Git operation failed")
    return result.stdout


def _source_helper():
    # Execute the actual committed helper, never an import-cache or dirty copy.
    relative = HELPER.relative_to(ROOT).as_posix()
    head = _git(ROOT, "rev-parse", "HEAD^{commit}").decode().strip()
    raw = _git(ROOT, "show", f"{head}:{relative}")
    if HELPER.resolve(strict=True).parts != HELPER.parts or HELPER.read_bytes() != raw:
        raise ValueError("source helper differs from its committed object")
    module = types.ModuleType("softqp_committed_source")
    module.__file__ = str(HELPER)
    module._lock_helper_bytes = raw
    exec(compile(raw, str(HELPER), "exec"), module.__dict__)
    return module


def build_lock(product, product_commit, engine, engine_commit):
    source = _source_helper()
    if not all(type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value)
               for value in (product_commit, engine_commit)):
        raise ValueError("full lowercase commit identities are required")
    product, engine = Path(product), Path(engine)
    for root, commit in ((product, product_commit), (engine, engine_commit)):
        if not root.is_absolute() or root.resolve(strict=True).parts != root.parts:
            raise ValueError("checkout must be an exact absolute path")
        if source.git(root, "rev-parse", "HEAD^{commit}").decode().strip() != commit:
            raise ValueError("checkout HEAD differs from nominated commit")
    helper_path = "environments/method-extension-scientific/committed_source.py"
    if source.git(product, "show", f"{product_commit}:{helper_path}") != source._lock_helper_bytes:
        raise ValueError("nominated product uses a different committed source helper")
    rows, _ = source.admitted_checkout(product, product_commit)
    checker = source.safe_file(engine, CHECKER)
    frozen = source.git(engine, "show", f"{engine_commit}:{CHECKER}")
    if checker.read_bytes() != frozen:
        raise ValueError("engine checker differs from its committed bytes")
    if source.git(engine, "rev-parse", "HEAD^{commit}").decode().strip() != engine_commit:
        raise ValueError("engine HEAD changed during inventory")
    again, _ = source.admitted_checkout(product, product_commit)
    if again != rows or source.git(engine, "rev-parse", "HEAD^{commit}").decode().strip() != engine_commit:
        raise ValueError("source changed during inventory")
    if checker.read_bytes() != frozen:
        raise ValueError("engine checker changed during inventory")
    return {
        "schema": "softqp.r4.source-lock/1",
        "product_commit": product_commit,
        "engine_commit": engine_commit,
        "files": {name: row["sha256"] for name, row in sorted(rows.items())},
    }


@contextmanager
def _held_parent(parent):
    """Hold every directory component against rename while creating the file."""
    with ExitStack() as stack:
        if os.name == "nt":
            import ctypes as C
            from ctypes import wintypes as W
            api = C.WinDLL("kernel32", use_last_error=True)
            api.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
            api.CreateFileW.restype = W.HANDLE
            api.CloseHandle.argtypes = [W.HANDLE]
            api.GetFinalPathNameByHandleW.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD]
            api.GetFinalPathNameByHandleW.restype = W.DWORD
            class AttributeTag(C.Structure):
                _fields_ = [("attributes", W.DWORD), ("tag", W.DWORD)]
            api.GetFileInformationByHandleEx.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD]
            api.GetFileInformationByHandleEx.restype = W.BOOL
            for path in (*reversed(parent.parents), parent):
                if path.resolve(strict=True).parts != path.parts:
                    raise ValueError("source-lock parent is redirected")
                handle = api.CreateFileW(str(path), 0x81, 3, None, 3, 0x02200000, None)
                if handle == C.c_void_p(-1).value:
                    raise OSError(C.get_last_error(), "cannot hold source-lock parent", str(path))
                stack.callback(api.CloseHandle, handle)
                info = AttributeTag()
                if not api.GetFileInformationByHandleEx(handle, 9, C.byref(info), C.sizeof(info)):
                    raise OSError(C.get_last_error(), "cannot inspect source-lock parent", str(path))
                if info.attributes & 0x400 or not info.attributes & 0x10:
                    raise ValueError("source-lock parent handle is a reparse point or not a directory")
                buf = C.create_unicode_buffer(32768)
                n = api.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
                final = buf.value
                if final.startswith("\\\\?\\UNC\\"):
                    final = "\\\\" + final[8:]
                elif final.startswith("\\\\?\\"):
                    final = final[4:]
                if not 0 < n < len(buf) or os.path.normcase(final) != os.path.normcase(str(path)):
                    raise ValueError("source-lock parent handle is redirected")
            yield None
        else:
            fd = None
            for part in (*reversed(parent.parents), parent):
                fd = os.open(part.name if fd is not None else str(part),
                             os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                stack.callback(os.close, fd)
            yield fd


def write_lock(output, product, engine, lock):
    output = Path(output)
    if (not output.name or ":" in output.name or output.name.endswith((".", " "))
            or PureWindowsPath(output.name).is_reserved()):
        raise ValueError("source-lock output requires a regular filename")
    if not output.is_absolute() or output.parent.resolve(strict=True).parts != output.parent.parts:
        raise ValueError("output must have an exact existing absolute parent")
    if any(output.is_relative_to(Path(root)) or Path(root).is_relative_to(output)
           for root in (product, engine)):
        raise ValueError("source lock must be outside both checkouts")
    raw = (json.dumps(lock, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    with _held_parent(output.parent) as parent_fd:
        if parent_fd is None:
            handle = output.open("xb")
        else:
            fd = os.open(output.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent_fd)
            handle = os.fdopen(fd, "wb")
        with handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", type=Path, required=True)
    parser.add_argument("--product-commit", required=True)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--engine-commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    lock = build_lock(args.product, args.product_commit, args.engine, args.engine_commit)
    print(write_lock(args.output, args.product, args.engine, lock))


if __name__ == "__main__":
    main()
