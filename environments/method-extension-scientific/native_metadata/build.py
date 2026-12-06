"""Build the exact source-bound metadata artifact into a NEW external directory.

No distribution is declared. The caller's later independently admitted profile
pins the returned record; this producer does not grant scientific authority.
"""
from __future__ import annotations

from contextlib import ExitStack
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parent
RELATIVE = "environments/method-extension-scientific/native_metadata/"
FILES = tuple(RELATIVE + name for name in ("scan.c", "scan.h", "build.py", "loader.py"))
_MODULE_BYTES = Path(__file__).read_bytes()


def leaf():
    spec = importlib.util.spec_from_file_location("softqp_native_build_loader", ROOT / "loader.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


L = leaf()


def git(root, *args):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                            capture_output=True, check=False, timeout=30)
    L.require(result.returncode == 0, "native literal Git input unavailable")
    return result.stdout


def source_inputs(product, stack):
    product = Path(product).resolve(strict=True)
    head = git(product, "rev-parse", "HEAD^{commit}").decode().strip()
    rows, held = [], {}
    for relative in FILES:
        literal = git(product, "show", head + ":" + relative)
        handle = stack.enter_context(L.HeldFile(product / relative))
        L.require(handle.record == {"bytes": len(literal), "sha256": L.digest(literal)},
                  "native source differs from literal committed input")
        row = dict(path=relative, blob=git(product, "rev-parse", head + ":" + relative).decode().strip(),
                   **handle.record)
        rows.append(row)
        held[str(handle.path).casefold()] = handle
    L.require(_MODULE_BYTES == git(product, "show", head + ":" + RELATIVE + "build.py")
              and L._MODULE_BYTES == git(product, "show", head + ":" + RELATIVE + "loader.py"),
              "loaded native build/consumer code differs from committed source")
    return head, rows, held


def signature(path, scratch):
    executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = (
        "$s=Get-AuthenticodeSignature -LiteralPath $env:SOFTQP_NATIVE_SIGNATURE_FILE -ErrorAction Stop;"
        "$v=(Get-Item -LiteralPath $env:SOFTQP_NATIVE_SIGNATURE_FILE).VersionInfo.FileVersion;"
        "@{status=[string]$s.Status;publisher=$s.SignerCertificate.Subject;"
        "thumbprint=$s.SignerCertificate.Thumbprint;version=[string]$v}|ConvertTo-Json -Compress"
    )
    environment = {"SystemRoot": os.environ["SystemRoot"], "WINDIR": os.environ["SystemRoot"],
                   "PATH": str(executable.parent), "TEMP": str(scratch), "TMP": str(scratch),
                   "SOFTQP_NATIVE_SIGNATURE_FILE": str(path),
                   "PSModuleAnalysisCachePath": str(scratch / "powershell-module-cache")}
    result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-Command", command],
                            env=environment, capture_output=True, check=False, timeout=60)
    L.require(result.returncode == 0 and not result.stderr.strip(), "native signature query refused")
    value = json.loads(result.stdout)
    L.exact_fields(value, {"status", "publisher", "thumbprint", "version"}, "native signature fields differ")
    L.require(value["status"] == "Valid" and type(value["publisher"]) is str
              and "Microsoft" in value["publisher"], "native toolchain/system signature is not Microsoft Valid")
    return value


def all_files(root):
    L.require(root.is_absolute() and root.resolve(strict=True).parts == root.parts and root.is_dir(),
              "native toolchain root is not exact")
    result = []
    for parent, directories, files in os.walk(root):
        base = Path(parent)
        for name in (*directories, *files):
            item = base / name
            L.require(not getattr(item.lstat(), "st_file_attributes", 0) & 0x400, "native toolchain reparse refused")
        for name in files:
            item = base / name
            L.require(item.is_file(), "native toolchain nonregular member")
            result.append(item)
    L.require(len(result) <= 30000, "native toolchain inventory exceeds bound")
    return sorted(result, key=lambda p: str(p).casefold())


def checked_command(command, cwd, environment, log, *, timeout=180):
    started = time.monotonic()
    # File output is bounded after completion; watchdog timeout and a total output
    # cap prevent a compiler diagnostic flood from becoming an accepted artifact.
    with log.open("xb") as output:
        process = subprocess.Popen(command, cwd=cwd, env=environment, stdout=output, stderr=subprocess.STDOUT,
                                   creationflags=0x08000000)
        try:
            while process.poll() is None:
                if time.monotonic() - started > timeout or log.stat().st_size > 8 * 2**20:
                    raise TimeoutError("native compiler deadline or output bound exceeded")
                time.sleep(0.05)
            result = process.returncode
        except BaseException:
            subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                            "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=30)
            process.wait(timeout=30)
            raise
    L.require(log.stat().st_size <= 8 * 2**20, "native compiler output exceeds bound")
    L.require(result == 0, "native compiler/linker refused; retained log: " + str(log))
    return time.monotonic() - started



