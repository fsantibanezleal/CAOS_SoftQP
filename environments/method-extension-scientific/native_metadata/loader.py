"""The pinned Windows metadata leaf. No path selected by a scientific artifact.

The caller must already have independently admitted the expected native record
through its profile. Holding that record is not scientific authority; profile and
worker capability integration live in the runtime verifier, not this module.
"""
from __future__ import annotations

from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
from hashlib import sha256
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import struct
import sys
import threading
import weakref

MAGIC = 0x53515032
ABI = "softqp.metadata-census/2"
MAX_OBJECTS = 100000
MAX_NAME_BYTES = 64 * 2**20
_MODULE_BYTES = Path(__file__).read_bytes()
_BINDINGS = weakref.WeakKeyDictionary()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def digest(raw):
    return sha256(raw).hexdigest()


def exact_fields(value, keys, message):
    require(type(value) is dict and set(value) == set(keys), message)
    return value


class Object(C.Structure):
    _fields_ = [("handle", C.c_uint64), ("volume", C.c_uint64), ("file_id", C.c_ubyte * 16),
                ("eof", C.c_int64), ("creation", C.c_int64), ("write", C.c_int64), ("change", C.c_int64),
                ("attributes", C.c_uint32), ("links", C.c_uint32), ("kind_flags", C.c_uint32),
                ("reserved", C.c_uint32)]


class Directory(C.Structure):
    _fields_ = [(key, C.c_uint64) for key in ("parent_index", "first_entry", "entry_count", "name_bytes")]


class Name(C.Structure):
    _fields_ = [("parent_index", C.c_uint64), ("name_offset", C.c_uint64), ("file_id", C.c_uint64),
                ("eof", C.c_int64), ("attributes", C.c_uint32), ("name_bytes", C.c_uint32)]


class Request(C.Structure):
    _fields_ = [(key, C.c_uint32) for key in
                ("magic", "version", "header_bytes", "entry_bytes", "pointer_bits", "flags", "reserved0", "reserved1")]
    _fields_ += [(key, C.c_uint64) for key in ("object_count", "objects", "directories", "directory_capacity",
                                             "entries", "entry_capacity", "names", "name_capacity")]


class Result(C.Structure):
    _fields_ = [(key, C.c_uint32) for key in
                ("magic", "version", "header_bytes", "entry_bytes", "pointer_bits", "flags", "status", "winerror")]
    _fields_ += [(key, C.c_uint64) for key in
                ("visited_objects", "visited_directories", "namespace_entries", "name_bytes", "queries", "failed_index")]


def abi_record():
    require(C.sizeof(C.c_void_p) == 8 and C.sizeof(Object) == 80 and C.sizeof(Request) == 96
            and C.sizeof(Result) == 80 and C.sizeof(Directory) == 32 and C.sizeof(Name) == 40,
            "metadata leaf requires the exact x64 ABI")
    offsets = {key: getattr(Object, key).offset for key, _ in Object._fields_}
    require(list(offsets.values()) == [0, 8, 16, 32, 40, 48, 56, 64, 68, 72, 76], "metadata object offsets differ")
    return {"id": ABI, "version": 2, "execution": "bounded-eight-worker-exact-namespace/1", "magic": MAGIC, "pointer_bits": 64,
            "entry_bytes": 80, "entry_offsets": offsets, "request_bytes": 96, "result_bytes": 80,
            "directory_bytes": 32, "namespace_entry_bytes": 40, "name_encoding": "utf-16-le-strict",
            "function": "int32 __cdecl softqp_metadata_census_v2(const RequestV2*, ResultV2*)",
            "parallel_function": "int32 __cdecl softqp_metadata_parallel_census_v2(const RequestV2*, ResultV2*)",
            "comparison_function": "int32 __cdecl softqp_metadata_compare_v2(const RequestV2*, const uint8*, uint64, ResultV2*)"}


@lru_cache(maxsize=1)
def windows():
    require(os.name == "nt", "metadata leaf requires Windows")
    root = Path(os.environ["SystemRoot"]) / "System32"
    api = C.WinDLL(str(root / "kernel32.dll"), use_last_error=True, winmode=0x800)
    signatures = {
        "CreateFileW": ([W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE], W.HANDLE),
        "CloseHandle": ([W.HANDLE], W.BOOL),
        "GetFileInformationByHandleEx": ([W.HANDLE, C.c_int, C.c_void_p, W.DWORD], W.BOOL),
        "ReadFile": ([W.HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.c_void_p], W.BOOL),
        "SetFilePointerEx": ([W.HANDLE, C.c_int64, C.c_void_p, W.DWORD], W.BOOL),
        "GetModuleFileNameW": ([W.HMODULE, W.LPWSTR, W.DWORD], W.DWORD),
        "LoadLibraryExW": ([W.LPCWSTR, W.HANDLE, W.DWORD], W.HMODULE),
        "FreeLibrary": ([W.HMODULE], W.BOOL),
    }
    for name, (args, result) in signatures.items():
        method = getattr(api, name)
        method.argtypes, method.restype = args, result
    return api


