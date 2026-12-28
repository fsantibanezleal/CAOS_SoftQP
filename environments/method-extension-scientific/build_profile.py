"""Build a candidate profile from exact public wheels and an owned installation."""
import importlib.metadata as metadata
import argparse
import importlib.util
from pathlib import Path
import json
import runpy
import shutil
import subprocess
import sys
import secrets
import os
import re
import stat
from zipfile import ZipFile

from custody import encode, inventory, require, sha

BASELINE_SHA = "a4bfa531f8af72412cc6bfbaacf57e0cd3d9545a481a780a5caba96448629f3d"
ADDITIONS = {
    "jsonschema": "jsonschema/__init__.py",
    "jsonschema-specifications": "jsonschema_specifications/__init__.py",
    "referencing": "referencing/__init__.py",
    "rpds-py": "rpds/__init__.py",
}
DERIVED_MODULE = "torch_geometric.nn.conv.le_conv_LEConv_propagate"
DERIVED_RECIPE_FILES = (
    "Lib/site-packages/torch_geometric/nn/conv/le_conv.py",
    "Lib/site-packages/torch_geometric/nn/conv/message_passing.py",
    "Lib/site-packages/torch_geometric/nn/conv/propagate.jinja",
    "Lib/site-packages/torch_geometric/template.py",
)


def _checked_bytes(path, limit=2 * 1024 * 1024):
    require(isinstance(path, Path) and path.is_absolute()
            and path.resolve(strict=True).parts == path.parts, "receipt path must be exact and absolute")
    for component in (*reversed(path.parents), path):
        facts = component.lstat()
        require(not stat.S_ISLNK(facts.st_mode)
                and not getattr(facts, "st_file_attributes", 0) & 0x400, "receipt path alias")
    facts = path.stat()
    require(stat.S_ISREG(facts.st_mode) and facts.st_nlink == 1 and facts.st_size <= limit,
            "receipt file alias or size limit")
    raw = path.read_bytes()
    require(len(raw) == facts.st_size, "receipt file changed while reading")
    return raw


def _pinned_json(path, expected):
    require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
            "independent receipt SHA256 required")
    raw = _checked_bytes(path)
    require(sha(raw) == expected, "independently pinned receipt differs")
    value = json.loads(raw)
    require(isinstance(value, dict), "receipt must be an object")
    return value, raw


def _authenticode(path):
    require(os.name == "nt", "host-native signature admission requires Windows")
    executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    require(executable.is_absolute() and executable.is_file(), "system signature verifier is unavailable")
    command = (
        "$softqpSignature=Get-AuthenticodeSignature -LiteralPath $env:SOFTQP_RECEIPT_HOST -ErrorAction Stop; "
        "@{status=[string]$softqpSignature.Status;publisher=$softqpSignature.SignerCertificate.Subject;"
        "thumbprint=$softqpSignature.SignerCertificate.Thumbprint}|ConvertTo-Json -Compress"
    )
    # PowerShell 7 exports a module path incompatible with Windows PowerShell's
    # security module. Let the fixed system executable construct its own path.
    environment = {key: value for key, value in os.environ.items()
                   if key.casefold() not in {"psmodulepath", "psmoduleanalysiscachepath"}}
    environment["SOFTQP_RECEIPT_HOST"] = str(path)
    result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-Command", command],
        env=environment, capture_output=True, text=True,
        timeout=30, check=True)
    require(not result.stderr.strip(), "system signature verifier reported an error")
    return json.loads(result.stdout)


