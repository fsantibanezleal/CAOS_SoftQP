"""Supervise exact installed-files, cold product imports and excluded SDK controls."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import faulthandler
from ctypes import wintypes
import importlib
from importlib.machinery import PathFinder, SourceFileLoader
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import ModuleType

SLOT_ACK_LIMIT = 180  # Bounded boundary work precedes the source clock.
LIMITS = {"scan": 600, "imports": 180, "reference": 30, "cold": 30, "gradient": 30, "reader": 30,
          "final": 30, "generate": 30}
RSS = 8 * 2**30
LEARNING_LIMIT = 48 * 3600
COMMITTED_PREFIXES = ("data-pipeline", "docs/contracts/schemas", "docs/contracts/examples",
                      "tests/fixtures/learned-contracts")
COMMITTED_SUPPORT = tuple("tests/" + name for name in (
    "test_learned_contracts.py", "test_stream_inputs.py", "test_phase_inputs.py",
    "test_native_labels.py", "test_native_runtime.py", "test_heldout_inputs.py", "runtime_config.py",
    "test_candidate_runtime.py"))
COMMITTED_DOCUMENTS = tuple("docs/design/features/method-extension/registration-amendment-" + str(version) + ".md"
                            for version in (904, 905, 906, 907, 908, 909, 910, 911, 912, 913, 914, 915, 916, 917, 918))
COMMITTED_GUARDS = tuple("environments/method-extension-scientific/" + name for name in (
    "build_profile.py", "verify.py", "custody.py", "controls.py", "learning_runtime.py",
    "native_runtime.py", "heldout_runtime.py", "committed_source.py", "evaluation_runtime.py")) + tuple(
        "environments/method-extension-scientific/native_metadata/" + name
        for name in ("scan.c", "scan.h", "build.py", "loader.py"))
_GENERATION_NATIVE_BINDINGS = []


def require(predicate, reason):
    if not predicate:
        raise ValueError(reason)


def load(path, expected):
    from hashlib import sha256
    data = path.read_bytes()
    require(sha256(data).hexdigest() == expected, f"external byte identity differs: {path.name}")
    return data


def source_code(path, expected):
    scope = {"__name__": "qualified_scientific_source", "__file__": str(path)}
    exec(compile(load(path, expected), str(path), "exec", optimize=0), scope)
    return scope


def verify_source_receipts(profile_root, stamp):
    """Retained reviewed inputs are evidence, never scientific approval."""
    declared = stamp.get("source_receipts")
    if declared is None:
        require(stamp["source_kind"] != "committed-product-checkout",
                "committed runtime source receipts are absent")
        return
    names = {"host-native-receipt.json", "derived-recipe-receipt.json",
             "reviewed-render-profile.json", "derived-render.py"}
    require(isinstance(declared, dict) and set(declared) == names, "runtime receipt inventory differs")
    for name, identity in declared.items():
        require(isinstance(identity, list) and len(identity) == 2 and type(identity[0]) is int
                and 0 <= identity[0] <= 2 * 1024 * 1024
                and isinstance(identity[1], str) and re.fullmatch(r"[0-9a-f]{64}", identity[1]),
                "runtime receipt identity is invalid")
        path = profile_root / name
        require(path.is_file() and path.resolve(strict=True).parts == path.parts
                and path.stat().st_nlink == 1 and path.stat().st_size == identity[0],
                "runtime receipt file alias or size differs")
        require(len(load(path, identity[1])) == identity[0], "runtime receipt bytes differ")


def load_derived_recipe_receipt(profile_root, stamp):
    """Load the factory-pinned derived receipt; profile receipts live in source_receipts."""
    if not stamp.get("derived_python"):
        return None
    declared = stamp.get("source_receipts")
    identity = declared.get("derived-recipe-receipt.json") if isinstance(declared, dict) else None
    require(isinstance(identity, list) and len(identity) == 2 and type(identity[0]) is int
            and isinstance(identity[1], str) and re.fullmatch(r"[0-9a-f]{64}", identity[1]),
            "derived recipe receipt identity is absent or invalid")
    raw = load(profile_root / "derived-recipe-receipt.json", identity[1])
    require(len(raw) == identity[0], "derived recipe receipt size differs")
    return json.loads(raw)


def configuration(args):
    profile = json.loads(load(args.profile / "provenance.json", args.expected_profile_sha256))
    stamp = profile["scientific_runtime"]
    validate_runtime_stamp(stamp)
    require(stamp["format"] in ("softqp.product-runtime-custody/v1", "softqp.product-runtime-custody/v2"),
            "unsupported profile format")
    manifest = json.loads(load(args.profile / "custody.json", stamp["manifest_sha256"]))
    load(Path(__file__), stamp["verifier_sha256"])
    require(set(manifest) == {"runtime", "base", "source", "tools", "module_owners"},
            "incomplete runtime custody inventory")
    require(stamp["source_kind"] in ("qualification-snapshot-of-product-worktree", "committed-product-checkout"),
            "unknown product source provenance")
    verify_source_receipts(args.profile, stamp)
    if "engine_checker_sha256" in stamp:
        load(args.profile / "check_lock.py", stamp["engine_checker_sha256"])
    if stamp["source_kind"] == "committed-product-checkout":
        verify_committed_source(args, stamp, manifest)
    if stamp["format"] == "softqp.product-runtime-custody/v2":
        require(stamp["source_kind"] == "committed-product-checkout",
                "generation-native profile requires committed product source")
        validate_generation_native_profile(args, stamp)
    else:
        require("generation_native" not in stamp, "v1 profile cannot carry a native generation binding")
    return profile, stamp, manifest


def validate_runtime_stamp(stamp):
    common = {
        "format", "manifest_sha256", "source_manifest_sha256", "source_head", "source_kind",
        "python_sha256", "base_python_sha256", "python_dll_sha256", "verifier_sha256",
        "custody_module_sha256", "learning_runtime_sha256", "native_runtime_sha256",
        "heldout_runtime_sha256", "evaluation_runtime_sha256", "controls_sha256", "sdk_verify_sha256",
    }
    known = common | {
        "committed_source_sha256", "committed_git_manifest_sha256", "host_native",
        "derived_python", "source_receipts", "generation_native", "engine_checker_sha256",
    }
    require(type(stamp) is dict and common <= stamp.keys() and stamp.keys() <= known,
            "scientific runtime stamp fields are incomplete or unknown")
    if "engine_checker_sha256" in stamp:
        require(type(stamp["engine_checker_sha256"]) is str
                and re.fullmatch(r"[0-9a-f]{64}", stamp["engine_checker_sha256"]),
                "invalid engine checker identity")
    if stamp["format"] == "softqp.product-runtime-custody/v2":
        expected = common | {
            "committed_source_sha256", "committed_git_manifest_sha256", "host_native",
            "derived_python", "source_receipts", "generation_native", "engine_checker_sha256",
        }
        require(stamp["source_kind"] == "committed-product-checkout" and stamp.keys() == expected,
                "v2 scientific runtime stamp fields differ")
    else:
        require("generation_native" not in stamp,
                "v1 scientific runtime stamp cannot carry a native generation binding")


def generation_native_component(args, stamp):
    """Load only the independently committed native loader copied into this profile."""
    require(stamp.get("format") == "softqp.product-runtime-custody/v2"
            and stamp.get("source_kind") == "committed-product-checkout",
            "generation-native loader outside committed v2 profile")
    committed = json.loads(load(args.profile / "committed-source.json", stamp["committed_git_manifest_sha256"]))
    relative = "environments/method-extension-scientific/native_metadata/loader.py"
    identity = committed.get(relative)
    require(type(identity) is dict and type(identity.get("sha256")) is str,
            "committed native loader identity is absent")
    return source_code(args.profile / "loader.py", identity["sha256"])


def validate_generation_native_profile(args, stamp):
    loader = generation_native_component(args, stamp)
    record = stamp.get("generation_native")
    loader["validate_record"](record)
    require(record["source_head"] == stamp["source_head"],
            "generation-native record source differs from profile")
    expected = loader["digest"](loader["canonical"](record))
    with loader["Binding"](args.profile, record, expected_record_sha256=expected):
        pass
    return loader


def verify_committed_source(args, stamp, manifest):
    """Reconstruct the complete Git scope independently of attempted metadata."""
    from hashlib import sha1, sha256

    commit = stamp["source_head"]
    require(args.source.is_absolute() and args.source.resolve(strict=True).parts == args.source.parts,
            "committed verifier requires the exact absolute source checkout")
    require(type(commit) is str and re.fullmatch("[0-9a-f]{40}", commit), "explicit committed source SHA required")
    require({"committed_source_sha256", "committed_git_manifest_sha256"} <= stamp.keys(),
            "committed source proof is absent")
    scopes = COMMITTED_PREFIXES + COMMITTED_SUPPORT + COMMITTED_DOCUMENTS + COMMITTED_GUARDS
    def git(*arguments, input_bytes=None):
        result = subprocess.run(["git", "--no-replace-objects", "-C", str(args.source), *arguments], input=input_bytes,
                                capture_output=True, check=False, timeout=30)
        require(result.returncode == 0, "committed verifier Git operation failed")
        return result.stdout
    def unchanged():
        require(git("rev-parse", "HEAD^{commit}").decode().strip() == commit,
                "active committed source HEAD differs")
        require(not git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *scopes),
                "active committed source scope is dirty")
    unchanged()
    rows, folded = {}, set()
    for entry in git("ls-tree", "-rz", "--full-tree", commit, "--", *scopes).split(b"\0"):
        if not entry:
            continue
        header, raw_name = entry.split(b"\t", 1)
        mode, kind, blob = header.decode("ascii").split()
        name = raw_name.decode("utf8")
        require(mode in ("100644", "100755") and kind == "blob"
                and re.fullmatch("[0-9a-f]{40}", blob), "unapproved committed Git mode")
        require(name.casefold() not in folded and "__pycache__" not in Path(name).parts
                and not name.endswith(".pyc"), "duplicate or bytecode committed source")
        require(not Path(name).is_absolute() and ".." not in Path(name).parts
                and "\\" not in name and ":" not in name, "unsafe committed Git path")
        folded.add(name.casefold())
        rows[name] = dict(mode=mode, blob=blob)
    require(all(any(name.startswith(prefix + "/") for name in rows) for prefix in COMMITTED_PREFIXES)
            and set(COMMITTED_SUPPORT + COMMITTED_DOCUMENTS + COMMITTED_GUARDS) <= rows.keys(),
            "committed Git source scope incomplete")
    identifiers = [row["blob"] for row in rows.values()]
    data = git("cat-file", "--batch", input_bytes=("\n".join(identifiers) + "\n").encode())
    offset = 0
    expected_source = {}
    for name, row in rows.items():
        end = data.index(b"\n", offset)
        blob, kind, raw_size = data[offset:end].decode("ascii").split()
        require(blob == row["blob"] and kind == "blob" and raw_size.isdecimal(), "committed blob header differs")
        offset, size = end + 1, int(raw_size)
        raw = data[offset:offset + size]
        require(len(raw) == size and data[offset + size:offset + size + 1] == b"\n"
                and sha1(b"blob " + str(size).encode() + b"\0" + raw).hexdigest() == blob,
                "committed blob content differs")
        offset += size + 1
        path = args.source / name
        for part in (*reversed(path.parents), path):
            facts = part.lstat()
            require(not part.is_symlink() and not getattr(facts, "st_file_attributes", 0) & 0x400,
                    "committed source reparse path")
        require(path.is_file() and path.stat().st_nlink == 1
                and path.resolve(strict=True).parts == path.parts and path.read_bytes() == raw,
                "active source is not the committed Git blob")
        row.update(bytes=size, sha256=sha256(raw).hexdigest())
        if name in COMMITTED_GUARDS:
            if path.name != "build_profile.py":
                load(args.profile / path.name, row["sha256"])
        else:
            expected_source[name] = [size, row["sha256"]]
    require(offset == len(data) and manifest["source"] == expected_source,
            "attempted source manifest omits or changes the normative Git scope")
    attempted = json.loads(load(args.profile / "committed-source.json", stamp["committed_git_manifest_sha256"]))
    require(attempted == rows, "attempted committed Git inventory differs")
    helper = rows["environments/method-extension-scientific/committed_source.py"]["sha256"]
    require(stamp["committed_source_sha256"] == helper, "committed source helper identity differs")
    unchanged()


def source_kind_allowed(stamp, fixture):
    return stamp["source_kind"] == "committed-product-checkout" or (
        fixture and stamp["source_kind"] == "qualification-snapshot-of-product-worktree")


def launch_inputs(args, stamp):
    fields = (args.request, args.expected_request_sha256, args.policy, args.expected_policy_sha256)
    if not any(fields):
        require(not (getattr(args, "campaign", False) or getattr(args, "pack_export", False) or getattr(args, "learning", False)
                     or getattr(args, "native", False) or getattr(args, "heldout", False)
                     or getattr(args, "candidate", False)
                     or getattr(args, "candidate_recover", False)
                     or (getattr(args, "heldout_fixture", False) and not (
                         getattr(args, "heldout_child", False) or getattr(args, "candidate_child", False)))
                     or (getattr(args, "native_fixture", False) and not getattr(args, "native_child", False))),
                "registered dispatch requires governed launch inputs")
        return None
    require(all(fields), "request and policy require independently expected digests")
    qualification = ((getattr(args, "native_fixture", False) and not getattr(args, "native_child", False))
                     or (getattr(args, "heldout_fixture", False) and not (
                         getattr(args, "heldout_child", False) or getattr(args, "candidate_child", False))))
    require(source_kind_allowed(stamp, qualification),
            "qualification snapshot cannot dispatch registered generation")
    require(args.request != args.policy and max(args.request.stat().st_size, args.policy.stat().st_size) <= 65536,
            "registered dispatch input outside bounded size")
    return load(args.request, args.expected_request_sha256), load(args.policy, args.expected_policy_sha256)


def campaign_bounds(args, launch):
    raw, governance = launch
    request, policy = json.loads(raw), json.loads(governance)
    require(request["schema"] == "softqp.r4.generate-campaign-request/1" and
            policy["schema"] == "softqp.r4.generate-campaign-policy/7", "invalid fixed campaign request")
    root = Path(policy["approval"]["root"]).resolve(strict=True)
    def referenced(name):
        ref = policy[name]
        relative = Path(ref["path"])
        require(not relative.is_absolute() and ".." not in relative.parts, "unconfined governance reference")
        candidate = (root / relative).resolve(strict=True)
        require(candidate.is_relative_to(root) and candidate.is_file(), "unconfined governance file")
        require(candidate.stat().st_size < 2**24, "governance file exceeds bounded size")
        return json.loads(load(candidate, ref["sha256"]))
    require(request["plan_sha256"] == policy["plan"]["sha256"], "campaign plan digest differs")
    plan, frontier = referenced("plan"), referenced("frontier")
    entries = plan["entries"]
    first, end, seconds = frontier["next"], policy["end"], policy["max_wall_seconds"]
    require(plan["schema"] == "softqp.r4.generate-campaign-plan/1" and
            frontier["schema"] == "softqp.r4.generate-campaign-frontier/1" and
            frontier["plan_sha256"] == policy["plan"]["sha256"] and
            plan["profile_sha256"] == args.expected_profile_sha256 and
            all(type(item) is int for item in (first, end, seconds)) and
            0 <= first <= end <= len(entries) and 0 < seconds <= 86400,
            "bounded exact campaign plan or frontier differs")
    return first, end, seconds, entries


def export_bounds(args, launch):
    from hashlib import sha256
    require(args.pack_export and launch and args.expected_export_frontier_sha256
            and args.expected_export_supervisor_sha256, "pinned export inputs required")
    raw, policy_raw = launch
    request, policy = json.loads(raw), json.loads(policy_raw)
    require(policy["schema"] == "softqp.r4.generate-campaign-policy/7"
            and request["plan_sha256"] == policy["plan"]["sha256"], "export campaign policy differs")
    root = Path(policy["supervisor_root"]).resolve(strict=True)
    receipt = json.loads(load(root / "receipt.json", args.expected_export_supervisor_sha256))
    campaign = receipt.get("campaign", {})
    require(receipt["status"] == "registered-dispatch-observed"
            and receipt.get("cleanup") == "owned-process-tree-closed"
            and receipt["profile_sha256"] == args.expected_profile_sha256
            and campaign.get("request_sha256") == sha256(raw).hexdigest()
            and campaign.get("policy_sha256") == sha256(policy_raw).hexdigest()
            and campaign.get("plan_sha256") == request["plan_sha256"]
            and campaign.get("frontier_sha256") == args.expected_export_frontier_sha256
            and campaign.get("output_root") == policy["output_root"]
            and campaign.get("supervisor_root") == str(root)
            and campaign.get("first") == 0 and campaign.get("end") == policy["end"],
            "export requires the exact fully timed campaign")
    remaining = policy["max_wall_seconds"] - receipt["total_seconds"]
    require(0 < remaining <= 86400, "export campaign budget exhausted")
    return remaining, policy


def seal_export_terminal(path, raw, deadline, *, clock=time.monotonic):
    """Publish only after a durable write and retire a late publication."""
    pending = path.with_name(path.name + ".pending")
    with pending.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    owner = pending.stat()
    require(clock() < deadline, "export terminal staging exceeded its budget")
    pending.rename(path)
    if clock() >= deadline:
        require(os.path.samestat(owner, path.stat()) and not pending.exists(),
                "late export terminal identity differs")
        path.rename(pending)
        raise TimeoutError("export terminal publication exceeded its budget")


def write_marker(root, name, data):
    staged = root / (name + ".pending")
    raw = json.dumps(data, allow_nan=False, sort_keys=True).encode()
    require(len(raw) <= 8192, "owned marker exceeds its fixed reservation")
    staged.write_bytes(raw)
    staged.rename(root / name)


GENERATION_SUPERVISOR_ALLOWANCE = 256 * 2**20
_GENERATION_LOG_ROOT = None


def generation_storage_scope(args, launch):
    """Bind actual supervisor/profile roots before traversing scientific storage."""
    if launch is None:
        return None
    policy = json.loads(launch[1])
    if getattr(args, "pack_export", False):
        require(policy["schema"] == "softqp.r4.generate-campaign-policy/7" and not args.campaign,
                "invalid pack export storage scope")
        return None
    if policy.get("schema", "").startswith("softqp.r4.generate-"):
        require(args.campaign and policy["schema"] == "softqp.r4.generate-campaign-policy/7",
                "scientific generation requires the version-2 durable campaign route")
    else:
        return None
    require(policy.get("supervisor_root") == str(args.run)
            and type(policy.get("supervisor_allowance_bytes")) is int
            and policy["supervisor_allowance_bytes"] == GENERATION_SUPERVISOR_ALLOWANCE
            and type(policy.get("max_artifact_bytes")) is int
            and policy["max_artifact_bytes"] == 8 * 2**30,
            "generation supervisor identity or fixed storage reservation differs")
    raw_roots = policy.get("artifact_roots")
    require(type(raw_roots) is list and raw_roots and all(type(root) is str for root in raw_roots),
            "generation artifact roots must be independently pinned")
    roots = tuple(Path(root) for root in raw_roots)
    protected = (args.run, args.source, args.profile, args.python.parents[1], args.base_python.parent,
                 args.tools, Path(policy["engine_root"]), Path(policy["design_root"]),
                 Path(policy["approval"]["root"]))
    require(not any(root.is_relative_to(other) or other.is_relative_to(root)
                    for root in roots for other in protected if other is not None),
            "generation artifact accounting overlaps protected profile or supervisor inputs")
    require(all(root.is_absolute() and ".." not in root.parts
                and root.resolve(strict=True).parts == root.parts and root.is_dir() for root in roots),
            "generation artifact roots are not exact existing directories")
    global _GENERATION_LOG_ROOT
    _GENERATION_LOG_ROOT = args.run
    return policy


def generation_supervisor_bytes(root, policy, stamp, *, imports_verified=False):
    """Bound concurrent diagnostic writes within a pre-reserved allowance."""
    if policy is None:
        return 0
    total, pending_stages, pending_slots = 0, 0, 0
    stages = {"scan", "imports", "generate", "final"}
    derived = stamp.get("derived_python", {})
    derived_seen = set()
    imports_present = (root / "imports.json").is_file()
    require(not imports_verified or imports_present, "generation imports receipt disappeared")
    imports_complete = imports_verified or imports_present
    for path in root.iterdir():
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue  # Concurrent exact pending-to-final marker rename; fixed allowance remains reserved.
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "generation supervisor contains an aliased or nonregular file")
        name = path.name
        limit = None
        if name in ("stdout.log", "stderr.log", "receipt.json"):
            limit = {"stdout.log": 16, "stderr.log": 4, "receipt.json": 4}[name] * 2**20
        elif any(name == stage + suffix for stage in stages for suffix in (".json", ".pending")):
            limit = 16 * 2**20
            pending_stages += name.endswith(".pending")
        else:
            match = re.fullmatch(r"slot-([0-9]{5})-(start|ack|done)\.json(\.pending)?", name)
            if match:
                require(int(match[1]) < 5040, "generation supervisor slot outside the registered population")
                limit = 8192
                pending_slots += bool(match[3])
            else:
                for module, row in derived.items():
                    if re.fullmatch(re.escape(module) + r"_[a-z0-9_]{8}\.py", name):
                        limit, expected_sha256 = row["identity"]
                        require(module not in derived_seen, "duplicate generation derived source")
                        derived_seen.add(module)
                        require(info.st_size <= limit, "oversized generation derived source")
                        # PyG creates the named file before writing it. The source
                        # loader independently holds and hashes it before execution.
                        if imports_complete:
                            require(info.st_size == limit, "incomplete generation derived source")
                            load(path, expected_sha256)
        require(limit is not None and info.st_size <= limit,
                f"unknown or oversized generation supervisor file: {name}")
        total += info.st_size
    require(pending_stages <= 1 and pending_slots <= 2,
            "generation supervisor contains orphaned or concurrent pending markers")
    require(total <= GENERATION_SUPERVISOR_ALLOWANCE, "generation supervisor storage reservation exceeded")
    return total


class GenerationSupervisorAudit:
    """Audit on transitions and periodically while a supervised stage runs."""

    def __init__(self, root, policy, stamp):
        self.root, self.policy, self.stamp = root, policy, stamp
        self.last = None

    def check(self, *, imports_verified=False, force=False):
        if self.policy is None:
            return
        now = time.monotonic()
        if force or self.last is None or now - self.last >= 10:
            generation_supervisor_bytes(self.root, self.policy, self.stamp,
                                        imports_verified=imports_verified)
            self.last = time.monotonic()


def generation_worker_scratch(root):
    """Use the owned root without tempfile's writable-directory probe or a cache subdirectory."""
    require(root.is_dir() and root.resolve(strict=True).parts == root.parts,
            "generation worker scratch is not the exact owned directory")
    tempfile.tempdir = str(root)
    os.environ["TORCHINDUCTOR_CACHE_DIR"] = str(root)