def used_libraries(text, *, import_library, held_paths):
    """Separate the one declared derived import-library output from actual inputs."""
    paths = {str(Path(p)).casefold() for p in
             re.findall(r"([A-Za-z]:[\\/][^\r\n]*?\.lib)(?=[\s:)(]|$)", text, re.I)}
    derived = str(Path(import_library)).casefold()
    inputs = paths - {derived}
    L.require(inputs and inputs <= set(held_paths), "linker searched an unexpected or unheld static library")
    return inputs



def admit_exact_path(value, *, fresh=False, directory=False):
    path = L.lexical_absolute(str(value))
    L.require(path.resolve(strict=not fresh).parts == path.parts, "native path resolution differs")
    for node in (path, *path.parents):
        if os.path.lexists(node):
            L.require(not getattr(node.lstat(), "st_file_attributes", 0) & 0x400
                      and not node.is_symlink(), "native path ancestor reparse or alias")
            if node != path:
                L.require(node.is_dir(), "native path ancestor is not a directory")
    if fresh:
        L.require(not os.path.lexists(path), "native path must be fresh")
    elif directory:
        L.require(path.is_dir(), "native required directory unavailable")
    else:
        L.require(path.is_file(), "native required file unavailable")
    return path


def admitted_paths(product, output, scratch, compiler, sdk_root):
    product = admit_exact_path(product, directory=True)
    compiler = admit_exact_path(compiler)
    sdk_root = admit_exact_path(sdk_root, directory=True)
    output = admit_exact_path(output, fresh=True)
    scratch = admit_exact_path(scratch, fresh=True)
    L.require(output.name == "generation-native", "native output subtree name differs")
    protected = (product, ROOT.parents[2], sdk_root, compiler.parent.parents[2])
    L.require(not any(a.is_relative_to(b) or b.is_relative_to(a)
                      for a in (output, scratch) for b in protected)
              and not output.is_relative_to(scratch) and not scratch.is_relative_to(output),
              "native output/scratch overlap protected roots")
    return product, output, scratch, compiler, sdk_root