def validate_receipts(*, runtime, host_receipt=None, host_receipt_sha256=None,
                      derived_receipt=None, derived_receipt_sha256=None,
                      derived_profile=None, derived_profile_sha256=None, derived_source=None):
    """Revalidate reviewed code identities, never issue scientific approval."""
    host, host_raw = _pinned_json(host_receipt, host_receipt_sha256)
    require(set(host) == {"bytes", "path", "publisher", "sha256", "status", "thumbprint"},
            "host-native receipt fields differ")
    require(isinstance(host["path"], str), "host-native path must be text")
    host_path = Path(host["path"])
    host_bytes = _checked_bytes(host_path)
    require(host_path.name.casefold() == "mpoav.dll" and host["status"] == "Valid"
            and isinstance(host["publisher"], str)
            and host["publisher"].startswith("CN=Microsoft Windows, O=Microsoft Corporation,")
            and type(host["bytes"]) is int and host["bytes"] == len(host_bytes)
            and host["sha256"] == sha(host_bytes), "host-native bytes or signature receipt differ")
    signature = _authenticode(host_path)
    require(signature == {key: host[key] for key in ("status", "publisher", "thumbprint")}
            and _checked_bytes(host_path) == host_bytes, "fresh host-native signature differs")
    reviewed, reviewed_raw = _pinned_json(derived_profile, derived_profile_sha256)
    derived = reviewed.get("scientific_runtime", {}).get("derived_python", {})
    require(isinstance(derived, dict) and set(derived) == {DERIVED_MODULE},
            "reviewed derived module scope differs")
    declaration = derived[DERIVED_MODULE]
    require(isinstance(declaration, dict) and set(declaration) == {"identity", "recipe"}
            and isinstance(declaration["recipe"], dict)
            and set(declaration["recipe"]) == set(DERIVED_RECIPE_FILES),
            "reviewed four-file recipe differs")
    identity = declaration["identity"]
    require(isinstance(identity, list) and len(identity) == 2 and type(identity[0]) is int
            and isinstance(identity[1], str) and re.fullmatch(r"[0-9a-f]{64}", identity[1]),
            "reviewed render identity is invalid")
    for relative, fingerprint in declaration["recipe"].items():
        require(isinstance(fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", fingerprint)
                and sha(_checked_bytes(runtime / relative)) == fingerprint,
                "installed derived recipe bytes differ")
    generated = _checked_bytes(derived_source)
    require(declaration["identity"] == [len(generated), sha(generated)],
            "reviewed generated source differs")
    receipt, derived_raw = _pinned_json(derived_receipt, derived_receipt_sha256)
    observations = receipt.get("observed")
    require(receipt.get("recipe_only_excluded_software_control") is True
            and receipt.get("torch") == "2.15.0+cpu"
            and isinstance(observations, list) and len(observations) == 1
            and isinstance(observations[0], dict)
            and observations[0].get("module") == DERIVED_MODULE
            and observations[0].get("sha256") == sha(generated)
            and observations[0].get("bytes") == len(generated)
            and observations[0].get("template_sha256") == declaration["recipe"][DERIVED_RECIPE_FILES[2]],
            "reviewed recipe observation differs")
    retained = {"host-native-receipt.json": host_raw, "derived-recipe-receipt.json": derived_raw,
                "reviewed-render-profile.json": reviewed_raw, "derived-render.py": generated}
    fields = dict(host_native=dict(file=str(host_path), identity=[len(host_bytes), sha(host_bytes)],
                                  signature_receipt_sha256=host_receipt_sha256),
                  derived_python=derived,
                  source_receipts={name: [len(raw), sha(raw)] for name, raw in retained.items()})
    return fields, retained


def _build(product, scratch, runtime, baseline, test_tools, destination, *, source_commit=None,
           receipt_options=None, native_options=None):
    receipt_fields, retained_receipts = validate_receipts(runtime=runtime, **(receipt_options or {}))
    baseline_profile = (baseline / "provenance.json").read_bytes()
    require(sha(baseline_profile) == BASELINE_SHA, "baseline profile SHA256 differs")
    profile = json.loads(baseline_profile)
    scratch = scratch.resolve()
    runtime = runtime.resolve(strict=True)
    base = Path(sys.base_prefix).resolve(strict=True)
    site = runtime / "Lib" / "site-packages"
    source = scratch / "product-snapshot"
    tools = scratch / "test-only"
    committed = None
    if source_commit is None:
        source.mkdir()
        for rel in ("data-pipeline", "docs/contracts/schemas", "docs/contracts/examples",
                    "tests/fixtures/learned-contracts"):
            shutil.copytree(product / rel, source / rel, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for test in ("test_learned_contracts.py", "test_stream_inputs.py", "test_phase_inputs.py", "test_native_labels.py", "test_native_runtime.py", "test_heldout_inputs.py", "runtime_config.py", "test_candidate_runtime.py"):
            shutil.copyfile(product / "tests" / test, source / "tests" / test)
    else:
        from committed_source import snapshot

        committed = snapshot(product, source_commit, source)
    shutil.copytree(test_tools, tools, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(baseline, destination)
    for name, raw in retained_receipts.items():
        with (destination / name).open("xb") as handle:
            handle.write(raw)
    lock = (scratch / "requirements.lock").read_bytes()
    require(lock.startswith((baseline / "requirements.lock").read_bytes()), "inherited lock changed")
    (destination / "requirements.lock").write_bytes(lock)
    additions = json.loads((scratch / "additions.json").read_bytes())
    checker = runpy.run_path(str(baseline / "check_lock.py"))
    normalize = checker["_distribution_name"]
    dists = list(metadata.distributions(path=[str(site)]))
    installed = {normalize(d.metadata["Name"]): d for d in dists}
    inherited = {normalize(d["name"]): d["version"] for d in profile["distributions"]}
    require(len(dists) == len(installed) == 49 and installed.keys() == inherited.keys() | ADDITIONS.keys(),
            "unexpected distribution alphabet")
    require(all(installed[name].version == version for name, version in inherited.items()),
            "inherited version changed")
    owners = {}
    for name, rel in ADDITIONS.items():
        approved = additions[name]
        dist = installed[name]
        require(dist.version == approved["version"], "wrong added distribution version")
        wheel = scratch / "wheels" / approved["filename"]
        require(sha(wheel.read_bytes()) == approved["sha256"], "added wheel bytes differ")
        license_rows = []
        with ZipFile(wheel) as archive:
            for member in sorted(dist.files, key=str):
                if not Path(str(member)).name.lower().startswith(("license", "copying", "notice")):
                    continue
                path = Path(dist.locate_file(member)).resolve(strict=True)
                data = path.read_bytes()
                require(data == archive.read(str(member)), "license differs from actual wheel")
                output = f"licenses/{name}/{len(license_rows):03}-{path.name}"
                (destination / output).parent.mkdir(parents=True, exist_ok=True)
                (destination / output).write_bytes(data)
                license_rows.append(dict(profile_relative_path=output,
                    installed_relative_path=path.relative_to(runtime).as_posix(), sha256=sha(data), bytes=len(data)))
        require(license_rows, f"missing wheel notices: {name}")
        entries = checker["source_manifest"](dist, runtime)
        extra = {}
        for key in ("metadata", "wheel"):
            member, = [f for f in dist.files if str(f).endswith(".dist-info/" + key.upper())]
            path = Path(dist.locate_file(member))
            extra[key + "_relative_path"] = path.relative_to(runtime).as_posix()
            extra[key + "_sha256"] = sha(path.read_bytes())
        profile["distributions"].append(dict(name=dist.metadata["Name"], version=dist.version,
            artifact_url=approved["url"], artifact_sha256=approved["sha256"],
            source_file_count=len(entries), source_manifest_sha256=sha(encode(entries)),
            licenses=license_rows, license_expression=dist.metadata.get("License-Expression"),
            declared_license=dist.metadata.get("License"), **extra))
        path = site / rel
        profile["imported_origins"][name.replace("-", "_") if name != "rpds-py" else "rpds"] = dict(
            relative_path=path.relative_to(runtime).as_posix(), sha256=sha(path.read_bytes()))
    for name, dist in installed.items():
        for member in dist.files:
            path = Path(dist.locate_file(member)).resolve(strict=True)
            if path.is_relative_to(runtime) and path.is_file() and path.suffix.lower() in (".py", ".pyd", ".dll"):
                rel = path.relative_to(runtime).as_posix()
                require(rel not in owners, "multiple distributions own identical source origin")
                owners[rel] = name
    manifest = dict(
        runtime=inventory(runtime, "runtime"), base=inventory(base, "base"),
        source=inventory(source, "source"), tools=inventory(tools, "tools"),
        module_owners=owners,
    )
    manifest_bytes = encode(manifest)
    (destination / "custody.json").write_bytes(manifest_bytes)
    shutil.copyfile(baseline / "verify.py", destination / "sdk-verify.py")
    guard_root = Path(__file__).parent if committed is None else product / "environments/method-extension-scientific"
    if committed is not None:
        require(Path(__file__).read_bytes() == (guard_root / "build_profile.py").read_bytes(),
                "profile factory differs from selected committed factory")
        (destination / "committed-source.json").write_bytes(encode(committed))
    probe = guard_root / "verify.py"
    controls = probe.with_name("controls.py")
    custody = guard_root / "custody.py"
    learning = probe.with_name("learning_runtime.py")
    native = probe.with_name("native_runtime.py")
    heldout = probe.with_name("heldout_runtime.py")
    evaluation = probe.with_name("evaluation_runtime.py")
    components = (probe, custody, controls, learning, native, heldout, evaluation)
    if committed is not None:
        components += (guard_root / "committed_source.py",)
        native_guards = guard_root / "native_metadata"
        components += tuple(native_guards / name for name in ("scan.c", "scan.h", "build.py", "loader.py"))
    for path in components:
        shutil.copyfile(path, destination / path.name)
    profile["scientific_runtime"] = dict(format="softqp.product-runtime-custody/v1",
        manifest_sha256=sha(manifest_bytes), source_manifest_sha256=sha(encode(manifest["source"])),
        source_head=subprocess.check_output(["git", "--no-replace-objects", "-C", str(product), "rev-parse", "HEAD"]).decode().strip(),
        source_kind="qualification-snapshot-of-product-worktree" if committed is None else "committed-product-checkout",
        python_sha256=manifest["runtime"]["Scripts/python.exe"][1],
        base_python_sha256=manifest["base"]["python.exe"][1],
        python_dll_sha256=manifest["base"]["python312.dll"][1],
        verifier_sha256=sha(probe.read_bytes()), custody_module_sha256=sha(custody.read_bytes()),
        learning_runtime_sha256=sha(learning.read_bytes()), native_runtime_sha256=sha(native.read_bytes()), heldout_runtime_sha256=sha(heldout.read_bytes()),
        evaluation_runtime_sha256=sha(evaluation.read_bytes()),
        controls_sha256=sha(controls.read_bytes()), sdk_verify_sha256=sha((baseline / "verify.py").read_bytes()),
        engine_checker_sha256=sha((baseline / "check_lock.py").read_bytes()))
    if committed is not None:
        from committed_source import verify

        verify(product, source_commit, manifest["source"], committed)
        profile["scientific_runtime"].update(
            committed_source_sha256=sha((guard_root / "committed_source.py").read_bytes()),
            committed_git_manifest_sha256=sha(encode(committed)),
        )
        require(type(native_options) is dict
                and set(native_options) == {"compiler", "sdk_root", "sdk_version"}
                and all(isinstance(native_options[key], Path) for key in ("compiler", "sdk_root"))
                and isinstance(native_options["sdk_version"], str),
                "committed source profile requires exact native compiler and SDK configuration")
        builder_path = guard_root / "native_metadata" / "build.py"
        spec = importlib.util.spec_from_file_location("softqp_committed_native_builder", builder_path)
        require(spec is not None and spec.loader is not None, "committed native producer unavailable")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        native_scratch = scratch / ("generation-native-build-" + secrets.token_hex(8))
        native_result = builder.build(
            product, destination / "generation-native", native_scratch,
            compiler=native_options["compiler"], sdk_root=native_options["sdk_root"],
            sdk_version=native_options["sdk_version"],
        )
        generation_native = native_result["record"]
        require(generation_native["source_head"] == source_commit
                and native_result["record_sha256"] == builder.L.digest(builder.L.canonical(generation_native)),
                "native census does not bind the selected committed source")
    else:
        require(native_options is None, "native census requires a committed product profile")
        generation_native = None
    if generation_native is not None:
        profile["scientific_runtime"]["format"] = "softqp.product-runtime-custody/v2"
        profile["scientific_runtime"]["generation_native"] = generation_native
    profile["parent_profile_sha256"] = BASELINE_SHA
    profile["scientific_runtime"].update(receipt_fields)
    profile["requirements_sha256"] = sha(lock)
    profile["status"] = ("SCIENTIFIC_PRODUCT_RUNTIME_QUALIFICATION_CANDIDATE" if committed is None
                         else "SCIENTIFIC_PRODUCT_RUNTIME_COMMITTED_CANDIDATE")
    (destination / "provenance.json").write_bytes(encode(profile))
    return {"profile_sha256": sha(encode(profile)), "requirements_sha256": sha(lock),
            "counts": {key: len(value) for key, value in manifest.items()}}


def build(product, scratch, runtime, baseline, test_tools, destination, *, source_commit=None,
          receipt_options=None, native_options=None):
    if source_commit is None:
        require(native_options is None, "native census is only admitted for a committed product profile")
        return _build(product, scratch, runtime, baseline, test_tools, destination,
                      receipt_options=receipt_options, native_options=native_options)
    require(type(native_options) is dict
            and set(native_options) == {"compiler", "sdk_root", "sdk_version"}
            and all(isinstance(native_options[key], Path) for key in ("compiler", "sdk_root"))
            and isinstance(native_options["sdk_version"], str),
            "committed profile requires native compiler and SDK options")
    require(product.is_absolute() and product.resolve(strict=True).parts == product.parts,
            "committed profile requires an exact absolute product checkout")
    require(destination.is_absolute() and destination.resolve().parts == destination.parts
            and scratch.is_absolute() and scratch.resolve(strict=True).parts == scratch.parts,
            "committed profile requires exact absolute output and scratch paths")
    parent = destination.parent.resolve(strict=True)
    require(not any((folder / ".git").exists() for folder in (parent, *parent.parents,
                    scratch, *scratch.parents)), "committed profile output or scratch is inside a checkout")
    require(not destination.exists(), "committed profile destination already exists")
    for protected in (product, runtime.resolve(strict=True), baseline.resolve(strict=True), test_tools.resolve(strict=True)):
        require(not destination.is_relative_to(protected) and not protected.is_relative_to(destination),
                "committed profile destination overlaps an input")
        require(not scratch.is_relative_to(protected) and not protected.is_relative_to(scratch),
                "committed profile scratch overlaps an input")
    require(not destination.is_relative_to(scratch) and not scratch.is_relative_to(destination),
            "committed profile output and scratch overlap")
    staged = parent / (destination.name + ".pending-" + secrets.token_hex(12))
    # The builder's copytree creates this exclusive stage. A failed stage remains
    # diagnostic evidence; only a complete verified profile gains the final name.
    summary = _build(product, scratch, runtime, baseline, test_tools, staged,
                     source_commit=source_commit, receipt_options=receipt_options,
                     native_options=native_options)
    from committed_source import admitted_checkout

    admitted_checkout(product, source_commit)
    staged.rename(destination)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("product", "scratch", "runtime", "baseline", "test_tools", "destination"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--native-compiler", type=Path)
    parser.add_argument("--native-sdk-root", type=Path)
    parser.add_argument("--native-sdk-version")
    for name in ("host_receipt", "derived_receipt", "derived_profile", "derived_source"):
        parser.add_argument("--" + name.replace("_", "-"), type=Path, required=True)
    for name in ("host_receipt_sha256", "derived_receipt_sha256", "derived_profile_sha256"):
        parser.add_argument("--" + name.replace("_", "-"), required=True)
    args = parser.parse_args()
    if args.source_commit is None:
        for name in ("product", "scratch", "runtime", "baseline", "test_tools", "destination"):
            setattr(args, name, getattr(args, name).resolve())
    receipt_names = ("host_receipt", "host_receipt_sha256", "derived_receipt", "derived_receipt_sha256",
                     "derived_profile", "derived_profile_sha256", "derived_source")
    result = build(args.product, args.scratch, args.runtime, args.baseline, args.test_tools, args.destination,
                   source_commit=args.source_commit,
                   receipt_options={name: getattr(args, name) for name in receipt_names},
                   native_options=(None if args.source_commit is None else {
                       "compiler": args.native_compiler, "sdk_root": args.native_sdk_root,
                       "sdk_version": args.native_sdk_version,
                   }))
    print(json.dumps(result, sort_keys=True))