def bounded_generation_logs(process, stdout, stderr):
    """Drain pipes with fixed retained-byte caps; children never receive log file handles."""
    exceeded = threading.Event()

    def drain(source, target, limit):
        written = 0
        try:
            while raw := source.read1(65536):
                retained = raw[:max(0, limit - written)]
                if retained:
                    target.write(retained)
                    target.flush()
                    written += len(retained)
                if len(retained) != len(raw):
                    exceeded.set()
        except (OSError, ValueError):
            exceeded.set()
        finally:
            source.close()

    threads = [threading.Thread(target=drain, args=(source, target, limit), daemon=True)
               for source, target, limit in ((process.stdout, stdout, 16 * 2**20),
                                              (process.stderr, stderr, 4 * 2**20))]
    for thread in threads:
        thread.start()
    return exceeded, threads


def read_marker(path, *, tick=None):
    # A Windows rename can make a slot marker visible while its rename handle
    # still denies a concurrent open. Retry only this owned marker boundary.
    slot = re.fullmatch(r"slot-[0-9]{5}-(start|ack|done)\.json", path.name) is not None
    deadline = time.monotonic() + 2
    while True:
        try:
            require(path.stat().st_size <= 8192, "oversize owned slot marker")
            with path.open("rb") as handle:
                raw = handle.read(8193)
            break
        except PermissionError as error:
            if not slot or getattr(error, "winerror", None) not in (None, 5, 32, 33) or time.monotonic() >= deadline:
                raise
            if tick is not None:
                tick()
            time.sleep(.01)
    require(len(raw) <= 8192, "oversize owned slot marker")
    return json.loads(raw)