def build(product, output, scratch, *, compiler, sdk_root, sdk_version):
    """Build from literal committed source; never modify an existing artifact/profile."""
    L.abi_record()
    L.require(os.name == "nt", "native build requires Windows")
    product, output, scratch, compiler, sdk_root = admitted_paths(product, output, scratch, compiler, sdk_root)
    toolbin = compiler.parent
    linker = admit_exact_path(toolbin / "link.exe")
    includes, libraries = L.recipe_paths(compiler, sdk_root, sdk_version)
    for path in (*includes, *libraries):
        admit_exact_path(path, directory=True)
    started = time.monotonic()
    with ExitStack() as stack:
        # No output creation precedes exact path AND literal source admission.
        head, sources, held = source_inputs(product, stack)
        scratch.mkdir(parents=True)
        stage = scratch / "generation-native"
        stage.mkdir()
        tool_files = all_files(toolbin)
        header_files = [p for root in includes for p in all_files(root)]
        library_files = [p for root in libraries for p in all_files(root) if p.suffix.casefold() == ".lib"]
        for path in (*tool_files, *header_files, *library_files):
            key = str(path).casefold()
            if key not in held:
                held[key] = stack.enter_context(L.HeldFile(path))
        tool_rows = [dict(path=str(p), **held[str(p).casefold()].record) for p in tool_files]
        compiler_signature, linker_signature = signature(compiler, scratch), signature(linker, scratch)
        system = Path(os.environ["SystemRoot"])
        environment = {"SystemRoot": str(system), "WINDIR": str(system),
                       "PATH": os.pathsep.join(map(str, (toolbin, system / "System32"))),
                       "TEMP": str(scratch), "TMP": str(scratch), "VSLANG": "1033"}
        # No ambient CL/_CL_/LINK/INCLUDE/LIB/PATH additions or user flags survive.
        command = L.compile_command(compiler, sdk_root, sdk_version, product, scratch)
        preheld_rows = sorted((dict(path=str(h.path), **h.record) for h in held.values()),
                              key=lambda r: r["path"].casefold())
        (scratch / "preheld-inputs.json").write_bytes(L.canonical(preheld_rows))
        build_seconds = checked_command(command, scratch, environment, scratch / "compiler.log")
        text = (scratch / "compiler.log").read_text(encoding="utf-8", errors="replace")
        dependency_file = scratch / "source-dependencies.json"
        L.require(dependency_file.stat().st_size <= 2 * 2**20, "native source dependency output exceeds bound")
        dependencies = json.loads(dependency_file.read_text(encoding="utf-8-sig"))["Data"]
        actual_headers = {str(Path(p)).casefold() for p in dependencies["Includes"]}
        shown_headers = {str(Path(p.strip())).casefold() for p in
                         re.findall(r"([A-Za-z]:[\\/][^\r\n]*?\.[hH])\s*$", text, re.M)}
        L.require(actual_headers == shown_headers and actual_headers <= held.keys(),
                  "compiler included an unexpected or unheld input")
        lib_paths = used_libraries(text, import_library=scratch / "census.lib", held_paths=held.keys())
        used = []
        for key in sorted(actual_headers | lib_paths):
            handle = held[key]
            if any(handle.path == product / relative for relative in FILES):
                continue
            used.append(dict(path=str(handle.path), kind="static-library" if key in lib_paths else "header",
                             **handle.record))
        # Parse/resolve the real output PE import closure, holding every concrete
        # System32 file before its byte/signature records are accepted.
        dependency_paths = L.system_dependency_paths(stage / "census.dll")
        dependency_rows, dependency_files, signature_rows = [], {}, {}
        for name, path in sorted(dependency_paths.items()):
            key = str(path).casefold()
            if key not in dependency_files:
                dependency_files[key] = stack.enter_context(L.HeldFile(path))
                signature_rows[key] = signature(path, scratch)
            dependency_rows.append(dict(name=name, **{"class": "windows-system32"}, path=str(path),
                                        **dependency_files[key].record, signature=signature_rows[key]))
        dll = stack.enter_context(L.HeldFile(stage / "census.dll"))
        recipe = next(row for row in sources if row["path"].endswith("/build.py"))
        receipt = {"schema": "softqp.generation-native-build/1", "source_head": head,
                   "inputs": sorted(sources + used, key=lambda r: r["path"].casefold()),
                   "toolchain": {"architecture": "x64", "source_root": str(product),
                       "sdk": {"root": str(sdk_root), "version": sdk_version}, "compiler": dict(path=str(compiler),
                       **held[str(compiler).casefold()].record, version=compiler_signature["version"],
                       signature=compiler_signature), "linker": dict(path=str(linker),
                       **held[str(linker).casefold()].record, version=linker_signature["version"],
                       signature=linker_signature), "components": tool_rows,
                       "preheld_inputs_sha256": L.digest(L.canonical(preheld_rows))},
                   "command": {"argv": command, "environment": environment, "working_directory": str(scratch),
                               "build_seconds": build_seconds}, "dependencies": dependency_rows,
                   "output": dll.record, "abi": L.abi_record()}
        raw = L.canonical(receipt)
        (stage / "build-receipt.json").write_bytes(raw)
        receipt_file = stack.enter_context(L.HeldFile(stage / "build-receipt.json"))
        L.require({p.name for p in stage.iterdir()} == {"census.dll", "build-receipt.json"}
                  and receipt_file.record == {"bytes": len(raw), "sha256": L.digest(raw)},
                  "native staged member set or receipt differs")
        record = {"schema": "softqp.generation-native/1", "directory": "generation-native",
                  "members": {"census.dll": dll.record, "build-receipt.json": {"bytes": len(raw), "sha256": L.digest(raw)}},
                  "receipt_sha256": L.digest(raw), "abi": L.ABI, "recipe": recipe, "source_head": head}
        for handle in (*held.values(), *dependency_files.values()):
            handle.recheck()
        dll.recheck()
        L.require(git(product, "rev-parse", "HEAD^{commit}").decode().strip() == head,
                  "native source head changed during build")
        L.validate_record(record)
        # Close this producer's output read handle before the atomic directory move.
        receipt_file.recheck()
        dll.close()
        receipt_file.close()
        output.parent.mkdir(parents=True, exist_ok=True)
        stage.rename(output)
    return {"record": record, "record_sha256": L.digest(L.canonical(record)),
            "seconds": time.monotonic() - started, "preheld_inputs": len(held),
            "scratch": str(scratch), "output": str(output)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("product", "output", "scratch", "compiler", "sdk-root", "sdk-version"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    value = build(args.product, args.output, args.scratch, compiler=args.compiler,
                  sdk_root=args.sdk_root, sdk_version=args.sdk_version)
    print(json.dumps(value, indent=2))


if __name__ == "__main__":
    main()