class _FileId(C.Structure):
    _fields_ = [("volume", C.c_uint64), ("id", C.c_ubyte * 16)]


class _FileBasic(C.Structure):
    _fields_ = [("creation", C.c_int64), ("access", C.c_int64), ("write", C.c_int64),
                ("change", C.c_int64), ("attributes", W.DWORD)]


class _FileStandard(C.Structure):
    _fields_ = [("allocation", C.c_int64), ("eof", C.c_int64), ("links", W.DWORD),
                ("pending", C.c_ubyte), ("directory", C.c_ubyte)]


class HeldFile:
    """Kernel read/no-write/no-delete custody, retaining physical and byte identity."""
    def __init__(self, path):
        self.path = Path(path)
        require(self.path.is_absolute() and self.path.resolve(strict=True).parts == self.path.parts,
                "native input path is not exact")
        for part in (self.path, *self.path.parents):
            require(not getattr(part.lstat(), "st_file_attributes", 0) & 0x400, "native input reparse path")
        require(self.path.is_file(), "native input is not a file")
        self.api = windows()
        self.handle = self.api.CreateFileW(str(self.path), 0x80000000, 1, None, 3, 0x00200000, None)
        if self.handle == C.c_void_p(-1).value:
            raise OSError(C.get_last_error(), "native input read custody unavailable", str(self.path))
        try:
            self.identity = self._identity()
            self.held_facts = self._held_facts()
            self._check_path_handle()
            self.record = self._record()
            require(self._held_facts() == self.held_facts and self._identity() == self.identity,
                    "native input changed during initial byte admission")
        except BaseException:
            self.close()
            raise

    def _identity(self):
        facts = self.path.stat()
        return facts.st_dev, facts.st_ino

    def _record(self):
        require(self.handle is not None and self.api.SetFilePointerEx(self.handle, 0, None, 0),
                "native input held seek failed")
        value, size = sha256(), 0
        buffer, count = C.create_string_buffer(1024 * 1024), W.DWORD()
        try:
            while True:
                require(self.api.ReadFile(self.handle, buffer, len(buffer), C.byref(count), None),
                        "native input held read failed")
                if not count.value:
                    break
                size += count.value
                value.update(buffer.raw[:count.value])
        finally:
            require(self.api.SetFilePointerEx(self.handle, 0, None, 0), "native input held seek failed")
        return {"bytes": size, "sha256": value.hexdigest()}

    def _check_path_handle(self):
        for part in (self.path, *self.path.parents):
            require(not getattr(part.lstat(), "st_file_attributes", 0) & 0x400, "native input reparse path")
        handle = self.api.CreateFileW(str(self.path), 0x80000000, 1, None, 3, 0x00200000, None)
        require(handle != C.c_void_p(-1).value, "native input path custody unavailable")
        try:
            identity = _FileId()
            require(self.api.GetFileInformationByHandleEx(handle, 18, C.byref(identity), C.sizeof(identity))
                    and (identity.volume, bytes(identity.id)) == self.held_facts[:2],
                    "native input path and held file identities differ")
        finally:
            require(self.api.CloseHandle(handle), "native input path handle close failed")

    def _held_facts(self):
        require(self.handle is not None, "native input handle closed")
        identity, basic, standard = _FileId(), _FileBasic(), _FileStandard()
        for kind, value in ((18, identity), (0, basic), (1, standard)):
            require(self.api.GetFileInformationByHandleEx(self.handle, kind, C.byref(value), C.sizeof(value)),
                    "native input held metadata unavailable")
        require(not standard.pending and not standard.directory and not basic.attributes & 0x400,
                "native input held object is not an ordinary file")
        return (identity.volume, bytes(identity.id), basic.creation, basic.write, basic.change,
                basic.attributes, standard.eof, standard.links)

    def recheck_held(self):
        """Reuse admitted bytes only while the original deny-write/delete handle is live."""
        require(self.handle is not None and self._identity() == self.identity
                and self._held_facts() == self.held_facts,
                "native input custody or identity changed")
        self._check_path_handle()
        return dict(self.record)

    def recheck(self):
        require(self.handle is not None and self._identity() == self.identity
                and self._held_facts() == self.held_facts and self._record() == self.record,
                "native input custody or identity changed")
        self._check_path_handle()
        return dict(self.record)

    def close(self):
        if self.handle is not None:
            value, self.handle = self.handle, None
            require(self.api.CloseHandle(value), "native input handle close refused")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def pe_imports(path, *, system_delays=False):
    """Read bounded x64 PE import names; resolve no path through environment search."""
    raw = Path(path).read_bytes()
    require(64 <= len(raw) <= 256 * 2**20 and raw[:2] == b"MZ", "invalid native PE")
    pe = struct.unpack_from("<I", raw, 60)[0]
    require(pe <= len(raw) - 264 and raw[pe:pe + 4] == b"PE\0\0", "invalid native PE header")
    machine, sections = struct.unpack_from("<HH", raw, pe + 4)
    optional_size = struct.unpack_from("<H", raw, pe + 20)[0]
    optional = pe + 24
    require(machine == 0x8664 and struct.unpack_from("<H", raw, optional)[0] == 0x20b
            and 240 <= optional_size <= len(raw) - optional and 0 < sections <= 96, "native PE is not bounded x64")
    require(struct.unpack_from("<I", raw, optional + 108)[0] >= 14,
            "native PE data directory table is truncated")
    # The leaf itself has no delay-load contract. Microsoft System32 modules
    # contain latent optional feature imports; enumerating the actual ordinary
    # import closure must not load unrelated OS features merely to inspect them.
    require(system_delays or struct.unpack_from("<II", raw, optional + 112 + 13 * 8) == (0, 0),
            "native delay imports require a separately admitted resolution contract")
    table = optional + optional_size
    require(table + 40 * sections <= len(raw), "native PE section table overflow")
    section_rows = [struct.unpack_from("<IIII", raw, table + 40 * n + 8) for n in range(sections)]

    def offset(rva, length):
        for virtual_size, base, size, file_offset in section_rows:
            if base <= rva and rva - base <= size and length <= size - (rva - base):
                result = file_offset + rva - base
                require(result <= len(raw) and length <= len(raw) - result, "native PE RVA overflow")
                return result
        raise ValueError("native PE RVA is outside file sections")

    import_rva, import_size = struct.unpack_from("<II", raw, optional + 120)
    if not import_rva:
        require(import_size == 0, "native PE partial import directory")
        return []
    require(20 <= import_size <= 1024 * 1024, "native PE imports outside bound")
    start = offset(import_rva, import_size)
    output = []
    for n in range(import_size // 20):
        fields = struct.unpack_from("<IIIII", raw, start + n * 20)
        if not any(fields):
            require(len(output) == len(set(output)), "duplicate native PE imports")
            return output
        name_start = offset(fields[3], 1)
        end = raw.find(b"\0", name_start, min(len(raw), name_start + 260))
        require(end >= 0, "unterminated native PE import")
        name = raw[name_start:end].decode("ascii", "strict")
        require(name.lower().endswith(".dll") and all(ch.isalnum() or ch in "_.-" for ch in name),
                "unsafe native PE dependency name")
        output.append(name.casefold())
    raise ValueError("native PE imports lack terminator")


def system_dependency_paths(path):
    """Resolve the exact PE import closure through Windows' System32/API-set loader."""
    api, system = windows(), (Path(os.environ["SystemRoot"]) / "System32").resolve(strict=True)
    pending, visited, output, handles = [(Path(path), False)], set(), {}, []
    try:
        while pending:
            current, is_system = pending.pop()
            key = str(current).casefold()
            if key in visited:
                continue
            visited.add(key)
            require(len(visited) <= 256, "native dependency closure exceeds bound")
            for name in pe_imports(current, system_delays=is_system):
                module = api.LoadLibraryExW(name, None, 0x800)
                require(module, "System32 native dependency unavailable")
                handles.append(module)
                buffer = C.create_unicode_buffer(32768)
                size = api.GetModuleFileNameW(module, buffer, len(buffer))
                require(0 < size < len(buffer), "native dependency mapped path unavailable")
                resolved = Path(buffer.value).resolve(strict=True)
                require(resolved.is_relative_to(system), "native dependency escaped System32")
                if name in output:
                    require(output[name] == resolved, "native dependency resolution changed")
                output[name] = resolved
                pending.append((resolved, True))
        return output
    finally:
        for module in reversed(handles):
            require(api.FreeLibrary(module), "native dependency module release refused")


def validate_record(record):
    exact_fields(record, {"schema", "directory", "members", "receipt_sha256", "abi", "recipe", "source_head"},
                 "native record fields differ")
    require(record["schema"] == "softqp.generation-native/1" and record["directory"] == "generation-native"
            and record["abi"] == ABI, "native record schema or ABI differs")
    exact_fields(record["members"], {"census.dll", "build-receipt.json"}, "native member set differs")
    for member in record["members"].values():
        exact_fields(member, {"bytes", "sha256"}, "native member identity fields differ")
        require(type(member["bytes"]) is int and 0 < member["bytes"] <= 64 * 2**20
                and type(member["sha256"]) is str and len(member["sha256"]) == 64
                and all(ch in "0123456789abcdef" for ch in member["sha256"]), "native member identity invalid")
    require(record["receipt_sha256"] == record["members"]["build-receipt.json"]["sha256"],
            "native receipt identity differs")
    require(type(record["source_head"]) is str and len(record["source_head"]) == 40
            and all(ch in "0123456789abcdef" for ch in record["source_head"]), "native source head invalid")
    exact_fields(record["recipe"], {"path", "blob", "bytes", "sha256"}, "native recipe fields differ")
    require(record["recipe"]["path"] == "environments/method-extension-scientific/native_metadata/build.py",
            "native recipe path differs")



def hex_value(value, digits):
    return type(value) is str and len(value) == digits and all(c in "0123456789abcdef" for c in value)


def file_record(value, extra, message):
    exact_fields(value, {"path", "bytes", "sha256", *extra}, message)
    require(type(value["path"]) is str and value["path"] and type(value["bytes"]) is int
            and 0 < value["bytes"] <= 2**32 and hex_value(value["sha256"], 64), message)


def microsoft_signature(value):
    exact_fields(value, {"status", "publisher", "thumbprint", "version"}, "native signature fields differ")
    require(value["status"] == "Valid" and type(value["publisher"]) is str and "Microsoft" in value["publisher"]
            and type(value["thumbprint"]) is str and value["thumbprint"]
            and type(value["version"]) is str and value["version"], "native signature classification differs")



def lexical_absolute(value):
    require(type(value) is str and value, "native path field must be text")
    path = Path(value)
    require(path.is_absolute() and len(path.drive) == 2 and path.drive[1] == ":"
            and all(part not in (".", "..") and part.rstrip(" .") == part
                    and not any(ch in part for ch in '<>:"|?*\x00') for part in path.parts[1:]),
            "native path field is not exact local absolute syntax")
    return path


def recipe_paths(compiler, sdk_root, sdk_version):
    compiler, sdk_root = Path(compiler), Path(sdk_root)
    require(compiler.name.casefold() == "cl.exe" and compiler.parent.name.casefold() == "x64"
            and compiler.parent.parent.name.casefold() == "hostx64", "native compiler location differs")
    require(type(sdk_version) is str and len(sdk_version.split(".")) == 4
            and all(part.isdecimal() and part.isascii() for part in sdk_version.split(".")),
            "native SDK version syntax differs")
    msvc = compiler.parent.parents[2]
    includes = [msvc / "include", sdk_root / "Include" / sdk_version / "ucrt",
                sdk_root / "Include" / sdk_version / "shared", sdk_root / "Include" / sdk_version / "um"]
    libraries = [msvc / "lib/x64", sdk_root / "Lib" / sdk_version / "ucrt/x64",
                 sdk_root / "Lib" / sdk_version / "um/x64"]
    return includes, libraries


def compile_command(compiler, sdk_root, sdk_version, product, scratch):
    compiler, product, scratch = Path(compiler), Path(product), Path(scratch)
    includes, libraries = recipe_paths(compiler, sdk_root, sdk_version)
    command = [str(compiler), "/nologo", "/TC", "/std:c11", "/LD", "/MT", "/O2", "/W4", "/WX",
               "/Brepro", "/showIncludes", "/sourceDependencies", str(scratch / "source-dependencies.json")]
    command += ["/I" + str(p) for p in includes]
    command += ["/Fo" + str(scratch / "scan.obj"), "/Fe" + str(scratch / "generation-native/census.dll"),
                str(product / "environments/method-extension-scientific/native_metadata/scan.c"),
                "/link", "/INCREMENTAL:NO", "/MACHINE:X64", "/DYNAMICBASE", "/NXCOMPAT", "/VERBOSE:LIB",
                "/IMPLIB:" + str(scratch / "census.lib")]
    command += ["/LIBPATH:" + str(p) for p in libraries]
    command += [str(libraries[-1] / "kernel32.lib")]
    return command


def validate_receipt(receipt, record):
    exact_fields(receipt, {"schema", "source_head", "inputs", "toolchain", "command", "dependencies", "output", "abi"},
                 "native build receipt fields differ")
    require(receipt["schema"] == "softqp.generation-native-build/1"
            and receipt["source_head"] == record["source_head"] and receipt["abi"] == abi_record()
            and receipt["output"] == record["members"]["census.dll"], "native receipt binding differs")
    inputs = receipt["inputs"]
    require(type(inputs) is list and 4 <= len(inputs) <= 30000, "native input inventory shape differs")
    prefix = "environments/method-extension-scientific/native_metadata/"
    expected_source = {prefix + name for name in ("scan.c", "scan.h", "build.py", "loader.py")}
    source, names = {}, []
    for row in inputs:
        require(type(row) is dict and type(row.get("path")) is str, "native input row malformed")
        names.append(row["path"].casefold())
        if row["path"] in expected_source:
            file_record(row, {"blob"}, "native source input fields differ")
            require(hex_value(row["blob"], 40), "native source blob differs")
            source[row["path"]] = row
        else:
            file_record(row, {"kind"}, "native SDK/library input fields differ")
            require(row["kind"] in ("header", "static-library") and Path(row["path"]).is_absolute(),
                    "native external input classification differs")
    require(names == sorted(names) and len(names) == len(set(names)) and set(source) == expected_source,
            "native input ordering or committed source alphabet differs")
    require(source[prefix + "build.py"] == record["recipe"]
            and source[prefix + "loader.py"]["sha256"] == digest(_MODULE_BYTES),
            "native loaded recipe/consumer source differs")
    toolchain = receipt["toolchain"]
    exact_fields(toolchain, {"architecture", "compiler", "linker", "components", "preheld_inputs_sha256", "sdk", "source_root"},
                 "native toolchain fields differ")
    require(toolchain["architecture"] == "x64" and hex_value(toolchain["preheld_inputs_sha256"], 64),
            "native toolchain architecture or inventory digest differs")
    for kind, filename in (("compiler", "cl.exe"), ("linker", "link.exe")):
        row = toolchain[kind]
        file_record(row, {"version", "signature"}, "native tool identity fields differ")
        require(Path(row["path"]).is_absolute() and Path(row["path"]).name.casefold() == filename
                and type(row["version"]) is str and row["version"], "native tool path/version differs")
        microsoft_signature(row["signature"])
        require(row["version"] == row["signature"]["version"], "native tool version receipt differs")
    compiler = lexical_absolute(toolchain["compiler"]["path"])
    source_root = lexical_absolute(toolchain["source_root"])
    exact_fields(toolchain["sdk"], {"root", "version"}, "native SDK configuration fields differ")
    sdk_root = lexical_absolute(toolchain["sdk"]["root"])
    include_roots, library_roots = recipe_paths(compiler, sdk_root, toolchain["sdk"]["version"])
    require(Path(toolchain["linker"]["path"]).parent == compiler.parent, "native linker/compiler roots differ")
    for row in inputs:
        if "kind" in row:
            path = lexical_absolute(row["path"])
            roots = library_roots if row["kind"] == "static-library" else include_roots
            require(any(path.is_relative_to(root) and path != root for root in roots),
                    "native SDK/static input lies outside declared recipe roots")
    components = toolchain["components"]
    require(type(components) is list and 2 <= len(components) <= 30000, "native tool components malformed")
    component_names = []
    for row in components:
        file_record(row, set(), "native tool component fields differ")
        path = Path(row["path"])
        require(path.is_absolute() and path.is_relative_to(compiler.parent), "native tool component escaped root")
        component_names.append(str(path).casefold())
    require(component_names == sorted(component_names) and len(component_names) == len(set(component_names)),
            "native tool component ordering differs")
    for kind in ("compiler", "linker"):
        row = toolchain[kind]
        require({k: row[k] for k in ("path", "bytes", "sha256")} in components,
                "native compiler/linker component is unbound")
    command = receipt["command"]
    exact_fields(command, {"argv", "environment", "working_directory", "build_seconds"}, "native command fields differ")
    require(type(command["argv"]) is list and 1 <= len(command["argv"]) <= 128
            and all(type(a) is str and 0 < len(a) <= 32768 for a in command["argv"])
            and command["argv"][0] == str(compiler), "native literal command invalid")
    work = lexical_absolute(command["working_directory"])
    require(command["argv"] == compile_command(compiler, sdk_root, toolchain["sdk"]["version"], source_root, work),
            "native ordered recipe command differs")
    env = command["environment"]
    exact_fields(env, {"SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "VSLANG"}, "native environment fields differ")
    require(all(type(v) is str and v for v in env.values()) and env["SystemRoot"] == env["WINDIR"]
            and env["VSLANG"] == "1033" and env["TEMP"] == env["TMP"] == command["working_directory"]
            and env["PATH"] == os.pathsep.join(map(str, (compiler.parent, Path(env["SystemRoot"]) / "System32")))
            and type(command["build_seconds"]) in (int, float) and math.isfinite(command["build_seconds"])
            and command["build_seconds"] >= 0, "native environment or measured build duration differs")



class Binding:
    """An admitted two-file subtree; capability lifetime ends synchronously on close."""
    def __init__(self, profile, record, *, expected_record_sha256):
        validate_record(record)
        require(type(expected_record_sha256) is str and digest(canonical(record)) == expected_record_sha256,
                "independently expected native record differs")
        root = Path(profile) / record["directory"]
        require(root.is_absolute() and root.resolve(strict=True).parts == root.parts, "native subtree path differs")
        require({p.name for p in root.iterdir()} == set(record["members"]), "native subtree inventory differs")
        self.stack, self.closed, self.lock = ExitStack(), False, threading.Lock()
        self.modules = []
        try:
            self.root, self.record = root, json.loads(canonical(record))
            api = windows()
            directory = api.CreateFileW(str(root), 0x80000000, 1, None, 3, 0x02200000, None)
            require(directory != C.c_void_p(-1).value, "native subtree directory custody unavailable")
            self.stack.callback(api.CloseHandle, directory)
            self.files = {name: self.stack.enter_context(HeldFile(root / name)) for name in record["members"]}
            require(all(self.files[name].record == expected for name, expected in record["members"].items()),
                    "native member bytes differ")
            raw = (root / "build-receipt.json").read_bytes()
            receipt = json.loads(raw)
            require(canonical(receipt) == raw, "native build receipt is noncanonical")
            validate_receipt(receipt, record)
            dependencies = system_dependency_paths(root / "census.dll")
            require(type(receipt["dependencies"]) is list
                    and [r["name"] for r in receipt["dependencies"]] == sorted(dependencies), "native dependency set differs")
            self.dependencies = []
            dependency_files = {}
            for row in receipt["dependencies"]:
                exact_fields(row, {"name", "class", "path", "bytes", "sha256", "signature"}, "native dependency fields differ")
                microsoft_signature(row["signature"])
                require(row["class"] == "windows-system32" and Path(row["path"]) == dependencies[row["name"]],
                        "native dependency mapped identity differs")
                key = str(Path(row["path"])).casefold()
                if key not in dependency_files:
                    dependency_files[key] = self.stack.enter_context(HeldFile(Path(row["path"])))
                    self.dependencies.append(dependency_files[key])
                held = dependency_files[key]
                require(held.record == {k: row[k] for k in ("bytes", "sha256")}, "native dependency bytes differ")
            self.receipt = receipt
            _BINDINGS[self] = expected_record_sha256
        except BaseException:
            self.stack.close()
            self.closed = True
            raise

    def recheck(self):
        require(not self.closed and _BINDINGS.get(self) == digest(canonical(self.record)), "native capability closed or foreign")
        require({p.name for p in self.root.iterdir()} == set(self.record["members"]), "native subtree inventory changed")
        for held in (*self.files.values(), *self.dependencies):
            held.recheck()

    def recheck_held(self):
        require(not self.closed and _BINDINGS.get(self) == digest(canonical(self.record)), "native capability closed or foreign")
        require({p.name for p in self.root.iterdir()} == set(self.record["members"]), "native subtree inventory changed")
        for held in (*self.files.values(), *self.dependencies):
            held.recheck_held()

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                _BINDINGS.pop(self, None)
                try:
                    for module in reversed(self.modules):
                        require(windows().FreeLibrary(module._handle), "native module release refused")
                        module._handle = 0
                    self.modules.clear()
                finally:
                    self.stack.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Census:
    def __init__(self, binding):
        require(type(binding) is Binding, "actual native capability required")
        self.binding = binding
        with binding.lock:
            binding.recheck()
            path = binding.root / "census.dll"
            # Absolute leaf and System32 imports only; no cwd/PATH fallback.
            dll = C.CDLL(str(path), winmode=0x800)
            try:
                api = windows()
                actual = C.create_unicode_buffer(32768)
                length = api.GetModuleFileNameW(dll._handle, actual, len(actual))
                require(0 < length < len(actual) and Path(actual.value) == path, "loaded native module path differs")
                serial = dll.softqp_metadata_census_v2
                serial.argtypes, serial.restype = [C.POINTER(Request), C.POINTER(Result)], C.c_int32
                self.serial = serial
                function = dll.softqp_metadata_parallel_census_v2
                function.argtypes, function.restype = [C.POINTER(Request), C.POINTER(Result)], C.c_int32
                compare = dll.softqp_metadata_compare_v2
                compare.argtypes = [C.POINTER(Request), C.c_char_p, C.c_uint64, C.POINTER(Result)]
                compare.restype = C.c_int32
                self.compare = compare
                self.dll, self.function = dll, function
                binding.modules.append(dll)
            except BaseException:
                windows().FreeLibrary(dll._handle)
                dll._handle = 0
                raise
        self.query([], {})

    def query(self, held, namespaces, *, entry_capacity=None, name_capacity=None):
        """Compare actual held metadata and reconcile complete strict-decoded namespaces.

        `held` contains existing policy3 Held records; original fresh SHA reads are
        outside this pure metadata leaf and remain mandatory in the caller.
        """
        binding = self.binding
        with binding.lock:
            binding.recheck()
            rows = tuple(held)
            require(len(rows) <= MAX_OBJECTS, "native object count exceeds bound")
            require(all(type(r.handle) is int and r.handle > 0 for r in rows), "native handle is invalid")
            index = {r.path: i for i, r in enumerate(rows)}
            require(len(index) == len(rows), "native held path aliases")
            directories = {i: namespaces[r.path] for i, r in enumerate(rows) if r.directory}
            require(set(namespaces) == {rows[i].path for i in directories}, "native namespace parent set differs")
            expected_count = sum(len(v) for v in directories.values())
            expected_bytes = sum(len(name.encode("utf-16-le", "strict")) for v in directories.values() for name in v)
            capacity = min(MAX_OBJECTS, expected_count + 16) if entry_capacity is None else entry_capacity
            names_size = min(MAX_NAME_BYTES, expected_bytes + 4096) if name_capacity is None else name_capacity
            require(type(capacity) is int and 0 <= capacity <= MAX_OBJECTS
                    and type(names_size) is int and 0 <= names_size <= MAX_NAME_BYTES, "native namespace capacity invalid")
            objects = (Object * len(rows))()
            for i, row in enumerate(rows):
                require(type(row.directory) is bool and type(row.size) is int and 0 <= row.size <= 8 * 2**30,
                        "native expected object type or EOF invalid")
                volume, identity = row.identity
                require(type(volume) is int and 0 <= volume < 2**64 and type(identity) is int and 0 <= identity < 2**128,
                        "native expected full identity invalid")
                objects[i] = Object(row.handle, volume, (C.c_ubyte * 16).from_buffer_copy(identity.to_bytes(16, "little")),
                                    row.size, *row.basic[:3], row.basic[3], 1, int(row.directory), 0)
            for values in directories.values():
                require(all(type(v[0]) is int and 0 <= v[0] < 2**64 for v in values.values()),
                        "unsupported generation native directory identity")
            directory_rows = (Directory * len(directories))()
            entries = (Name * capacity)()
            names = C.create_string_buffer(names_size)
            request = Request(MAGIC, 2, C.sizeof(Request), C.sizeof(Object), 64, 0, 0, 0,
                              len(rows), C.addressof(objects), C.addressof(directory_rows), len(directories),
                              C.addressof(entries), capacity, C.addressof(names), names_size)
            result = Result()
            status = self.function(C.byref(request), C.byref(result))
            require((result.magic, result.version, result.header_bytes, result.entry_bytes, result.pointer_bits, result.flags)
                    == (MAGIC, 2, C.sizeof(Result), 80, 64, 0), "native result ABI differs")
            require(status == result.status == 0 and result.winerror == 0 and result.failed_index == 2**64 - 1,
                    f"native observation refused status={status}/{result.status} winerror={result.winerror} index={result.failed_index}")
            require(result.visited_objects == len(rows) and result.visited_directories == len(directories)
                    and result.namespace_entries <= capacity and result.name_bytes <= names_size,
                    "native partial visit or output bound")
            # Copy ONLY the complete actually returned blob, ONCE. Accessing
            # names.raw inside the entry loop copies the entire capacity for
            # every name, even when most of that capacity is unused.
            name_blob = C.string_at(C.addressof(names), result.name_bytes)
            slice_copies = slice_bytes = slice_object_bytes = decoded_bytes = 0
            value_tuple_bytes = inner_dict_bytes = folded_peak_bytes = 0
            actual, consumed, byte_count = {}, 0, 0
            for d in directory_rows:
                require(d.parent_index in directories and d.parent_index not in actual
                        and d.first_entry == consumed and d.entry_count <= result.namespace_entries - consumed,
                        "native directory output range differs")
                values, folded, local_bytes = {}, set(), 0
                for n in entries[d.first_entry:d.first_entry + d.entry_count]:
                    require(n.parent_index == d.parent_index and n.name_offset == byte_count
                            and n.name_bytes % 2 == 0 and n.name_bytes <= result.name_bytes - byte_count,
                            "native name output range differs")
                    raw_name = name_blob[byte_count:byte_count + n.name_bytes]
                    if raw_name is not name_blob:
                        slice_copies += 1
                        slice_bytes += len(raw_name)
                        slice_object_bytes += sys.getsizeof(raw_name)
                    name = raw_name.decode("utf-16-le", "strict")
                    decoded_bytes += sys.getsizeof(name)
                    require(name not in (".", "..") and name.casefold() not in folded and not n.attributes & 0x400,
                            "native namespace alias or reparse")
                    folded.add(name.casefold())
                    values[name] = (n.file_id, n.eof, n.attributes)
                    value_tuple_bytes += sys.getsizeof(values[name])
                    consumed += 1
                    byte_count += n.name_bytes
                    local_bytes += n.name_bytes
                require(local_bytes == d.name_bytes, "native directory name byte count differs")
                inner_dict_bytes += sys.getsizeof(values)
                folded_peak_bytes = max(folded_peak_bytes, sys.getsizeof(folded)
                                        + sum(sys.getsizeof(name) for name in folded))
                actual[d.parent_index] = values
            require(consumed == result.namespace_entries and byte_count == result.name_bytes
                    and actual == directories, "native complete namespace differs")
            binding.recheck()
            marshal_bytes = C.sizeof(objects) + C.sizeof(directory_rows) + C.sizeof(entries) + names_size
            # These are observed byte counts/shallow footprints and cumulative
            # slice allocation volume, NOT process peak or a disjoint heap sum.
            # Row/path/baseline values remain borrowed, never cloned custody.
            marshalling = {
                "ctypes_buffer_bytes": marshal_bytes,
                "name_blob_copy_calls": 1,
                "name_blob_copied_bytes": len(name_blob),
                "name_blob_object_bytes": sys.getsizeof(name_blob),
                "entry_slice_count": consumed,
                "entry_slice_copy_calls": slice_copies,
                "entry_slice_copied_bytes": slice_bytes,
                "entry_slice_allocated_bytes_total": slice_object_bytes,
                "rows_tuple_bytes": sys.getsizeof(rows),
                "rows_tuple_reused": rows is held,
                "row_references": len(rows),
                "index_dict_bytes": sys.getsizeof(index),
                "index_value_bytes_upper": sum(sys.getsizeof(value) for value in index.values()),
                "index_path_references": len(index),
                "directory_index_dict_bytes": sys.getsizeof(directories),
                "directory_baseline_references": len(directories),
                "expected_utf16_temporary_payload_bytes": expected_bytes,
                "expected_utf16_temporary_objects": expected_count,
                "namespace_outer_dict_bytes": sys.getsizeof(actual),
                "namespace_inner_dict_bytes": inner_dict_bytes,
                "namespace_value_tuple_bytes": value_tuple_bytes,
                "decoded_name_object_bytes": decoded_bytes,
                "folded_set_peak_shallow_bytes": folded_peak_bytes,
            }
            return {"objects": result.visited_objects, "directories": result.visited_directories,
                    "entries": result.namespace_entries, "name_bytes": result.name_bytes, "queries": result.queries,
                    "marshal_bytes": marshal_bytes, "marshalling": marshalling}

    def query_verified(self, held, namespaces):
        """Compare every held object and exact admitted namespace in native code."""
        binding = self.binding
        with binding.lock:
            binding.recheck_held()
            rows = tuple(held)
            require(len(rows) <= MAX_OBJECTS and len({r.path for r in rows}) == len(rows),
                    "native held path inventory differs")
            require(set(namespaces) == {r.path for r in rows if r.directory},
                    "native namespace parent set differs")
            objects = (Object * len(rows))()
            encoded = []
            count = name_bytes = directories = 0
            for i, row in enumerate(rows):
                require(type(row.handle) is int and 0 < row.handle < 2**64, "native handle is invalid")
                require(type(row.directory) is bool and type(row.size) is int and 0 <= row.size <= 8 * 2**30,
                        "native expected object type or EOF invalid")
                volume, identity = row.identity
                require(type(volume) is int and 0 <= volume < 2**64 and type(identity) is int
                        and 0 <= identity < 2**128, "native expected full identity invalid")
                objects[i] = Object(row.handle, volume, (C.c_ubyte * 16).from_buffer_copy(identity.to_bytes(16, "little")),
                                    row.size, *row.basic[:3], row.basic[3], 1, int(row.directory), 0)
                if row.directory:
                    directories += 1
                    folded = set()
                    for name, (file_id, eof, attrs) in namespaces[row.path].items():
                        require(type(name) is str and 0 < len(name) <= 255 and name not in (".", "..")
                                and name.casefold() not in folded and type(attrs) is int and 0 <= attrs < 2**32
                                and not attrs & 0x400 and type(file_id) is int and 0 <= file_id < 2**64
                                and type(eof) is int and 0 <= eof <= 8 * 2**30,
                                "native expected namespace alias or identity differs")
                        raw = _expected_entry(i, name, file_id, eof, attrs)
                        count += 1
                        name_bytes += len(raw) - 32
                        require(count + 16 <= MAX_OBJECTS and name_bytes + 4096 <= MAX_NAME_BYTES,
                                "native expected namespace exceeds bound")
                        folded.add(name.casefold())
                        encoded.append(raw)
            require(count <= MAX_OBJECTS and name_bytes <= MAX_NAME_BYTES, "native expected namespace exceeds bound")
            expected = b"".join(encoded)
            d = (Directory * directories)()
            e = (Name * (count + 16))()
            n = C.create_string_buffer(name_bytes + 4096)
            require(count + 16 <= MAX_OBJECTS and name_bytes + 4096 <= MAX_NAME_BYTES,
                    "native output capacity exceeds bound")
            request = Request(MAGIC, 2, C.sizeof(Request), C.sizeof(Object), 64, 0, 0, 0,
                              len(rows), C.addressof(objects), C.addressof(d), directories,
                              C.addressof(e), count + 16, C.addressof(n), name_bytes + 4096)
            result = Result()
            status = self.compare(C.byref(request), expected, len(expected), C.byref(result))
            require((result.magic, result.version, result.header_bytes, result.entry_bytes, result.pointer_bits, result.flags)
                    == (MAGIC, 2, C.sizeof(Result), 80, 64, 0), "native result ABI differs")
            require(status == result.status == 0 and result.winerror == 0 and result.failed_index == 2**64 - 1,
                    f"native observation refused status={status}/{result.status} winerror={result.winerror}")
            require(result.visited_objects == len(rows) and result.visited_directories == directories
                    and result.namespace_entries == count and result.name_bytes == name_bytes,
                    "native partial namespace observation")
            binding.recheck_held()
            return dict(objects=result.visited_objects, directories=result.visited_directories,
                        entries=result.namespace_entries, name_bytes=result.name_bytes, queries=result.queries)


def _expected_name(name, file_id, eof, attrs):
    raw = name.encode("utf-16-le", "strict")
    require(0 < len(raw) <= 510, "native namespace name exceeds NTFS component bound")
    return struct.pack("<QqII", file_id, eof, attrs, len(raw)) + raw


@lru_cache(maxsize=100000, typed=True)
def _expected_entry(parent_index, name, file_id, eof, attrs):
    """Cache immutable wire bytes after the caller validates each field."""
    return struct.pack("<Q", parent_index) + _expected_name(name, file_id, eof, attrs)