def read_slot_ack(path, *, limit=SLOT_ACK_LIMIT):
    """Wait for bounded supervisor boundary work before starting source execution."""
    deadline = time.monotonic() + limit
    while not path.is_file():
        require(time.monotonic() < deadline, "supervisor slot ACK deadline")
        time.sleep(.02)
    ack = read_marker(path)
    require(time.monotonic() < deadline, "supervisor slot ACK deadline")
    return ack


def observe_slot_terminal(path, *, ordinal, request, owned_pids, deadline_ns, tick):
    """Bind the supervisor's observation before any potentially slow directory audit."""
    ended = read_marker(path, tick=tick)
    require(ended["ordinal"] == ordinal and ended["pid"] in owned_pids and
            ended["request_sha256"] == request and
            0 <= ended["worker_seconds"] < LIMITS["generate"],
            "source slot terminal marker differs")
    observed_ns = time.monotonic_ns()
    require(observed_ns < deadline_ns, "source slot deadline exceeded")
    return ended, observed_ns


def audit_slot_terminal(path, *, ordinal, request, owned_pids, deadline_ns, tick, audit):
    ended, observed_ns = observe_slot_terminal(path, ordinal=ordinal, request=request,
        owned_pids=owned_pids, deadline_ns=deadline_ns, tick=tick)
    audit.check(imports_verified=True, force=True)
    tick()  # The campaign deadline and resource limits remain binding during boundary work.
    return ended, observed_ns


def dispatch_registered(args, stamp, held, raw, policy, violations):
    from hashlib import sha256
    head = subprocess.check_output(["git", "--no-replace-objects", "-C", str(args.source), "rev-parse", "HEAD^{commit}"], timeout=10)
    require(head.decode().strip() == stamp["source_head"], "active committed product source differs")
    from pipeline.learned_comparison import generator
    generation_binding = None
    census_scope = None
    if args.campaign:
        require(stamp.get("format") == "softqp.product-runtime-custody/v2",
                "registered source campaign requires a v2 generation-native profile")
        loader = generation_native_component(args, stamp)
        record = stamp["generation_native"]
        generation_binding = loader["Binding"](
            args.profile, record,
            expected_record_sha256=loader["digest"](loader["canonical"](record)),
        )
        try:
            census = loader["Census"](generation_binding)
            from pipeline.learned_comparison import generation_storage_windows

            def verify_native_census_live():
                require(live and os.getpid() == pid and sys.modules.get(guardian.__name__) is guardian
                        and re.fullmatch("[0-9a-f]{64}", args.expected_profile_sha256),
                        "native census guardian/profile binding changed")
                require_owned_job()
                generation_binding.recheck_held()
                kind, relative, identity = held.identify(generation_binding.root / "census.dll")
                require((kind, relative, identity[1]) == (
                    "generation-native", "census.dll", record["members"]["census.dll"]["sha256"]
                ), "native census is not the held profile member")

            census_scope = (generation_storage_windows, census, verify_native_census_live)
        except BaseException:
            generation_binding.close()
            raise
    custody = object()
    live = True
    pid = os.getpid()
    guardian = ModuleType("softqp_runtime_custody")
    now = time.monotonic_ns()
    slot_ns = LIMITS["generate"] * 10**9
    active = None if args.campaign else (custody, args.expected_request_sha256, policy, now + slot_ns)
    campaign_deadline = None
    dispatch_generation=object()
    slot_record=None
    construction_tokens={}
    construction_lock=threading.Lock()
    construction_phases={"arm":("ISSUED","ARMED"),"enter":("ARMED","ENTERED"),
        "attempt":("ENTERED","ATTEMPT"),"audit":("ATTEMPT","AUDITED"),
        "constructed":("AUDITED","CONSTRUCTED"),"finish":("CONSTRUCTED","CONSUMED"),
        "cancel":("ISSUED","CANCELLED")}

    def verify_source(source_file, profile_sha256):
        require(not violations, "source loader contract invalidated this worker")
        require_owned_job()
        require(live and os.getpid() == pid and sys.modules.get(guardian.__name__) is guardian,
                "active worker custody differs")
        require(profile_sha256 is None or profile_sha256 == args.expected_profile_sha256, "active profile digest differs")
        _, relative, _ = held.identify(source_file)
        require(relative == "data-pipeline/pipeline/learned_comparison/generator.py",
                "registered dispatcher source differs")

    def verify_active_worker(handle, *, operation, request_sha256, source_file, profile_sha256=None):
        verify_source(source_file, profile_sha256)
        require(active is not None and active[0] is handle and operation == "generate-source" and
                request_sha256 == active[1], "active source slot custody differs")
        require(time.monotonic_ns() < active[3], "active source slot deadline exceeded")

    def read_active_policy(handle, **scope):
        verify_active_worker(handle, **scope)
        return active[2]

    def read_active_campaign_policy(handle, *, request_sha256, source_file, profile_sha256=None):
        verify_source(source_file, profile_sha256)
        require(args.campaign and handle is custody and request_sha256 == args.expected_request_sha256,
                "active campaign custody differs")
        require(campaign_deadline and time.monotonic_ns() < campaign_deadline, "active campaign deadline exceeded")
        return policy


    def bind_source_construction(child,*,request_sha256,source_file,profile_sha256,ordinal,
                                 plan_sha256,slot,callback,budget,scope_epoch):
        try:
            require(type(profile_sha256) is str and re.fullmatch("[0-9a-f]{64}",profile_sha256)
                    and profile_sha256==args.expected_profile_sha256,
                    "construction requires the exact approved profile digest")
            verify_active_worker(child,operation="generate-source",request_sha256=request_sha256,
                                 source_file=source_file,profile_sha256=profile_sha256)
            record=slot_record
            require(record is not None and not record["failed"] and not record["bound"]
                    and type(ordinal) is int and ordinal==record["ordinal"]
                    and plan_sha256==record["plan"] and type(slot) is tuple and len(slot)==4
                    and all(type(a) is type(b) and a==b for a,b in zip(slot,record["slot"]))
                    and callable(callback),"construction differs from actual ordered worker slot")
            require(type(budget) is generator.GenerationBudget3 and generator.storage.active() is budget,
                    "construction requires the actual policy3 budget")
            budget._healthy()
            budget._require_live()
            require(scope_epoch is budget._scope_epoch,"construction budget epoch differs")
            token=object()
            receipt=(pid,dispatch_generation,ordinal,slot,request_sha256,sha256(active[2]).hexdigest(),
                     plan_sha256,args.expected_profile_sha256,record["nonce"],active[3])
            with construction_lock:
                require(slot_record is record and not record["bound"] and not record["failed"],
                        "source construction was concurrently bound or closed")
                record["bound"]=True
                construction_tokens[token]=dict(owner=record,child=child,callback=callback,budget=budget,
                    epoch=scope_epoch,receipt=receipt,source=source_file,status="ISSUED")
            return token
        except BaseException:
            if slot_record is not None:
                slot_record["failed"]=True
            raise

    def check_source_construction(token,*,phase,callback,budget,scope_epoch,ordinal,slot):
        with construction_lock:
            if type(token) is not object or token not in construction_tokens:
                if slot_record is not None:
                    slot_record["failed"]=True
                raise ValueError("unissued construction token")
            state=construction_tokens[token]
            if phase=="fail":
                state["status"]="FAILED"
                state["owner"]["failed"]=True
                return None
            if phase=="close":
                state["status"]="CLOSED"
                construction_tokens.pop(token)
                return None
        try:
            verify_active_worker(state["child"],operation="generate-source",request_sha256=state["receipt"][4],
                                 source_file=state["source"],profile_sha256=state["receipt"][7])
            require(slot_record is state["owner"] and not slot_record["failed"]
                    and state["status"] not in ("FAILED","CLOSED")
                    and callback is state["callback"] and budget is state["budget"]
                    and scope_epoch is state["epoch"] is budget._scope_epoch
                    and generator.storage.active() is budget and type(ordinal) is int
                    and ordinal==state["receipt"][2] and type(slot) is tuple
                    and len(slot)==4 and all(type(a) is type(b) and a==b for a,b in zip(slot,state["receipt"][3])),
                    "construction token scope or live worker differs")
            budget._healthy()
            budget._require_live()
            with construction_lock:
                require(construction_tokens.get(token) is state and slot_record is state["owner"]
                        and not slot_record["failed"] and state["status"] not in ("FAILED","CLOSED"),
                        "source construction closed or failed during permission check")
                if phase!="check":
                    require(phase in construction_phases,"unknown construction transition")
                    before,after=construction_phases[phase]
                    require(state["status"]==before,"construction transition already spent or out of order")
                    state["status"]=after
                return state["receipt"]
        except BaseException:
            state["status"]="FAILED"
            state["owner"]["failed"]=True
            raise

    guardian.bind_source_construction=bind_source_construction
    guardian.check_source_construction=check_source_construction

    if args.campaign:
        next_slot, end, seconds, entries = campaign_bounds(args, (raw, policy))
        campaign_deadline = now + seconds * 10**9

        @contextmanager
        def activate_generator_slot(handle, *, request_sha256, source_file, slot_request, slot_policy, ordinal):
            nonlocal active, next_slot, slot_record
            read_active_campaign_policy(handle, request_sha256=request_sha256, source_file=source_file)
            require(active is None and type(ordinal) is int and ordinal == next_slot < end,
                    "source slot is concurrent, absent or out of order")
            require(type(slot_request) is bytes and type(slot_policy) is bytes and
                    len(slot_request) <= 65536 and len(slot_policy) <= 65536, "unbounded slot inputs")
            request_digest = sha256(slot_request).hexdigest()
            entry = entries[ordinal]
            require(request_digest == entry["request_sha256"] and sha256(slot_policy).hexdigest() ==
                    entry["policy_sha256"], "active slot identity differs from approved plan")
            name = f"slot-{ordinal:05d}"
            write_marker(args.run, name + "-start.json", {"ordinal": ordinal, "pid": pid,
                         "request_sha256": request_digest})
            ack = args.run / (name + "-ack.json")
            observed_ack = read_slot_ack(ack)
            deadline = observed_ack.get("deadline_monotonic_ns")
            require(observed_ack == {"ordinal": ordinal, "request_sha256": request_digest,
                                     "deadline_monotonic_ns": deadline} and type(deadline) is int and
                    time.monotonic_ns() < deadline <= time.monotonic_ns() + slot_ns,
                    "supervisor slot ACK or deadline differs")
            started = time.monotonic()
            child = object()
            active = (child, request_digest, slot_policy, deadline)
            selected=json.loads(slot_request)["slot"]
            slot_record=dict(ordinal=ordinal,plan=json.loads(raw)["plan_sha256"],
                slot=tuple(selected[key] for key in ("family","regime","split","unit")),
                nonce=object(),bound=False,failed=False)
            # Diagnostic only; the original full-operation deadline is unchanged.
            faulthandler.dump_traceback_later(20, file=sys.stderr)
            try:
                yield child
            finally:
                faulthandler.cancel_dump_traceback_later()
                original=sys.exception()
                record=slot_record
                active=None
                slot_record=None
                for token,state in list(construction_tokens.items()):
                    if state["owner"] is record:
                        construction_tokens.pop(token)
                duration=time.monotonic()-started
                try:
                    require(not record["failed"],"source construction failure is sticky")
                    require(duration<LIMITS["generate"] and time.monotonic_ns()<deadline,
                            "actual source slot deadline exceeded")
                    if original is None:
                        write_marker(args.run,name+"-done.json",dict(ordinal=ordinal,pid=pid,
                                     request_sha256=request_digest,worker_seconds=duration))
                        next_slot+=1
                except BaseException as error:
                    if original is not None:
                        original.add_note("source slot closure also failed: "+str(error))
                    else:
                        raise

        guardian.read_active_campaign_policy = read_active_campaign_policy
        guardian.activate_generator_slot = activate_generator_slot
    def matched_product_sources(root, files):
        require(args.campaign and live and os.getpid() == pid
                and sys.modules.get(guardian.__name__) is guardian
                and Path(root).resolve(strict=True) == args.source.resolve(strict=True),
                "product source custody scope differs")
        require_owned_job()
        return held.matched_source_files(root, files)

    if args.campaign:
        guardian.matched_product_sources = matched_product_sources
        def hold_git_paths(root, paths):
            require(live and os.getpid() == pid and sys.modules.get(guardian.__name__) is guardian,
                    "Git custody worker differs")
            require_owned_job()
            held.hold_git_paths(root, paths)
        guardian.hold_git_paths = hold_git_paths
    guardian.verify_active_worker = verify_active_worker
    guardian.read_active_policy = read_active_policy
    require(guardian.__name__ not in sys.modules, "unexpected preexisting active custody module")
    sys.modules[guardian.__name__] = guardian
    try:
        if generation_binding is not None:
            from pipeline.learned_comparison import authority as i1
            policy_doc = json.loads(policy)
            approval = policy_doc["approval"]
            evidence_root = Path(approval["root"])
            index_ref = approval["index"]
            index = i1._json(i1._read(evidence_root, index_ref["path"], index_ref["sha256"]))
            references = {index_ref["path"]: index_ref["sha256"]}
            for ref in (index["registration"], index["review"], *index["evidence"].values()):
                require(ref["path"] not in references, "duplicate I1 evidence reference")
                references[ref["path"]] = ref["sha256"]
            held.seal_evidence(evidence_root, references)
            protocol_ref = policy_doc["protocol"]["ref"]
            held.seal_evidence(Path(policy_doc["output_root"]),
                               {protocol_ref["path"]: protocol_ref["sha256"]})

            def read_held_evidence(root, path, digest):
                require(live and os.getpid() == pid and sys.modules.get(guardian.__name__) is guardian,
                        "I1 evidence worker differs")
                return held.read_evidence(root, path, digest)

            guardian.read_held_evidence = read_held_evidence
            storage_module, census, verify_native_census_live = census_scope
            census_scope = storage_module.registered_census_scope(
                census, generation_binding, profile_sha256=args.expected_profile_sha256,
                guardian=guardian, verify_live=verify_native_census_live,
            )
        if census_scope is None:
            if args.campaign:
                raise ValueError("registered campaign requires its native census capability")
            result = generator.dispatch_registered_request(raw, custody)
        else:
            with census_scope:
                result = generator.dispatch_registered_campaign(raw, custody)
                require(next_slot == end, "registered campaign returned with an incomplete approved projection")
        require(type(result) is dict and len(json.dumps(result, allow_nan=False).encode()) <= 2**20,
                "registered dispatcher returned nondeclarative or excessive observation")
        if generation_binding is not None:
            _GENERATION_NATIVE_BINDINGS.append(generation_binding)
        return result
    except BaseException:
        if generation_binding is not None:
            generation_binding.close()
        raise
    finally:
        live = False
        active = None
        construction_tokens.clear()
        sys.modules.pop(guardian.__name__, None)


class CheckedImports:
    """Refuse non-inventory origins before an ordinary import executes."""
    def __init__(self, custody):
        self.custody = custody

    def find_distributions(self, context):
        return PathFinder.find_distributions(context)

    def find_spec(self, fullname, path=None, target=None):
        found = PathFinder.find_spec(fullname, path, target)
        if found is not None and found.origin is not None:
            self.custody.identify(found.origin)
        return found


def constrain_source_loader(profile, roots, held, scratch):
    """Check explicit file loaders before a generated module can execute."""
    import re
    original = SourceFileLoader.get_code
    derived = profile["scientific_runtime"].get("derived_python", {})
    require(set(derived) <= {"torch_geometric.nn.conv.le_conv_LEConv_propagate"},
            "unapproved derived source module roster")
    violations = []
    for recipe in derived.values():
        for relative, fingerprint in recipe["recipe"].items():
            kind, _, identity = held.identify(roots["runtime"] / relative)
            require(kind == "runtime" and identity[1] == fingerprint, "derived source recipe differs")

    def checked(loader, fullname):
        try:
            path = Path(loader.path)
            try:
                kind, _, _ = held.identify(path)
            except ValueError:
                # Only an externally pinned source recipe may write executable
                # source into fresh job scratch. Cached bytes have no authority.
                recipe = derived.get(fullname)
                require(recipe is not None and path.resolve(strict=True).parts == path.parts and
                        path.parent == scratch and re.fullmatch(re.escape(fullname) + r"_[a-z0-9_]{8}\.py", path.name),
                        f"unadmitted explicit source loader: {fullname}")
                held.check(scratch, "derived-runtime", {path.name: recipe["identity"]},
                           selected=True, hold_directories=False)
                kind, _, _ = held.identify(path)
            if kind == "derived-runtime":
                require(fullname in derived and path.name.startswith(fullname + "_"),
                        "substituted derived-source module name")
            return original(loader, fullname)
        except (ValueError, OSError) as error:
            # PyG otherwise catches template-load errors and falls back.
            violations.append(str(error))
            raise

    SourceFileLoader.get_code = checked
    return violations


def stage_file(root, stage, observed, started, *, limit=None):
    limit = LIMITS[stage] if limit is None else limit
    seconds = time.monotonic() - started
    require(seconds < limit, f"{stage} actual worker deadline exceeded")
    result = {"stage": stage, "pid": os.getpid(), "observed": observed, "worker_seconds": seconds}
    temporary = root / (stage + ".pending")
    raw = json.dumps(result, allow_nan=False, sort_keys=True).encode("utf-8")
    if root == _GENERATION_LOG_ROOT:
        require(len(raw) <= 16 * 2**20, "generation stage receipt exceeds reserved bound")
    temporary.write_bytes(raw)
    temporary.rename(root / (stage + ".json"))


def require_owned_job(locator=None):
    """The environment names a kernel object. Only live membership grants entry."""
    name = locator or os.environ.get("SOFTQP_SCIENTIFIC_JOB")
    require(name and name.startswith("SoftQP-Lesson-"), "worker has no owned Windows job")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenJobObjectW.restype = wintypes.HANDLE
    api.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    api.GetCurrentProcess.restype = wintypes.HANDLE
    api.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    job = api.OpenJobObjectW(4, False, name)  # JOB_OBJECT_QUERY
    require(job, "worker cannot resolve its live Windows job")
    try:
        contained = wintypes.BOOL()
        require(api.IsProcessInJob(api.GetCurrentProcess(), job, ctypes.byref(contained))
                and contained.value, "worker is outside the nominated Windows job")
    finally:
        api.CloseHandle(job)


def extension_points_disabled():
    """Block legacy third-party extension points in this worker only."""
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetCurrentProcess.restype = wintypes.HANDLE
    api.SetProcessMitigationPolicy.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    api.GetProcessMitigationPolicy.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    # ProcessExtensionPointDisablePolicy from the Windows SDK.
    requested, observed = wintypes.DWORD(1), wintypes.DWORD()
    require(api.SetProcessMitigationPolicy(6, ctypes.byref(requested), ctypes.sizeof(requested))
            and api.GetProcessMitigationPolicy(api.GetCurrentProcess(), 6, ctypes.byref(observed),
                                              ctypes.sizeof(observed)) and observed.value & 1,
            "cannot establish process-local legacy extension mitigation")
    return True


def host_scope(args, stamp):
    approved = stamp["host_native"]
    require(set(approved) == {"file", "identity", "signature_receipt_sha256"}, "invalid host-native scope")
    path = Path(approved["file"])
    require(path.is_absolute() and path.resolve(strict=True).parts == path.parts and path.name.casefold() == "mpoav.dll",
            "substituted host-native path")
    receipt = json.loads(load(args.profile / "host-native-receipt.json", approved["signature_receipt_sha256"]))
    require(receipt["status"] == "Valid" and receipt["path"] == str(path) and
            receipt["sha256"] == approved["identity"][1] and
            receipt["publisher"].startswith("CN=Microsoft Windows, O=Microsoft Corporation,"),
            "unapproved host-native signature")
    return path.parent, {path.name: approved["identity"]}


def loaded_native(custody, roots):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetCurrentProcess.restype = wintypes.HANDLE
    proc = api.GetCurrentProcess()
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE,
                                          wintypes.LPWSTR, wintypes.DWORD]
    handles = (wintypes.HMODULE * 2048)()
    needed = wintypes.DWORD()
    require(psapi.EnumProcessModules(proc, handles, ctypes.sizeof(handles), ctypes.byref(needed)),
            "cannot enumerate loaded Windows binaries")
    require(needed.value <= ctypes.sizeof(handles), "loaded Windows binary inventory truncated")
    output = []
    windows = Path(os.environ["SystemRoot"]).resolve(strict=True)
    for handle in handles[:needed.value // ctypes.sizeof(wintypes.HMODULE)]:
        name = ctypes.create_unicode_buffer(32768)
        require(0 < psapi.GetModuleFileNameExW(proc, handle, name, len(name)) < len(name),
                "unavailable loaded Windows binary path")
        path = Path(name.value).resolve(strict=True)
        for kind, root in roots.items():
            if path.is_relative_to(root):
                actual_kind, relative, identity = custody.identify(path)
                require(kind == actual_kind, "native binary root differs")
                output.append(dict(root=kind, path=relative, sha256=identity[1]))
                break
        else:
            require(any(path.is_relative_to(windows / child) for child in ("System32", "WinSxS")),
                    f"external native binary: {path}")
            # The Windows system binaries remain the host trust boundary.
            from hashlib import file_digest
            with path.open("rb") as handle:
                os_sha = file_digest(handle, "sha256").hexdigest()
            output.append(dict(root="windows", path=path.relative_to(windows).as_posix(), sha256=os_sha))
    return sorted(output, key=lambda row: (row["root"], row["path"]))


def import_runtime(profile, manifest, roots, held, *, fixtures, product=True):
    runtime, base, source = (roots[key] for key in ("runtime", "base", "source"))
    site = runtime / "Lib" / "site-packages"
    cmeel = site / "cmeel.prefix" / "lib" / "python3.12" / "site-packages"
    sys.prefix = sys.exec_prefix = str(runtime)
    sys.path[:] = [str(base / "DLLs"), str(base / "Lib"), str(base), str(site), str(cmeel),
                   str(source / "data-pipeline")]
    guard = CheckedImports(held)
    position = sys.meta_path.index(PathFinder)
    sys.meta_path[position] = guard
    modules = {}
    for name, expected in profile["imported_origins"].items():
        module = importlib.import_module(name)
        kind, rel, identity = held.identify(module.__spec__.origin)
        require(kind == "runtime" and rel == expected["relative_path"] and identity[1] == expected["sha256"]
                and rel in manifest["module_owners"], f"actual mapped package origin differs: {name}")
        modules[name] = {"distribution": manifest["module_owners"][rel], "path": rel, "sha256": identity[1]}
    pipeline_sources = sorted(rel for rel in manifest["source"]
                              if rel.startswith("data-pipeline/pipeline/") and rel.endswith(".py"))
    for expected in pipeline_sources if product else ():
        name = expected.removeprefix("data-pipeline/").removesuffix(".py").removesuffix("/__init__")
        name = name.replace("/", ".")
        module = importlib.import_module(name)
        kind, relative, identity = held.identify(module.__spec__.origin)
        require(kind == "source" and relative == expected, "product origin differs")
        modules[name] = {"path": relative, "sha256": identity[1]}
    import torch
    import threadpoolctl
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    limiter = threadpoolctl.threadpool_limits(1)
    require(torch.version.cuda is None and torch.get_num_threads() == torch.get_num_interop_threads() == 1,
            "CPU thread or CUDA admission failed")
    require(all(row["num_threads"] == 1 for row in threadpoolctl.threadpool_info()), "native thread limit")
    # Append only the separately checked test-tool path, after all runtime packages.
    if fixtures:
        sys.path.extend((str(roots["tools"]), str(source / "tests")))
    return modules, limiter


def learning_component(args, stamp):
    return source_code(args.profile / "learning_runtime.py", stamp["learning_runtime_sha256"])


def wait_marker(path, maximum=10):
    deadline = time.monotonic() + maximum
    while not path.is_file():
        require(time.monotonic() < deadline, f"owned marker deadline: {path.name}")
        time.sleep(.02)
    return path



def check_learning_parent(owner):
    class ProcessEntry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("image", wintypes.WCHAR * 260)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    api.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = api.CreateToolhelp32Snapshot(2, 0)
    require(snapshot != ctypes.c_void_p(-1).value, "cannot observe learning parent ancestry")
    processes = {}
    try:
        item = ProcessEntry()
        item.size = ctypes.sizeof(item)
        observed = api.Process32FirstW(snapshot, ctypes.byref(item))
        while observed:
            processes[item.pid] = (item.parent, item.image.casefold())
            observed = api.Process32NextW(snapshot, ctypes.byref(item))
    finally:
        api.CloseHandle(snapshot)
    child_parent, _ = processes.get(os.getpid(), (None, None))
    launcher_parent, launcher_image = processes.get(child_parent, (None, None))
    require(owner in processes and (child_parent == owner or
            (launcher_image == "python.exe" and launcher_parent == owner)), "learning owner process ancestry differs")

def leaf_launch(args, stamp):
    require(args.learning_child and args.worker and not args.learning and not args.campaign and
            stamp["source_kind"] == "committed-product-checkout"
            and args.run.name == "worker" and args.tools is None and args.owning_job,
            "leaf launch outside committed fixed learning scope")
    helper = learning_component(args, stamp)
    path = wait_marker(args.run / "learning-launch.json")
    require(path.stat().st_size <= 8192, "unbounded learning leaf descriptor")
    raw = load(path, args.expected_learning_launch_sha256)
    spec = helper["canonical"](raw)
    require(set(spec) == {"schema", "nonce", "operation", "method", "seed", "profile_sha256",
                         "request_sha256", "policy_sha256", "deadline_monotonic_ns", "owner", "boot_sha256"}
            and spec["schema"] == "softqp.r4.learning-leaf/1"
            and spec["operation"] in helper["OPERATIONS"] and spec["method"] in helper["METHODS"]
            and spec["seed"] in (41001, 41002, 41003)
            and spec["profile_sha256"] == args.expected_profile_sha256
            and all(helper["hex_digest"](spec[key]) for key in ("request_sha256", "policy_sha256", "boot_sha256"))
            and type(spec["nonce"]) is str and len(spec["nonce"]) == 32
            and all(ch in "0123456789abcdef" for ch in spec["nonce"])
            and type(spec["owner"]) is int and spec["owner"] > 0
            and type(spec["deadline_monotonic_ns"]) is int and
            time.monotonic_ns() < spec["deadline_monotonic_ns"] <= time.monotonic_ns() + LEARNING_LIMIT * 10**9,
            "learning leaf descriptor differs")
    check_learning_parent(spec["owner"])
    return helper, spec


def create_learning_child(args, helper, root, payload):
    # Nested Windows jobs preserve teardown at both ownership levels. The
    # inherited outer job is checked by the actual Python image before admission.
    from pipeline.learned_comparison.native_labels import _OwnedWorker
    locator = os.environ["SOFTQP_SCIENTIFIC_JOB"]
    data = helper["encode"](payload)
    command = [
        str(args.python), "-I", "-S", "-B", "-u", "-X", "pycache_prefix=" + str(root / "empty-bytecode-prefix"),
        str(Path(__file__).resolve()), "--worker", "--learning-child", "--owning-job", locator,
        "--python", str(args.python), "--base-python", str(args.base_python), "--profile", str(args.profile),
        "--source", str(args.source), "--run", str(root), "--expected-profile-sha256", args.expected_profile_sha256,
        "--expected-learning-launch-sha256", helper["digest"](data),
    ]
    child = _OwnedWorker(root, command, args.python, nonce=payload["nonce"])
    try:
        with (root / "learning-launch.pending").open("xb") as handle:
            handle.write(data)
        (root / "learning-launch.pending").rename(root / "learning-launch.json")
    except BaseException:
        child.close()
        raise
    return child


def learning_installed(args, helper, spec, observation, started):
    seconds = time.monotonic() - started
    require(seconds < LIMITS["scan"], "learning leaf installed-file deadline")
    audit = dict(full_files=True, read_only=True, distributions=49,
                 full_source_files_checked=observation["wheel_source_files"],
                 profile_sha256=args.expected_profile_sha256)
    installed = dict(nonce=spec["nonce"], pid=os.getpid(), audit=audit, seconds=seconds)
    content = helper["encode"](installed)
    with (args.run / "installed.pending").open("xb") as handle:
        handle.write(content)
    (args.run / "installed.pending").rename(args.run / "installed.json")
    ack = wait_marker(args.run / "import-ack.json")
    require(read_marker(ack) == {"installed_sha256": helper["digest"](content)}, "learning leaf import ACK differs")
    return audit, installed


def hold_learning_boot(args, held, helper, spec):
    path = wait_marker(args.run / "boot.json")
    # The task can contain the fixed per-head inventory, but no input paths.
    require(path.stat().st_size <= 2**24, "learning leaf boot exceeds bounded task size")
    raw = load(path, spec["boot_sha256"])
    boot = helper["canonical"](raw)
    task = boot["task"]
    operation = "train" if spec["operation"] == "train-model" else "calibrate"
    expected = {key: spec[key] for key in ("operation", "request_sha256", "policy_sha256", "profile_sha256")}
    require(set(boot) == {"nonce", "task", "authority"} and boot["authority"] == expected
            and boot["nonce"] == spec["nonce"] and task["operation"] == operation
            and task["method"] == spec["method"] and task["seed"] == spec["seed"]
            and helper["hex_digest"](task["permit_scope"]), "learning boot scope differs from fixed descriptor")
    held.check(args.run, "learning-boot", {path.name: [len(raw), spec["boot_sha256"]]},
               selected=True, hold_directories=False)


def require_learning_leaf(args, held, roots, spec, violations):
    require_owned_job(args.owning_job)
    require(not violations and time.monotonic_ns() < spec["deadline_monotonic_ns"],
            "learning leaf source/deadline custody invalidated")
    module = sys.modules.get("pipeline.learned_comparison.training_worker")
    require(module is not None, "fixed learning worker source is absent")
    kind, relative, _ = held.identify(module.__spec__.origin)
    require(kind == "source" and relative == "data-pipeline/pipeline/learned_comparison/training_worker.py",
            "fixed learning leaf source differs")
    loaded_native(held, roots)


def native_component(args, stamp):
    return source_code(args.profile / "native_runtime.py", stamp["native_runtime_sha256"])


def native_leaf_launch(args, stamp):
    require(args.native_child and args.worker and not (args.native or args.learning or args.learning_child
            or args.campaign) and args.owning_job and args.tools is None and
            source_kind_allowed(stamp, args.native_fixture),
            "native leaf outside fixed operation")
    helper = native_component(args, stamp)
    path = wait_marker(args.run / "native-launch.json")
    require(path.stat().st_size <= 8192, "native launch descriptor exceeds size")
    spec = helper["canonical"](load(path, args.expected_native_launch_sha256))
    helper["check_leaf"](spec, args.expected_profile_sha256, fixture_only=args.native_fixture)
    require(args.run.name == f"worker-{spec['generation']:04d}" and args.run.parent.name == "native-run",
            "native leaf namespace differs")
    check_learning_parent(spec["owner"])
    return helper, spec


def create_native_child(args, helper, root, payload, *, heldout=False):
    from pipeline.learned_comparison.native_labels import _OwnedWorker

    data = helper["encode"](payload)
    command = [
        str(args.python), "-I", "-S", "-B", "-u", "-X", "pycache_prefix=" + str(root / "empty-bytecode-prefix"),
        str(Path(__file__).resolve()), "--worker", "--heldout-child" if heldout else "--native-child",
        "--owning-job", os.environ["SOFTQP_SCIENTIFIC_JOB"],
        "--python", str(args.python), "--base-python", str(args.base_python), "--profile", str(args.profile),
        "--source", str(args.source), "--run", str(root), "--expected-profile-sha256", args.expected_profile_sha256,
        "--expected-native-launch-sha256", helper["digest"](data),
    ]
    if heldout and args.heldout_fixture:
        command.append("--heldout-fixture")
    elif not heldout and args.native_fixture:
        command.append("--native-fixture")
    child = _OwnedWorker(root, command, args.python, nonce=payload["nonce"])
    try:
        with (root / "native-launch.pending").open("xb") as handle:
            handle.write(data)
        (root / "native-launch.pending").rename(root / "native-launch.json")
    except BaseException:
        child.close()
        raise
    return child


def heldout_component(args, stamp):
    return source_code(args.profile / "heldout_runtime.py", stamp["heldout_runtime_sha256"])


def candidate_component(args, stamp):
    return source_code(args.profile / "evaluation_runtime.py", stamp["evaluation_runtime_sha256"])


def candidate_bake(args, stamp, launch):
    require(bool(args.bake) == bool(args.expected_bake_sha256) == (args.candidate or args.candidate_recover),
            "candidate bake requires its independent digest and fixed route")
    if not (args.candidate or args.candidate_recover):
        return None
    require(launch is not None and args.bake not in (args.request, args.policy)
            and args.bake.stat().st_size <= 2**22, "candidate bake descriptor exceeds bounded scope")
    helper = candidate_component(args, stamp)
    raw = load(args.bake, args.expected_bake_sha256)
    return helper, raw, helper["scoped_bake"](raw, args.expected_bake_sha256, *launch,
                                              args.expected_profile_sha256)


def recovery_policy(args, bake):
    require(bool(args.recovery) == bool(args.expected_recovery_sha256) == args.candidate_recover,
            "candidate recovery requires its fixed policy and independent digest")
    if not args.candidate_recover:
        return None
    require(args.recovery.stat().st_size <= 8192, "candidate recovery policy exceeds bound")
    helper, _, descriptor = bake
    policy = helper["recovery_scope"](load(args.recovery, args.expected_recovery_sha256),
                                      args.expected_recovery_sha256, descriptor, args.expected_bake_sha256)
    output = Path(policy["output_root"])
    original = json.loads(load(args.policy, args.expected_policy_sha256))
    inputs = original["inputs"]
    metadata = tuple(Path(inputs[name]) for name in ("metadata", "roster_root"))
    inference = tuple(Path(row["trust"][name]) for row in inputs["roster"]
                      for name in ("root", "bundle_root", "preprocessing_root", "frozen_root")
                      if name in row["trust"])
    admission = tuple(Path(inputs["admission"][name]) for name in
                      ("root", "output_root", "product_root", "engine_root", "design_root")
                      if name in inputs["admission"])
    protected = (args.run, args.source, args.profile, args.python.parents[1], args.base_python.parent,
                 *metadata, *inference, *admission, *(Path(original["scope"][name])
                 for name in ("test_root", "native_root", "proof_root", "frontier_root")))
    require(all(not (output.is_relative_to(path) or path.is_relative_to(output)) for path in protected),
            "candidate recovery output overlaps protected scope")
    require(output.parent.resolve(strict=True).parts == output.parent.parts
            and shutil.disk_usage(output.parent).free >= 20 * 2**30,
            "candidate recovery output volume differs or has less than 20 GiB free")
    return policy


def candidate_leaf_launch(args, stamp):
    require(args.candidate_child and args.worker and args.owning_job and args.tools is None
            and not (args.native or args.native_child or args.native_fixture or args.learning
                     or args.learning_child or args.campaign or args.heldout or args.heldout_child
                     or args.candidate or args.candidate_recover)
            and source_kind_allowed(stamp, args.heldout_fixture),
            "candidate leaf outside fixed evaluated scope")
    helper = candidate_component(args, stamp)
    path = wait_marker(args.run / "candidate-launch.json")
    require(path.stat().st_size <= 2**20, "candidate leaf descriptor exceeds bound")
    spec = helper["canonical"](load(path, args.expected_candidate_launch_sha256))
    helper["check_leaf"](spec, profile=args.expected_profile_sha256, fixture=args.heldout_fixture)
    require(args.run.name == f"worker-{spec['slot_floor']:06d}", "candidate leaf namespace differs")
    check_learning_parent(spec["owner"])
    return helper, spec


def create_candidate_child(args, helper, root, payload):
    from pipeline.learned_comparison.native_labels import _OwnedWorker

    data = helper["encode"](payload)
    command = [
        str(args.python), "-I", "-S", "-B", "-u", "-X", "pycache_prefix=" + str(root / "empty-bytecode-prefix"),
        str(Path(__file__).resolve()), "--worker", "--candidate-child",
        "--owning-job", os.environ["SOFTQP_SCIENTIFIC_JOB"],
        "--python", str(args.python), "--base-python", str(args.base_python), "--profile", str(args.profile),
        "--source", str(args.source), "--run", str(root), "--expected-profile-sha256", args.expected_profile_sha256,
        "--expected-candidate-launch-sha256", helper["digest"](data),
    ]
    if args.heldout_fixture:
        command.append("--heldout-fixture")
    child = _OwnedWorker(root, command, args.python, nonce=payload["nonce"])
    try:
        helper["write_marker"](root / "candidate-launch.json", payload)
    except BaseException:
        child.close()
        raise
    return child


def heldout_leaf_launch(args, stamp):
    fixture = args.heldout_fixture
    require(args.heldout_child and args.worker and args.owning_job and args.tools is None
            and not (args.native or args.native_child or args.native_fixture or args.learning
                     or args.learning_child or args.campaign or args.heldout)
            and source_kind_allowed(stamp, fixture),
            "held-out leaf outside fixed evaluated native scope")
    helper = heldout_component(args, stamp)
    path = wait_marker(args.run / "native-launch.json")
    require(path.stat().st_size <= 8192, "held-out leaf descriptor exceeds size")
    spec = helper["canonical"](load(path, args.expected_native_launch_sha256))
    helper["check_leaf"](spec, args.expected_profile_sha256, fixture)
    require(args.run.name == f"worker-{spec['generation']:04d}", "held-out leaf namespace differs")
    check_learning_parent(spec["owner"])
    return helper, spec


def require_native_leaf(args, held, roots, spec, violations):
    require_owned_job(args.owning_job)
    require(not violations and time.monotonic_ns() < spec["deadline_monotonic_ns"],
            "native leaf source/deadline custody invalidated")
    module = sys.modules.get("pipeline.learned_comparison.native_labels")
    require(module is not None, "fixed native module is absent")
    kind, relative, _ = held.identify(module.__spec__.origin)
    require((kind, relative) == ("source", "data-pipeline/pipeline/learned_comparison/native_labels.py"),
            "fixed native leaf source differs")
    loaded_native(held, roots)


def worker(args):
    started = time.monotonic()
    if args.campaign:
        generation_worker_scratch(args.run)
    require(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and
            sys.flags.optimize == 0 and sys.pycache_prefix == str(args.run / "empty-bytecode-prefix") and
            not Path(sys.pycache_prefix).exists(), "isolated no-site and unused bytecode prefix required")
    native_child = args.native_child or args.heldout_child
    nested = args.learning_child or native_child or args.candidate_child
    require_owned_job(args.owning_job if nested else None)
    extension_points_disabled()
    profile, stamp, manifest = configuration(args)
    launch = launch_inputs(args, stamp)
    export_scope = export_bounds(args, launch) if args.pack_export else None
    if args.campaign:
        require(stamp["format"] == "softqp.product-runtime-custody/v2"
                and "generation_native" in stamp,
                "registered source campaign requires a verified v2 generation-native profile")
    generation_storage_scope(args, launch)
    require(not nested or launch is None,
            "leaf accepts only its owned launch descriptor")
    require(bool(args.expected_candidate_launch_sha256) == args.candidate_child,
            "candidate descriptor digest outside leaf route")
    bake = candidate_bake(args, stamp, launch)
    recovery = recovery_policy(args, bake)
    leaf = (leaf_launch(args, stamp) if args.learning_child else
            native_leaf_launch(args, stamp) if args.native_child else
            heldout_leaf_launch(args, stamp) if args.heldout_child else
            candidate_leaf_launch(args, stamp) if args.candidate_child else None)
    fixtures = (launch is None and leaf is None) or ((args.native_fixture or args.heldout_fixture) and not nested)
    roots = dict(runtime=Path(sys.executable).parents[1].resolve(strict=True),
                 base=Path(sys.base_prefix).resolve(strict=True), source=args.source)
    if fixtures:
        require(args.tools is not None, "excluded controls need the admitted test-only bridge")
        roots["tools"] = args.tools
    require(Path(sys._base_executable).resolve() == roots["base"] / "python.exe", "unexpected active base executable")
    custody = source_code(args.profile / "custody.py", stamp["custody_module_sha256"])
    host_root, host_manifest = host_scope(args, stamp)
    with custody["HeldInventory"]() as held:
        for kind, root in roots.items():
            held.check(root, kind, manifest[kind], selected=(kind == "source" and (
                not fixtures or stamp["source_kind"] == "committed-product-checkout")))
        if args.campaign:
            record = stamp["generation_native"]
            native_root = args.profile / "generation-native"
            native_members = {
                name: [member["bytes"], member["sha256"]]
                for name, member in record["members"].items()
            }
            held.check(native_root, "generation-native", native_members, selected=True)
            roots["generation-native"] = native_root
        held.check(host_root, "host-native", host_manifest, selected=True)
        sys.prefix = sys.exec_prefix = str(roots["runtime"])
        sys.path.append(str(roots["runtime"] / "Lib" / "site-packages"))
        checker = source_code(args.profile / "check_lock.py", stamp["engine_checker_sha256"])
        # The held complete byte inventory checks every source file. The engine's
        # metadata gate authenticates its wheel-record plan, notices and defaults.
        lock = checker["check"](args.profile, args.expected_profile_sha256, full=False)
        expected_source_count = sum(row["source_file_count"] for row in profile["distributions"])
        require(lock["distributions"] == len(profile["distributions"]) == 49, "wrong distribution count")
        # Independently verify each wheel RECORD byte identity as well, without reopening data.
        import base64
        from importlib import metadata
        actual_source_count = 0
        for dist in metadata.distributions():
            for rel, recorded, size in checker["source_manifest"](dist, roots["runtime"]):
                actual_size, hex_digest = manifest["runtime"][rel]
                require(recorded == "sha256=" + base64.urlsafe_b64encode(bytes.fromhex(hex_digest)).decode().rstrip("=")
                        and actual_size == size, f"wheel RECORD differs from held bytes: {rel}")
                actual_source_count += 1
        require(actual_source_count == expected_source_count, "incomplete RECORD byte verification")
        held.recheck_names()
        scan = dict(distributions=49, wheel_source_files=expected_source_count,
                    inventory={kind: len(manifest[kind]) for kind in roots if kind in manifest}, handles_held=True,
                    executable=str(Path(sys.executable).resolve()), base_executable=str(Path(sys._base_executable).resolve()))
        if leaf is None:
            stage_file(args.run, "scan", scan, started)
        else:
            if native_child:
                descriptor = args.run / "native-launch.json"
                held.check(args.run, "native-boot",
                           {descriptor.name: [descriptor.stat().st_size, args.expected_native_launch_sha256]},
                           selected=True, hold_directories=False)
            elif args.candidate_child:
                descriptor = args.run / "candidate-launch.json"
                held.check(args.run, "candidate-boot",
                           {descriptor.name: [descriptor.stat().st_size, args.expected_candidate_launch_sha256]},
                           selected=True, hold_directories=False)
            audit, installed = learning_installed(args, *leaf, scan, started)
        started = time.monotonic()
        imports_start_ns = time.perf_counter_ns()
        if native_child:
            require_owned_job(args.owning_job)
            require(time.monotonic_ns() < leaf[1]["deadline_monotonic_ns"], "native import lease expired")
            held.recheck_names()
        if stamp.get("derived_python"):
            independent = load_derived_recipe_receipt(args.profile, stamp)
            row, = independent["observed"]
            declared = stamp["derived_python"][row["module"]]
            require(declared["identity"] == [row["bytes"], row["sha256"]] and
                    declared["recipe"]["Lib/site-packages/torch_geometric/nn/conv/propagate.jinja"] ==
                    row["template_sha256"], "independent derived-source receipt differs")
        violations = constrain_source_loader(profile, roots, held, args.run)
        imported, limiter = import_runtime(profile, manifest, roots, held, fixtures=fixtures, product=leaf is None)
        roots["host-native"] = host_root
        controls = source_code(args.profile / "controls.py", stamp["controls_sha256"])
        # The test-only fixture tooling stays outside registered execution.
        if fixtures:
            controls["warm_imports"]()
        defaults = None if recovery else controls["live_defaults"](args.profile, stamp)
        if leaf is not None:
            helper, spec = leaf
            if native_child:
                from pipeline.learned_comparison import native_labels
            elif args.candidate_child:
                from pipeline.learned_comparison import evaluation_worker
            else:
                hold_learning_boot(args, held, helper, spec)
                from pipeline.learned_comparison import training_worker
        stage_file(args.run, "imports", dict(modules=imported, defaults_sha256=defaults,
                    native=loaded_native(held, roots), isolated=True, site_hooks_run=False,
                    legacy_extension_points_disabled=True), started)
        imports_seconds = time.monotonic() - started
        started = time.monotonic()
        if native_child:
            def live():
                require_native_leaf(args, held, roots, spec, violations)
            live()
            from contextlib import contextmanager
            @contextmanager
            def hold_stage(expected):
                with custody["HeldInventory"]() as commands:
                    commands.check(args.run, "native-stage", expected, selected=True, hold_directories=False)
                    live()
                    yield
                    commands.recheck_names()
                    live()
            native_labels.main_verified(args.run, spec, require_live=live, hold_stage=hold_stage,
                                        audit=audit, installed=installed, import_seconds=imports_seconds)
        elif args.candidate_child:
            def live():
                require_owned_job(args.owning_job)
                require(not violations and time.perf_counter_ns() < spec["deadline_ns"],
                        "candidate leaf source/deadline custody invalidated")
                require(held.identify(evaluation_worker.__spec__.origin)[:2] ==
                        ("source", "data-pipeline/pipeline/learned_comparison/evaluation_worker.py"),
                        "fixed candidate leaf source differs")
                loaded_native(held, roots)
            live()
            helper["write_marker"](args.run / "candidate-imported.json", dict(
                nonce=spec["nonce"], pid=os.getpid(), start_ns=imports_start_ns, end_ns=time.perf_counter_ns()))
            model_binding, heads = helper["leaf_models"](spec)
            live()
            helper["write_marker"](args.run / "ready.json", dict(nonce=spec["nonce"], pid=os.getpid(), heads=heads))
            ack = helper["canonical"](wait_marker(args.run / "startup-ack.json").read_bytes())
            require(set(ack) == {"startup_sha256"} and helper["sha"](ack["startup_sha256"]),
                    "candidate startup receipt acknowledgement differs")
            evaluation_worker.main_verified(args.run, slot_floor=spec["slot_floor"],
                                            settings_hashes=spec["settings_hashes"], model_binding=model_binding,
                                            startup_sha256=ack["startup_sha256"],
                                            require_live=live, deadline_ns=spec["deadline_ns"])
        elif args.heldout or args.heldout_fixture or args.candidate or recovery:
            helper = heldout_component(args, stamp)
            def live():
                require_owned_job()
                require(not violations, "source loader invalidated held-out custody")
            dispatch_candidate = None
            live_callback = live
            def spawn(root, payload):
                return create_native_child(args, helper, root, payload, heldout=True)
            if recovery:
                component, _, descriptor = bake
                write_marker(args.run, "recovery-start.json", {"pid": os.getpid()})
                lease = read_marker(wait_marker(args.run / "recovery-clock.json"))
                deadline = lease["deadline_ns"]
                require(lease["pid"] == os.getpid() and type(deadline) is int
                        and time.perf_counter_ns() < deadline, "recovery administrative lease differs")
                def readonly_live():
                    live()
                    require(time.perf_counter_ns() < deadline, "candidate recovery deadline")
                readonly_live()
                timer = component["timer_receipt"](descriptor)
                terminal = Path(recovery["terminal_root"]) / "receipt.json"
                require(terminal.stat().st_size <= 2**24, "candidate terminal receipt exceeds bound")
                reason = component["terminal_recovery_scope"](
                    json.loads(load(terminal, recovery["terminal_sha256"])), bake=descriptor,
                    policy=recovery, source_manifest=stamp["source_manifest_sha256"], timer=timer,
                )
                from pipeline.learned_comparison import candidate_recovery
                def dispatch_candidate(token):
                    observed = candidate_recovery.project(
                        launch[0], token, bake=descriptor, original_policy=launch[1], policy=recovery,
                        expected_recovery=args.expected_recovery_sha256, termination=reason,
                        require_live=readonly_live,
                    )
                    readonly_live()
                    load(terminal, recovery["terminal_sha256"])
                    return observed
                live_callback, spawn = readonly_live, None
            elif bake is not None:
                component, raw, _ = bake
                deadline_ns = int(os.environ["SOFTQP_CANDIDATE_DEADLINE_NS"])
                def dispatch_candidate(token):
                    return component["dispatch"](
                        args, held, launch, raw, args.expected_bake_sha256, heldout_token=token, verify_live=live,
                        create_child=lambda root, payload: create_candidate_child(args, component, root, payload),
                        deadline_ns=deadline_ns,
                    )
            result = helper["dispatch"](
                args, held, launch, verify_live=live_callback, create_child=spawn,
                fixture=args.heldout_fixture,
                dispatch_candidate=dispatch_candidate,
                read_only=recovery is not None,
            )
            stage_file(args.run, "candidate-recovery" if recovery else "heldout-inputs", result, started, limit=86400)
        elif args.native or args.native_fixture:
            helper = native_component(args, stamp)
            def live():
                require_owned_job()
                require(not violations, "source loader contract invalidated native custody")
            result = helper["dispatch_native"](
                args, held, launch, verify_live=live,
                create_child=lambda root, payload: create_native_child(args, helper, root, payload),
                fixture_only=args.native_fixture,
            )
            stage_file(args.run, "native", result, started, limit=helper["canonical"](launch[1])["scope"]["max_wall_seconds"])
        elif leaf is not None:
            def live():
                require_learning_leaf(args, held, roots, spec, violations)
            live()
            training_worker.main_verified(args.run, spec["nonce"], require_live=live, audit=audit,
                                          installed=installed, import_seconds=imports_seconds)
        elif args.learning:
            helper = learning_component(args, stamp)
            def live():
                require_owned_job()
                require(not violations, "source loader contract invalidated learning custody")
            result = helper["dispatch_learning"](
                args, held, launch, verify_live=live,
                create_child=lambda root, payload: create_learning_child(args, helper, root, payload),
            )
            stage_file(args.run, "learn", result, started, limit=LEARNING_LIMIT)
        elif fixtures:
            problem, evidence, observation = controls["reference"]()
            stage_file(args.run, "reference", observation, started)
            for stage, operation in (
                ("cold", lambda: controls["cold"](problem, evidence)),
                ("gradient", controls["gradient"]), ("reader", lambda: controls["reader"](args.run))
            ):
                started = time.monotonic()
                stage_file(args.run, stage, operation(), started)
        elif args.pack_export:
            from pipeline.learned_comparison import pack_export
            guardian = ModuleType("softqp_pack_export_custody")
            def verify_export_live():
                require_owned_job()
                require(not violations and args.pack_export and not args.campaign
                        and held.identify(pack_export.__file__)[:2] == (
                            "source", "data-pipeline/pipeline/learned_comparison/pack_export.py"),
                        "pack export source/runtime custody differs")
            guardian.verify_live = verify_export_live
            require(guardian.__name__ not in sys.modules, "duplicate export custody")
            sys.modules[guardian.__name__] = guardian
            try:
                verify_export_live()
                observed = pack_export.export(args.policy, policy_sha256=args.expected_policy_sha256,
                    frontier_sha256=args.expected_export_frontier_sha256,
                    supervisor_sha256=args.expected_export_supervisor_sha256)
                verify_export_live()
                stage_file(args.run, "generate", {"inventory_sha256": observed}, started, limit=export_scope[0])
            finally:
                sys.modules.pop(guardian.__name__, None)
        else:
            limit = campaign_bounds(args, launch)[2] if args.campaign else LIMITS["generate"]
            stage_file(args.run, "generate", dispatch_registered(args, stamp, held, *launch, violations), started, limit=limit)
        started = time.monotonic()
        held.recheck_names()
        origins = {}
        for name, module in tuple(sys.modules.items()):
            origin = getattr(getattr(module, "__spec__", None), "origin", None)
            if origin and origin not in ("built-in", "frozen"):
                kind, relative, identity = held.identify(origin)
                origins[name] = {"root": kind, "path": relative, "sha256": identity[1]}
        require(not violations, f"explicit source loader refusal: {violations[:4]}")
        stage_file(args.run, "final", dict(modules=origins, native=loaded_native(held, roots)), started)



def owned_job_pids(job):
    """Return a complete current inventory from the owned Windows job."""
    class Members(ctypes.Structure):
        _fields_ = [("assigned", wintypes.DWORD), ("count", wintypes.DWORD),
                    ("ids", ctypes.c_size_t * 16)]
    members = Members()
    require(job.api.QueryInformationJobObject(job.handle, 3, ctypes.byref(members),
            ctypes.sizeof(members), None), "cannot query owned process tree")
    require(members.assigned == members.count <= 16, "incomplete owned process inventory")
    return tuple(members.ids[:members.count])


def sample_owned_peak(sample, pid, current_members):
    """Ignore an inaccessible PID only after confirming it left the owned job."""
    try:
        return sample(pid)[1]
    except OSError:
        if pid in current_members():
            raise
        return 0


def read_published_phase(path, deadline, *, clock=time.monotonic, sleep=time.sleep, tick=None):
    """Read an atomically published result with a bounded Windows sharing retry."""
    retry_until = min(deadline, clock() + 1.0)
    while True:
        try:
            raw = path.read_bytes()
        except PermissionError:
            remaining = retry_until - clock()
            if remaining <= 0:
                raise
            if tick is not None:
                tick()
            sleep(min(.01 if tick is not None else .025, remaining))
            continue
        if tick is not None:
            tick()
        require(clock() < deadline, "phase result read exceeded its deadline")
        return raw



def require_sampled_memory(peak, recovery):
    require(peak < RSS, "owned process working-set limit exceeded")
    if recovery:
        require(peak < 4 * 2**30, "candidate recovery combined RSS cap exceeded")

def require_watchdog_deadline(watchdog):
    if watchdog is not None and watchdog.now() >= watchdog.deadline:
        raise TimeoutError("candidate 24-hour bake deadline")


def supervise(args):
    require(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
            and not sys.flags.optimize, "isolated no-site supervisor required")
    _, stamp, manifest = configuration(args)
    launch = launch_inputs(args, stamp)
    pack_export = getattr(args, "pack_export", False)
    export_scope = export_bounds(args, launch) if pack_export else None
    if export_scope:
        roots = [Path(p).resolve(strict=True) for p in export_scope[1]["artifact_roots"]]
        require(not any(args.run.is_relative_to(root) or root.is_relative_to(args.run) for root in roots),
                "export supervisor must be outside accounted artifact roots")
    generation_policy = generation_storage_scope(args, launch)
    require(sum((args.learning, args.campaign, pack_export, args.native, args.native_fixture,
                 args.heldout, args.heldout_fixture or args.candidate or args.candidate_recover)) <= 1
            and not (args.candidate and args.candidate_recover)
            and not (args.learning_child or args.native_child or args.heldout_child
                     or args.candidate_child or args.owning_job or args.expected_candidate_launch_sha256),
            "mutually exclusive fixed launch modes")
    bake = candidate_bake(args, stamp, launch)
    recovery = recovery_policy(args, bake)
    if args.learning:
        request, policy, _ = learning_component(args, stamp)["learning_scope"](launch, args.expected_profile_sha256)
        require(Path(policy["admission"]["product_root"]).resolve(strict=True).parts == args.source.parts,
                "learning authority product root differs from committed worker source")
    native_limit = None
    if args.native or args.native_fixture:
        _, native_policy, _ = native_component(args, stamp)["native_scope"](
            launch, args.expected_profile_sha256, fixture_only=args.native_fixture)
        if args.native:
            require(Path(native_policy["admission"]["product_root"]).resolve(strict=True).parts == args.source.parts,
                    "native authority product root differs from committed worker source")
        else:
            require(args.tools is not None, "native software control requires admitted test tools")
        native_limit = native_policy["scope"]["max_wall_seconds"]
    heldout_limit = None
    if args.heldout or args.heldout_fixture or args.candidate or recovery:
        _, policy = heldout_component(args, stamp)["scope"](
            launch, args.expected_profile_sha256, args.heldout_fixture,
            candidate=args.candidate or bool(recovery))
        if not args.heldout_fixture:
            require(Path(policy["inputs"]["admission"]["product_root"]).resolve(strict=True).parts == args.source.parts,
                    "held-out authority source root differs")
        else:
            require(args.tools is not None, "held-out software control requires admitted test tools")
        heldout_limit = 86400
    campaign = campaign_bounds(args, launch) if args.campaign else None
    campaign_terminals = []
    campaign_observations = []
    protected = (args.source, args.profile, args.python.parents[1], args.base_python.parent, args.tools)
    require(not any(args.run.is_relative_to(root) for root in protected if root is not None),
            "qualification scratch is inside a protected input root")
    require(shutil.disk_usage(args.run.parent).free >= 20 * 2**30, "external free disk below 20 GiB")
    args.run.mkdir()
    # Use the actual existing product job implementation, pinned in the selected snapshot.
    launcher = "data-pipeline/pipeline/lesson_process.py"
    resources = "data-pipeline/pipeline/coupled_resources.py"
    job_type = source_code(args.source / launcher, manifest["source"][launcher][1])["WindowsJob"]
    sample = source_code(args.source / resources, manifest["source"][resources][1])["process_memory"]
    for path, digest in ((args.python, stamp["python_sha256"]), (args.base_python, stamp["base_python_sha256"]),
                         (args.base_python.with_name("python312.dll"), stamp["python_dll_sha256"])):
        load(path, digest)
    job = job_type()
    custody = source_code(args.profile / "custody.py", stamp["custody_module_sha256"])
    bootstrap = custody["HeldInventory"]()
    process = None
    result = {"format": "softqp.product-runtime-observation/v1", "i1_issued": False,
              "profile_sha256": args.expected_profile_sha256, "source_head": stamp["source_head"],
              "source_manifest_sha256": stamp["source_manifest_sha256"], "stages": {}, "owned_pids": []}
    start = time.monotonic()
    watchdog = None
    recovery_deadline = None
    try:
        if bake is not None and not recovery:
            component, _, descriptor = bake
            first, finish, schedule = component["watchdog_inputs"](descriptor, fixture=args.heldout_fixture)
            watchdog = component["TrialWatchdog"](
                args.run, first=first, finish=finish, schedule=schedule,
                deadline_ns=component["timer_scope"](descriptor),
            )
        bootstrap.check(args.base_python.parent, "base", manifest["base"])
        host_root, host_manifest = host_scope(args, stamp)
        bootstrap.check(host_root, "host-native", host_manifest, selected=True)
        from shutil import which
        windows = Path(os.environ["SystemRoot"]).resolve(strict=True)
        git = Path(which("git") or "").resolve(strict=True).parent
        env = dict(SystemRoot=str(windows), WINDIR=str(windows), TEMP=str(args.run), TMP=str(args.run),
                   PATH=os.pathsep.join(map(str, (windows/"System32", windows, git))), CUDA_VISIBLE_DEVICES="",
                   SOFTQP_SCIENTIFIC_JOB=job.name)
        env.update({key: "1" for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                                         "NUMEXPR_NUM_THREADS", "RAYON_NUM_THREADS")})
        if watchdog is not None:
            env["SOFTQP_CANDIDATE_DEADLINE_NS"] = str(watchdog.deadline)
        command = [str(args.python), "-I", "-S", "-B", "-u", "-X",
                   "pycache_prefix=" + str(args.run / "empty-bytecode-prefix"), str(Path(__file__).resolve()),
                   "--worker", *sys.argv[1:]]
        result["command"] = command
        with (args.run / "stdout.log").open("xb") as stdout, (args.run / "stderr.log").open("xb") as stderr:
            process = subprocess.Popen(command, cwd=args.run, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE if generation_policy else stdout,
                                       stderr=subprocess.PIPE if generation_policy else stderr, creationflags=4)
            generation_logs = bounded_generation_logs(process, stdout, stderr) if generation_policy else None
            job.attach_and_resume(process)
            phases = ("scan", "imports", "reference", "cold", "gradient", "reader", "final") if launch is None else (
                "scan", "imports", "candidate-recovery" if recovery else "heldout-inputs" if heldout_limit else "native" if native_limit is not None
                else "learn" if args.learning else "generate", "final")
            supervisor_audit = GenerationSupervisorAudit(args.run, generation_policy, stamp)
            for stage in phases:
                limit = (recovery["max_wall_seconds"] + 10 if stage == "candidate-recovery"
                         else heldout_limit if stage == "heldout-inputs" else native_limit if stage == "native"
                         else LEARNING_LIMIT if stage == "learn"
                         else export_scope[0] if stage == "generate" and export_scope
                         else campaign[2] if stage == "generate" and campaign else LIMITS[stage])
                slot, finish, _, entries = campaign if stage == "generate" and campaign else (0, 0, 0, ())
                slot_started = None
                phase_start = time.monotonic()
                peak = 0
                path = args.run / (stage + ".json")

                def sample_stage():
                    nonlocal peak
                    members = owned_job_pids(job)
                    result["owned_pids"] = sorted(set(result["owned_pids"]) | set(members))
                    total = sample(os.getpid())[1] if watchdog is not None or recovery else 0
                    for pid in members:
                        total += sample_owned_peak(sample, pid, lambda: owned_job_pids(job))
                    peak = max(peak, total)
                    require(time.monotonic() - phase_start < limit, f"{stage} deadline exceeded")
                    require_sampled_memory(peak, recovery)
                    if watchdog is not None:
                        watchdog.step(owned_pids=members, combined_peak_rss=peak)
                    return members

                while True:
                    require(generation_logs is None or not generation_logs[0].is_set(),
                            "generation diagnostic byte limit exceeded")
                    # A full directory scan must not prevent observation of an active
                    # slot terminal. The boundary audits below remain mandatory.
                    if slot_started is None:
                        supervisor_audit.check(imports_verified="imports" in result["stages"])
                    members = sample_stage()
                    elapsed = time.monotonic() - phase_start
                    if recovery:
                        marker = args.run / "recovery-start.json"
                        if stage == "candidate-recovery" and marker.is_file() and recovery_deadline is None:
                            ready = read_marker(marker)
                            require(ready["pid"] in members, "recovery owner is outside Job")
                            recovery_deadline = time.perf_counter_ns() + recovery["max_wall_seconds"] * 10**9
                            write_marker(args.run, "recovery-clock.json",
                                         {"pid": ready["pid"], "deadline_ns": recovery_deadline})
                        require(recovery_deadline is None or time.perf_counter_ns() < recovery_deadline,
                                "candidate recovery administrative lease expired")
                    require((args.run / "stderr.log").stat().st_size < 2**22, "diagnostic limit exceeded")
                    if slot < finish:
                        name = f"slot-{slot:05d}"
                        ready, done = (args.run / (name + suffix) for suffix in ("-start.json", "-done.json"))
                        expected_request = entries[slot]["request_sha256"]
                        if slot_started is None and ready.is_file():
                            marker = read_marker(ready, tick=sample_stage)
                            require(marker["ordinal"] == slot and marker["pid"] in members and
                                    marker["request_sha256"] == expected_request, "unexpected active slot marker")
                            supervisor_audit.check(imports_verified=True, force=True)
                            sample_stage()
                            slot_started = time.monotonic_ns()
                            slot_deadline_ns = slot_started + LIMITS["generate"] * 10**9
                            write_marker(args.run, name + "-ack.json",
                                         {"ordinal": slot, "request_sha256": expected_request,
                                          "deadline_monotonic_ns": slot_deadline_ns})
                        if slot_started is not None:
                            if done.is_file():
                                ended, observed_ns = audit_slot_terminal(
                                    done, ordinal=slot, request=expected_request,
                                    owned_pids=members, deadline_ns=slot_deadline_ns, tick=sample_stage,
                                    audit=supervisor_audit)
                                from hashlib import sha256
                                terminal_raw = json.dumps(ended, allow_nan=False, sort_keys=True).encode()
                                terminal_sha = sha256(terminal_raw).hexdigest()
                                campaign_terminals.append(terminal_sha)
                                campaign_observations.append([slot_started, observed_ns, terminal_sha])
                                slot += 1
                                slot_started = None
                            else:
                                require(time.monotonic_ns() < slot_deadline_ns, "source slot deadline exceeded")
                    if path.is_file() and slot == finish:
                        supervisor_audit.check(imports_verified="imports" in result["stages"], force=True)
                        if watchdog is not None and stage == "heldout-inputs":
                            watchdog.require_complete()
                        entry = json.loads(read_published_phase(path, phase_start + limit, tick=sample_stage))
                        elapsed = time.monotonic() - phase_start
                        require(elapsed < limit, f"{stage} deadline exceeded reading result")
                        require(entry["stage"] == stage and entry["pid"] in result["owned_pids"],
                                "worker observation path does not bind the owned phase")
                        if watchdog is not None and stage == "scan":
                            require(entry["pid"] in members,
                                    "candidate getter owner is outside the current Job")
                            watchdog.getter_pid = entry["pid"]
                        result["stages"][stage] = dict(seconds=elapsed, peak_tree_working_set_bytes=peak,
                            deadline_seconds=limit, **entry)
                        break
                    require(process.poll() is None, f"owned process exited before {stage}")
                    time.sleep(.01 if watchdog is not None else .05)
            shutdown_deadline = time.monotonic() + 3
            while process.poll() is None:
                require(time.monotonic() < shutdown_deadline, "worker shutdown deadline exceeded")
                sample_stage()
                time.sleep(.01)
            require(process.wait(timeout=0) == 0, "worker shutdown failed")
            require_watchdog_deadline(watchdog)
            if generation_logs is not None:
                for thread in generation_logs[1]:
                    thread.join(timeout=2)
                require(not any(thread.is_alive() for thread in generation_logs[1])
                        and not generation_logs[0].is_set(), "generation diagnostic drain failed")
                generation_supervisor_bytes(args.run, generation_policy, stamp,
                                            imports_verified="imports" in result["stages"])
        if recovery:
            require(recovery_deadline is not None and time.perf_counter_ns() < recovery_deadline,
                    "candidate recovery expired before publication")
            export = result["stages"]["candidate-recovery"]["observed"]
            require(re.fullmatch(r"\.recovery-stage-[a-f0-9]{24}", export["stage"]), "invalid recovery staging path")
            output = Path(recovery["output_root"])
            stage = output / export["stage"]
            load(stage / "recovery.json", export["sha256"])
            require(sum(file.stat().st_size for file in output.rglob("*") if file.is_file()) <= 2**30,
                    "candidate recovery staged and final quota exceeded")
            require(time.perf_counter_ns() < recovery_deadline, "candidate recovery expired before publication")
            owned = stage.stat()
            final = output / "recovery"
            stage.rename(final)
            if time.perf_counter_ns() >= recovery_deadline:
                observed = final.stat()
                if (observed.st_dev, observed.st_ino) == (owned.st_dev, owned.st_ino) and not stage.exists():
                    final.rename(stage)
                raise TimeoutError("candidate recovery expired during publication")
        require_watchdog_deadline(watchdog)
        if args.heldout_fixture:
            result["status"] = "heldout-fixture-observed"
            result["fixture_only"] = True
        elif args.native_fixture:
            result["status"] = "native-fixture-observed"
            result["fixture_only"] = True
        else:
            result["status"] = "software-qualification-pass" if launch is None else "registered-dispatch-observed"
        if campaign:
            from hashlib import sha256
            policy = json.loads(launch[1])
            frontier_path = Path(policy["approval"]["root"]) / policy["frontier"]["path"]
            frontier_raw = frontier_path.read_bytes()
            frontier = json.loads(frontier_raw)
            require(len(campaign_terminals) == campaign[1] - campaign[0]
                    and frontier["next"] == campaign[1] and frontier["attempt"] is None
                    and frontier["plan_sha256"] == policy["plan"]["sha256"],
                    "completed campaign frontier or timed terminals differ")
            result["campaign"] = {
                "request_sha256": sha256(launch[0]).hexdigest(),
                "policy_sha256": sha256(launch[1]).hexdigest(),
                "plan_sha256": policy["plan"]["sha256"], "output_root": policy["output_root"],
                "supervisor_root": str(args.run), "first": campaign[0], "end": campaign[1],
                "frontier_sha256": sha256(frontier_raw).hexdigest(),
                "slot_observations": campaign_observations,
                "terminal_inventory_sha256": sha256(json.dumps(
                    campaign_terminals, separators=(",", ":")).encode()).hexdigest(),
            }
        if export_scope:
            from hashlib import sha256
            policy = export_scope[1]
            result["pack_export"] = {
                "policy_sha256": sha256(launch[1]).hexdigest(),
                "frontier_sha256": args.expected_export_frontier_sha256,
                "supervisor_sha256": args.expected_export_supervisor_sha256,
                "source_root": policy["output_root"],
                "inventory_sha256": result["stages"]["generate"]["observed"]["inventory_sha256"],
            }
    except BaseException as error:
        result.update(status="refused", error=f"{type(error).__name__}: {error}")
        if args.candidate and watchdog is not None:
            observed_ns = time.perf_counter_ns()
            timer = component["timer_receipt"](descriptor)
            message = str(error)
            reason = ("bake-deadline" if observed_ns >= timer["deadline_ns"] else
                      "evaluation-rss-cap" if "working-set exceeded 4 GiB" in message else
                      "trial-deadline" if "whole-trial deadline" in message else "candidate-failed")
            result["candidate_terminal"] = {
                "timer_sha256": descriptor["timer_sha256"], "boot_id": timer["boot_id"],
                "reason": reason, "observed_ns": observed_ns,
            }
        raise
    finally:
        try:
            job.close()
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)
            result["cleanup"] = "owned-process-tree-closed"
        finally:
            try:
                for binding in reversed(_GENERATION_NATIVE_BINDINGS):
                    binding.close()
            finally:
                _GENERATION_NATIVE_BINDINGS.clear()
            bootstrap.stack.close()
            result["total_seconds"] = time.monotonic() - start
            raw_receipt = json.dumps(result, sort_keys=True, indent=2).encode("utf-8")
            require(generation_policy is None or len(raw_receipt) <= 4 * 2**20,
                    "generation final receipt exceeds reserved bound")
            (args.run / "receipt.json").write_bytes(raw_receipt)
    if export_scope:
        from hashlib import sha256
        require(result["status"] == "registered-dispatch-observed"
                and result.get("cleanup") == "owned-process-tree-closed"
                and result["total_seconds"] < export_scope[0], "export did not finish within its budget")
        terminal = {
            "schema": "softqp.r4.pack-export-terminal/1", **result["pack_export"],
            "campaign_seconds": export_scope[1]["max_wall_seconds"] - export_scope[0],
            "export_seconds": result["total_seconds"], "cleanup": result["cleanup"],
            "profile_sha256": result["profile_sha256"], "source_head": result["source_head"],
            "export_supervisor_root": str(args.run), "export_supervisor_sha256": sha256(raw_receipt).hexdigest(),
        }
        terminal_raw = (json.dumps(terminal, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
        seal_export_terminal(Path(terminal["source_root"]) / "pack-export-terminal.json",
                             terminal_raw, start + export_scope[0])
        result["terminal_sha256"] = sha256(terminal_raw).hexdigest()
    print(json.dumps({key: result[key] for key in ("status", "total_seconds", "profile_sha256", "terminal_sha256")
                      if key in result}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--campaign", action="store_true")
    parser.add_argument("--pack-export", action="store_true")
    parser.add_argument("--expected-export-frontier-sha256")
    parser.add_argument("--expected-export-supervisor-sha256")
    parser.add_argument("--learning", action="store_true")
    parser.add_argument("--learning-child", action="store_true")
    parser.add_argument("--heldout", action="store_true")
    parser.add_argument("--heldout-fixture", action="store_true")
    parser.add_argument("--heldout-child", action="store_true")
    parser.add_argument("--candidate", action="store_true")
    parser.add_argument("--candidate-recover", action="store_true")
    parser.add_argument("--recovery", type=lambda value: Path(value).resolve())
    parser.add_argument("--expected-recovery-sha256")
    parser.add_argument("--candidate-child", action="store_true")
    parser.add_argument("--expected-candidate-launch-sha256")
    parser.add_argument("--bake", type=lambda value: Path(value).resolve())
    parser.add_argument("--expected-bake-sha256")
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--native-fixture", action="store_true")
    parser.add_argument("--native-child", action="store_true")
    parser.add_argument("--expected-native-launch-sha256")
    parser.add_argument("--owning-job")
    parser.add_argument("--expected-learning-launch-sha256")
    parser.add_argument("--tools", type=lambda value: Path(value).resolve())
    for name in ("python", "base-python", "profile", "source", "run"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--expected-profile-sha256", required=True)
    for name in ("request", "policy"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve())
        parser.add_argument("--expected-" + name + "-sha256")
    arguments = parser.parse_args()
    (worker if arguments.worker else supervise)(arguments)
