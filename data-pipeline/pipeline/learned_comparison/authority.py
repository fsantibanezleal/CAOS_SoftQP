"""Independent I1 approval and current-runtime verification for R4 execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import metadata, util
from hashlib import sha1, sha256
from functools import lru_cache
from importlib.machinery import PathFinder
from pathlib import Path
import os
import platform
import re
import subprocess
import sys
from weakref import WeakKeyDictionary

from . import contracts as c


_OPERATIONS = frozenset({"generate-source", "native-label", "train-model", "calibrate-model", "evaluate-heldout"})
_EVIDENCE = frozenset({"runtime", "seed_inventory", "semantic_matrix", "compatibility", "math_gates"})
_REQUIRED_FILES = frozenset({
    "docs/design/features/method-extension/registration-amendment-904.md",
    "docs/design/features/method-extension/registration-amendment-905.md",
    "docs/design/features/method-extension/registration-amendment-906.md",
    "docs/design/features/method-extension/registration-amendment-907.md",
    "docs/design/features/method-extension/registration-amendment-908.md",
    "docs/design/features/method-extension/registration-amendment-909.md",
    "docs/design/features/method-extension/registration-amendment-910.md",
    "docs/design/features/method-extension/registration-amendment-911.md",
    "docs/design/features/method-extension/registration-amendment-912.md",
    "docs/design/features/method-extension/registration-amendment-913.md",
    "docs/design/features/method-extension/registration-amendment-914.md",
    "docs/design/features/method-extension/registration-amendment-915.md",
    "docs/design/features/method-extension/registration-amendment-916.md",
    "docs/design/features/method-extension/registration-amendment-917.md",
    "docs/design/features/method-extension/registration-amendment-918.md",
    "docs/contracts/schemas/softqp-learning-protocol.schema.json",
    "docs/contracts/schemas/softqp-learning-split.schema.json",
}) | frozenset(
    "data-pipeline/pipeline/learned_comparison/" + name
    for name in ("authority.py", "contracts.py", "generator.py", "stream_inputs.py",
                 "packed_sources.py", "pack_export.py")
)
_GENERATOR = "data-pipeline/pipeline/learned_comparison/generator.py"
_SCIENTIFIC_PACKAGES = frozenset({
    "numpy", "scipy", "softqp", "osqp", "daqp", "clarabel", "piqp", "torch", "torch-geometric", "jsonschema",
})
_PACKAGE_MODULES = {"torch-geometric": "torch_geometric"}
_ENGINE_CHECKER = "environments/method-extension-cpu/check_lock.py"
_CHECK_BOOTSTRAP = """import sys
from pathlib import Path
prefix = Path(sys.argv[1]).resolve(strict=True)
sys.prefix = sys.exec_prefix = str(prefix)
site = prefix / "Lib" / "site-packages"
if not site.is_dir():
    raise RuntimeError("Locked Windows CPU site-packages unavailable")
sys.path.append(str(site))
sys.argv = [sys.argv[2], *sys.argv[3:]]
scope = {"__name__": "__main__", "__file__": sys.argv[0]}
exec(compile(sys.stdin.buffer.read(), sys.argv[0], "exec", optimize=0), scope)
"""
_ISSUED = WeakKeyDictionary()
_MODULE_BYTES = Path(__file__).read_bytes()
_LIMIT = 16 * 2**20
_GENERATOR_FILE = Path(__file__).with_name("generator.py")
_GENERATOR_SLOT_KEYS = ("family", "regime", "split", "unit")
_GENERATOR_DRAWS = set()


@dataclass(frozen=True)
class _GeneratorWorkerScope:
    custody: object
    request_sha256: str
    policy_sha256: str
    slot: tuple


def _worker_policy(custody, request_sha256, *, profile_sha256=None):
    worker = sys.modules.get("softqp_runtime_custody")
    c.ensure(worker is not None and sys.flags.isolated and sys.flags.no_site
             and sys.flags.dont_write_bytecode, "registered generation requires the verified owned worker")
    try:
        profile = {} if profile_sha256 is None else {"profile_sha256": profile_sha256}
        raw = worker.read_active_policy(
            custody, operation="generate-source", request_sha256=request_sha256, source_file=_GENERATOR_FILE,
            **profile,
        )
    except (AttributeError, TypeError, ValueError, RuntimeError) as error:
        raise c.ContractError("verified generator worker scope is unavailable") from error
    c.ensure(type(raw) is bytes and len(raw) <= _LIMIT, "invalid owned generator launch policy")
    return raw


def generator_worker_policy(custody, raw_request):
    """Read governed configuration from the active worker, never the request."""
    c.ensure(type(raw_request) is bytes and len(raw_request) <= 4096, "invalid bounded generator request")
    request_sha256 = c.digest(raw_request)
    raw_policy = _worker_policy(custody, request_sha256)
    return _json(raw_policy), request_sha256, c.digest(raw_policy)


def _campaign_worker():
    worker = sys.modules.get("softqp_runtime_custody")
    c.ensure(worker is not None and sys.flags.isolated and sys.flags.no_site
             and sys.flags.dont_write_bytecode, "registered campaign requires the verified owned worker")
    return worker


def campaign_worker_policy(custody, raw_request, *, profile_sha256=None):
    c.ensure(type(raw_request) is bytes and len(raw_request) <= 4096, "invalid bounded campaign request")
    request_sha256 = c.digest(raw_request)
    scope = {} if profile_sha256 is None else {"profile_sha256": profile_sha256}
    try:
        raw = _campaign_worker().read_active_campaign_policy(
            custody, request_sha256=request_sha256, source_file=_GENERATOR_FILE, **scope,
        )
    except (AttributeError, TypeError, ValueError, RuntimeError) as error:
        raise c.ContractError("verified owned worker campaign scope is unavailable") from error
    c.ensure(type(raw) is bytes and len(raw) <= _LIMIT, "invalid owned campaign launch policy")
    return _json(raw), request_sha256


def activate_campaign_slot(custody, request_sha256, slot_request, slot_policy, *, ordinal):
    """Request a one-use child scope from the already verified campaign worker."""
    try:
        return _campaign_worker().activate_generator_slot(
            custody, request_sha256=request_sha256, source_file=_GENERATOR_FILE, ordinal=ordinal,
            slot_request=slot_request, slot_policy=slot_policy,
        )
    except (AttributeError, TypeError, ValueError, RuntimeError) as error:
        raise c.ContractError("verified owned worker refused the campaign child scope") from error


def _require_generator_scope(scope, slot, *, profile_sha256=None):
    c.ensure(type(scope) is _GeneratorWorkerScope and scope.slot == slot,
             "registered source slot differs from the owned worker scope")
    slot_record = dict(zip(_GENERATOR_SLOT_KEYS, slot, strict=True))
    c.ensure(_digest({"schema": "softqp.r4.generate-source-request/1", "slot": slot_record})
             == scope.request_sha256, "owned generator request digest differs from source slot")
    raw = _worker_policy(scope.custody, scope.request_sha256, profile_sha256=profile_sha256)
    c.ensure(c.digest(raw) == scope.policy_sha256, "governed generator launch policy changed")
    policy = _json(raw)
    c.ensure(policy.get("schema") == "softqp.r4.generate-source-policy/5"
             and c.canonical_bytes(policy.get("slot")) == c.canonical_bytes(slot_record),
             "owned generator launch policy grants a different slot")


@dataclass(frozen=True)
class ApprovalTrust:
    """Configured by the governed operator independently of a submitted run.

    The approved-index digest and named reviewer are trust inputs. The index,
    its directory and these expected values must come from the independent
    approval channel, never the dataset or the author submitting a run.
    """

    governance_root: Path
    index_path: str
    expected_index_sha256: str
    expected_reviewer: str
    product_root: Path
    engine_root: Path
    fixture_only: bool = False


def _shape(value, keys, message):
    c.ensure(type(value) is dict and set(value) == set(keys), message)
    return value


def _hex(value, digits=64):
    return type(value) is str and re.fullmatch("[0-9a-f]{" + str(digits) + "}", value) is not None


def _digest(value):
    return c.digest(c.canonical_bytes(value))


def _read(root, path, expected):
    c.ensure(_hex(expected), "invalid independently expected I1 file hash")
    worker = sys.modules.get("softqp_runtime_custody")
    if worker is not None and hasattr(worker, "read_held_evidence"):
        raw = worker.read_held_evidence(root, path, expected)
        if raw is not None:
            return raw
    file = c.safe_path(root, path, must_exist=True)
    c.ensure(file.is_file() and file.stat().st_size <= _LIMIT, "invalid bounded I1 evidence file")
    raw = file.read_bytes()
    c.ensure(len(raw) <= _LIMIT and c.digest(raw) == expected, "I1 evidence byte identity mismatch")
    return raw


def _json(raw):
    record = c.strict_loads(raw)
    c.ensure(type(record) is dict and c.canonical_bytes(record) == raw, "noncanonical I1 evidence")
    return record


def _reference(root, reference):
    ref = _shape(reference, {"path", "sha256"}, "invalid governed I1 reference")
    return _read(root, ref["path"], ref["sha256"])


def _head(root):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), "rev-parse", "HEAD^{commit}"],
                            capture_output=True, check=False, text=True, timeout=10)
    c.ensure(result.returncode == 0 and _hex(result.stdout.strip(), 40), "unavailable I1 source commit")
    return result.stdout.strip()


def _loose_head(root):
    """Read an ordinary loose HEAD, falling back to Git for other layouts."""
    git = root / ".git"
    try:
        c._refuse_reparse(git)
        if not git.is_dir() or (git / "commondir").exists():
            return None
        c._refuse_reparse(git / "HEAD")
        raw = (git / "HEAD").read_bytes()
        if not re.fullmatch(rb"(?:[0-9a-f]{40}|ref: refs/heads/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)\r?\n?", raw):
            return None
        head = raw.decode("ascii").rstrip("\r\n")
        if _hex(head, 40):
            return head
        match = re.fullmatch(r"ref: (refs/heads/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)", head)
        if not match:
            return None
        ref = git.joinpath(*match.group(1).split("/"))
        for part in ref.relative_to(git).parents:
            c._refuse_reparse(git / part)
        c._refuse_reparse(ref)
        if not ref.is_file():
            return None
        raw = ref.read_bytes()
        return raw[:40].decode("ascii") if re.fullmatch(rb"[0-9a-f]{40}\r?\n?", raw) else None
    except (OSError, UnicodeError, ValueError):
        return None


def _git_snapshot(root, commit):
    """Bind the ordinary repository metadata and local object storage."""
    git = root / ".git"
    try:
        c._refuse_reparse(git / "config")
        config = (git / "config").read_bytes()
        if re.search(rb"(?im)^\s*\[(?:extensions|include|includeif)(?:\s|\])|"
                     rb"^\s*worktree\s*=|^\s*bare\s*=\s*(?:true|yes|on|1)\b", config):
            return None
        paths = [root, git, git / "config", git / "objects"]
        if (git / "objects/info/alternates").exists() or (git / "commondir").exists():
            return None
        loose = git / "objects" / commit[:2] / commit[2:]
        pack = git / "objects/pack"
        if loose.is_file():
            paths.append(loose)
        elif pack.is_dir():
            paths.extend(sorted(pack.iterdir()))
            if not any(p.suffix == ".pack" for p in paths):
                return None
        else:
            return None
        result = []
        for path in paths:
            c._refuse_reparse(path)
            stat = path.stat()
            result.append((str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
        return tuple(result), sha256(config).hexdigest()
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=4)
def _head_admitted(worker, root, initial, snapshot):
    """Authenticate the worker's first observed loose ref using Git itself."""
    c.ensure(_head(root) == initial and _git_snapshot(root, initial) == snapshot, "I1 source commit differs")
    return initial


def _current_head(root, worker):
    config_keys = (value for name, value in os.environ.items() if name.startswith("GIT_CONFIG_KEY_"))
    overrides = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_CONFIG_GLOBAL",
                 "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS", "GIT_OBJECT_DIRECTORY")
    ordinary = not any(name in os.environ for name in overrides) and all(
        key.lower().startswith(("credential.", "http.")) for key in config_keys)
    if not hasattr(worker, "hold_git_paths") or not ordinary or not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        return _head(root)
    observed = _loose_head(root)
    snapshot = _git_snapshot(root, observed) if observed is not None else None
    if snapshot is None:
        return _head(root)
    worker.hold_git_paths(root, [Path(row[0]) for row in snapshot[0]])
    c.ensure(_git_snapshot(root, observed) == snapshot, "Git metadata changed during custody acquisition")
    return _head_admitted(worker, root, observed, snapshot)


def _literal_git_file(root, revision, path):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(root), "show", f"{revision}:{path}"],
                          capture_output=True, check=False, timeout=10)


def _committed_sources(root, commit, files):
    """Verify locked blobs in bounded batches without spawning Git per file."""
    c.ensure(_hex(commit, 40), "invalid I1 source commit")

    def git(*args, raw=None):
        try:
            result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                                    input=raw, capture_output=True, check=False, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise c.ContractError("I1 reviewed Git object unavailable") from error
        c.ensure(result.returncode == 0, "I1 reviewed Git object unavailable")
        return result.stdout

    wanted = {name.encode("utf-8"): name for name in files}
    rows = {}
    for item in git("ls-tree", "-rlz", "--full-tree", commit).split(b"\0"):
        if not item:
            continue
        header, name = item.split(b"\t", 1)
        if name not in wanted:
            continue
        fields = header.split()
        c.ensure(len(fields) == 4, "invalid I1 reviewed Git object")
        mode, kind, oid, size = fields
        path = wanted[name]
        c.ensure(path not in rows and mode in (b"100644", b"100755") and kind == b"blob"
                 and re.fullmatch(b"[0-9a-f]{40}", oid) and size.isdigit() and int(size) <= _LIMIT,
                 "invalid I1 reviewed Git object")
        rows[path] = (oid, int(size))
    c.ensure(rows.keys() == files.keys(), "I1 source map does not match the reviewed Git object")

    def verify(batch):
        raw = git("cat-file", "--batch", raw=b"".join(oid + b"\n" for _, oid, _ in batch))
        offset = 0
        for path, oid, size in batch:
            header = oid + b" blob " + str(size).encode("ascii") + b"\n"
            c.ensure(raw[offset:offset + len(header)] == header, "invalid I1 reviewed Git object header")
            offset += len(header)
            blob = raw[offset:offset + size]
            c.ensure(len(blob) == size and raw[offset + size:offset + size + 1] == b"\n"
                     and sha256(blob).hexdigest() == files[path]
                     and sha1(b"blob " + str(size).encode("ascii") + b"\0" + blob).hexdigest().encode() == oid,
                     "I1 source map does not match the reviewed Git object")
            offset += size + 1
        c.ensure(offset == len(raw), "unexpected I1 reviewed Git object trailer")

    batch, total = [], 0
    for path, (oid, size) in rows.items():
        if batch and (total + size > 8 * 2**20 or len(batch) >= 32):
            verify(batch)
            batch, total = [], 0
        batch.append((path, oid, size))
        total += size
    if batch:
        verify(batch)


@lru_cache(maxsize=1)
def _committed_in_worker(worker, root, commit, files):
    """Reuse a verified Git object proof only for this live worker and exact lock."""
    _committed_sources(root, commit, dict(files))


def _sources(lock, trust, *, verify_committed=False):
    worker = sys.modules.get("softqp_runtime_custody")
    head_worker = worker if not getattr(trust, "fixture_only", True) and hasattr(worker, "matched_product_sources") else None
    c.ensure(_current_head(trust.product_root, head_worker) == lock["product_commit"]
             and _current_head(trust.engine_root, head_worker) == lock["engine_commit"], "I1 source commit differs")
    files = lock["files"]
    c.ensure(type(files) is dict and _REQUIRED_FILES <= files.keys(), "incomplete I1 source map")
    # The scientific worker holds verified source files open with Windows
    # write/delete sharing denied. Reuse only exact live identities from that
    # custody scope. Every other locked file still receives a fresh byte check.
    matched = set()
    if (not trust.fixture_only and worker is not None and hasattr(worker, "matched_product_sources") and sys.flags.isolated
            and sys.flags.no_site and sys.flags.dont_write_bytecode):
        try:
            matched = worker.matched_product_sources(trust.product_root, files)
        except (AttributeError, TypeError, ValueError, RuntimeError, OSError) as error:
            raise c.ContractError("active I1 source custody differs") from error
        c.ensure(type(matched) is set and matched <= files.keys(), "invalid source custody proof")
    if verify_committed and not trust.fixture_only:
        if matched:
            _committed_in_worker(worker, trust.product_root.resolve(), lock["product_commit"], tuple(sorted(files.items())))
        else:
            _committed_sources(trust.product_root, lock["product_commit"], files)
    for path, expected in files.items():
        if path not in matched:
            _read(trust.product_root, path, expected)
    module = Path(__file__).resolve()
    path = module.relative_to(trust.product_root.resolve()).as_posix()
    c.ensure(path in files and c.digest(_MODULE_BYTES) == files[path], "loaded I1 verifier source differs")


@lru_cache(maxsize=4)
def _piqp_native_inventory(profile_root, manifest_sha256):
    manifest = c.strict_loads(_read(profile_root, "custody.json", manifest_sha256))
    c.ensure(type(manifest) is dict and type(manifest.get("runtime")) is dict
             and type(manifest.get("module_owners")) is dict, "invalid PIQP custody inventory")
    return tuple((name, tuple(row)) for name, row in manifest["runtime"].items()
                 if name.startswith("Lib/site-packages/piqp/") and name.lower().endswith(".pyd")
                 and manifest["module_owners"].get(name) == "piqp")


def _verify_piqp_native(origin, prefix, profile_root, manifest_sha256):
    prefix = prefix.resolve(strict=True)
    actual = Path(origin)
    c.ensure(actual.is_absolute() and actual.is_relative_to(prefix), "active PIQP native origin is outside runtime")
    relative = actual.relative_to(prefix).as_posix()
    inventory = dict(_piqp_native_inventory(profile_root, manifest_sha256))
    c.ensure(relative in inventory, "active PIQP native origin is not pinned")
    size, fingerprint = inventory[relative]
    native = _read(prefix, relative, fingerprint)
    c.ensure(len(native) == size, "active PIQP native size differs")


def _piqp_wrapper_spec():
    # Follow the active search path without accepting the post-import module alias.
    return PathFinder.find_spec("piqp", sys.path)


def _checker_result(raw):
    """Decode the pinned checker's one-line stdout across Windows and POSIX."""
    c.ensure(raw.count(b"\n") == 1 and raw.endswith(b"\n"), "invalid I1 checker stdout")
    if raw.endswith(b"\r\n"):
        raw = raw[:-2] + b"\n"
    return c.strict_loads(raw)


def _runtime(runtime, trust, dependency_lock_sha256, *, full=False):
    _shape(runtime, {"schema", "decision", "dependency_lock_sha256", "python_version",
                     "python_sha256", "packages", "worker_count", "profile", "profile_sha256",
                     "verifier_sha256"}, "invalid locked runtime receipt")
    c.ensure(runtime["schema"] == "softqp.r4.runtime/1" and runtime["decision"] == "accepted"
             and runtime["dependency_lock_sha256"] == dependency_lock_sha256
             and runtime["worker_count"] == 1, "runtime is not independently admitted")
    c.ensure(runtime["python_version"] == platform.python_version()
             and runtime["python_sha256"] == c.digest(Path(sys.executable).read_bytes()),
             "active Python differs from I1 runtime")
    profile_root, profile = None, None
    if not trust.fixture_only:
        c.ensure(type(runtime["profile"]) is str and bool(runtime["profile"]), "missing scientific I1 runtime profile")
        profile_file = c.safe_path(trust.governance_root, runtime["profile"] + "/provenance.json", must_exist=True)
        profile_root = profile_file.parent
        profile = c.strict_loads(_read(profile_root, "provenance.json", runtime["profile_sha256"]))
        c.ensure(profile["requirements_sha256"] == dependency_lock_sha256, "I1 runtime profile differs from dependency lock")
    required = {"numpy"} if trust.fixture_only else _SCIENTIFIC_PACKAGES
    packages = runtime["packages"]
    c.ensure(type(packages) is dict and required <= packages.keys(), "I1 runtime package coverage differs")
    for name, entry in packages.items():
        _shape(entry, {"version", "module", "sha256"}, "invalid I1 package identity")
        c.ensure(entry["module"] == _PACKAGE_MODULES.get(name, name),
                 "I1 distribution-to-module identity differs")
        # PIQP replaces its package's __spec__ with the selected native module
        # after import. Resolve the installed wrapper independently of sys.modules.
        spec = (_piqp_wrapper_spec() if name == "piqp" and not trust.fixture_only
                else util.find_spec(entry["module"]))
        c.ensure(spec is not None and spec.origin is not None and metadata.version(name) == entry["version"]
                 and c.digest(Path(spec.origin).read_bytes()) == entry["sha256"],
                 f"active I1 runtime package differs: {name}")
        if not trust.fixture_only:
            c.ensure(Path(spec.origin).resolve().is_relative_to(Path(sys.prefix).resolve()),
                     f"active I1 package is outside the locked runtime: {name}")
        if name == "piqp" and not trust.fixture_only and entry["module"] in sys.modules:
            loaded = sys.modules[entry["module"]].__spec__
            c.ensure(loaded is not None and loaded.origin is not None, "active PIQP module origin is missing")
            if Path(loaded.origin) != Path(spec.origin):
                _verify_piqp_native(loaded.origin, Path(sys.prefix), profile_root,
                                    profile["scientific_runtime"]["manifest_sha256"])
    if trust.fixture_only:
        c.ensure(all(runtime[k] is None for k in ("profile", "profile_sha256", "verifier_sha256")),
                 "fixture-only I1 runtime cannot represent a scientific profile")
        return
    locked = {re.sub(r"[-_.]+", "-", row["name"]).lower(): row["version"] for row in profile["distributions"]}
    c.ensure(required <= locked.keys() and all(locked.get(name) == entry["version"]
                                             for name, entry in packages.items()),
             "I1 runtime package entries differ from the locked profile")
    _read(profile_root, "requirements.lock", dependency_lock_sha256)
    checker = c.safe_path(trust.engine_root, _ENGINE_CHECKER, must_exist=True)
    checker_raw = _read(trust.engine_root, _ENGINE_CHECKER, runtime["verifier_sha256"])
    if full:
        frozen = _literal_git_file(trust.engine_root, "HEAD", _ENGINE_CHECKER)
        c.ensure(frozen.returncode == 0 and c.digest(frozen.stdout) == runtime["verifier_sha256"],
                 "I1 runtime verifier differs from reviewed engine Git object")
        observed = subprocess.run([
            sys.executable, "-I", "-S", "-B", "-c", _CHECK_BOOTSTRAP, sys.prefix, str(checker),
            "--check", "--full-files",
            "--profile", str(profile_root), "--expected-profile-sha256", runtime["profile_sha256"],
        ], input=checker_raw, capture_output=True, check=False, timeout=600)
        c.ensure(observed.returncode == 0, "active I1 runtime failed the full installed-file gate")
        outcome = _checker_result(observed.stdout)
        c.ensure(outcome == {
            "distributions": len(profile["distributions"]),
            "full_source_files_checked": sum(row["source_file_count"] for row in profile["distributions"]),
            "full_files": True,
            "read_only": True,
        }, "I1 verifier did not check the complete installed runtime")
    if full:
        # The generator's only numerical package is NumPy. Recheck all its
        # installed source/native file bytes before source draws or writes.
        verifier = {"__name__": "softqp_pinned_engine_check_lock", "__file__": str(checker)}
        exec(compile(checker_raw, str(checker), "exec", optimize=0), verifier)
        row = next(item for item in profile["distributions"] if item["name"].lower() == "numpy")
        prefix = Path(sys.prefix).resolve()
        plan = verifier["_source_plan"](metadata.distribution("numpy"), prefix)
        entries = [entry for entry, _ in plan]
        c.ensure(len(entries) == row["source_file_count"]
                 and sha256(verifier["encode"](entries)).hexdigest() == row["source_manifest_sha256"],
                 "I1 NumPy full source manifest differs")
        numerical_core = util.find_spec("numpy._core._multiarray_umath")
        c.ensure(numerical_core is not None and numerical_core.origin is not None,
                 "active I1 NumPy numerical core missing")
        core = Path(numerical_core.origin).resolve()
        c.ensure(core in {path for _, path in plan}, "active I1 NumPy numerical core outside source manifest")
        for (relative, recorded, size), path in plan:
            try:
                verifier["_verify_source"](path, relative, recorded, size)
            except AssertionError as error:
                raise c.ContractError("I1 active NumPy source bytes differ") from error


def _verify(trust, context, protocol_ref, generator_scope=None, *, held_recovery_profile=None):
    c.ensure(type(trust) is ApprovalTrust and type(context) is c.AdmissionContext
             and trust.fixture_only == context.allow_fixture, "I1 trust lane mismatch")
    governance = trust.governance_root.resolve(strict=True)
    submitted = context.root.resolve(strict=True)
    c.ensure(governance != submitted and not governance.is_relative_to(submitted)
             and not submitted.is_relative_to(governance), "I1 governance cannot be supplied by the run")
    index = _shape(_json(_read(governance, trust.index_path, trust.expected_index_sha256)),
                   {"schema", "lane", "reviewer", "registration", "review", "protocol_sha256",
                    "protocol_ref", "evidence"},
                   "invalid independent approved index")
    lane = "contract-fixture" if trust.fixture_only else "scientific"
    c.ensure(index["schema"] == "softqp.r4.approved-index/1" and index["lane"] == lane
             and index["reviewer"] == trust.expected_reviewer and bool(trust.expected_reviewer.strip())
             and index["protocol_sha256"] == context.protocol_sha256, "unapproved I1 index identity")
    c.ensure(index["protocol_ref"] == protocol_ref, "I1 actual protocol file differs from independent index")
    registration_raw = _reference(governance, index["registration"])
    review_raw = _reference(governance, index["review"])
    c.ensure(c.digest(registration_raw) == context.registration_sha256, "I1 registration identity differs")
    registration = _shape(_json(registration_raw), {"schema", "subject", "review_sha256"}, "invalid I1 registration")
    subject = _shape(registration["subject"], {
        "design_manifest_sha256", "protocol_core_sha256", "product_commit", "engine_commit",
        "source_lock_sha256", "dependency_lock_sha256", "generator_sha256", "operations",
        "runtime_sha256", "seed_inventory_sha256", "semantic_matrix_sha256", "compatibility_sha256",
        "math_gates_sha256",
    }, "invalid I1 registration subject")
    review = _shape(_json(review_raw), {
        "schema", "decision", "subject_sha256", "reviewer", "implementer", "signed_at",
    }, "invalid independent I1 signoff")
    try:
        signed = datetime.fromisoformat(review["signed_at"])
    except (TypeError, ValueError) as error:
        raise c.ContractError("invalid I1 signoff timestamp") from error
    c.ensure(registration["schema"] == "softqp.r4.registration/1"
             and registration["review_sha256"] == c.digest(review_raw)
             and review["schema"] == "softqp.r4.review/1" and review["decision"] == "I1-accepted"
             and review["subject_sha256"] == _digest(subject)
             and review["reviewer"] == index["reviewer"]
             and type(review["implementer"]) is str and bool(review["implementer"].strip())
             and review["implementer"].strip().casefold() != review["reviewer"].strip().casefold()
             and signed.tzinfo is not None and signed <= datetime.now(timezone.utc),
             "I1 review does not independently sign the exact subject")
    operations = subject["operations"]
    c.ensure(type(operations) is list and bool(operations) and all(type(v) is str for v in operations)
             and operations == sorted(set(operations))
             and set(operations) <= _OPERATIONS, "unrecognized I1 operation scope")
    c.ensure(subject["design_manifest_sha256"] == c.DESIGN_MANIFEST_SHA256
             and subject["source_lock_sha256"] == context.source_lock_sha256
             and subject["dependency_lock_sha256"] == context.dependency_lock_sha256
             and subject["generator_sha256"] == context.generator_sha256,
             "I1 review source/lock identity differs")
    lock = _shape(_json(context.source_lock_bytes), {"schema", "product_commit", "engine_commit", "files"},
                  "invalid governed I1 source lock")
    c.ensure(lock["schema"] == "softqp.r4.source-lock/1"
             and all(subject[k] == lock[k] and _hex(lock[k], 40) for k in ("product_commit", "engine_commit")),
             "I1 reviewed source commits differ from source lock")
    c.ensure(type(lock["files"]) is dict and lock["files"].get(_GENERATOR) == context.generator_sha256,
             "I1 generator differs from source lock")
    _sources(lock, trust, verify_committed=True)
    refs = _shape(index["evidence"], _EVIDENCE, "incomplete I1 engineering evidence")
    examined = {}
    for kind, ref in refs.items():
        raw = _reference(governance, ref)
        c.ensure(c.digest(raw) == subject[kind + "_sha256"], f"unreviewed I1 {kind} evidence")
        examined[kind] = raw
    bindings = context.authority.manifest["normative_sha256"]
    c.ensure(subject["semantic_matrix_sha256"] == bindings["semantic-matrix.json"]
             and subject["seed_inventory_sha256"] == bindings["expected-keysets/inventory.json"],
             "I1 semantic matrix or expected keyset differs")
    compatibility = _shape(_json(examined["compatibility"]), {"decision", "semantic_matrix_sha256"},
                           "invalid reviewed compatibility evidence")
    math_gates = _shape(_json(examined["math_gates"]), {"decision", "generator_sha256"},
                        "invalid reviewed mathematical evidence")
    c.ensure(compatibility == {"decision": "accepted", "semantic_matrix_sha256": subject["semantic_matrix_sha256"]}
             and math_gates == {"decision": "accepted", "generator_sha256": context.generator_sha256},
             "I1 engineering evidence lacks exact subject acceptance")
    runtime = _json(examined["runtime"])
    if generator_scope is not None:
        c.ensure(_hex(runtime.get("profile_sha256")), "I1 runtime requires an exact live worker profile")
        _require_generator_scope(generator_scope, generator_scope.slot, profile_sha256=runtime["profile_sha256"])
    if held_recovery_profile is None:
        _runtime(runtime, trust, context.dependency_lock_sha256, full=generator_scope is None)
    else:
        c.ensure(runtime.get("profile_sha256") == held_recovery_profile and runtime.get("decision") == "accepted"
                 and runtime.get("dependency_lock_sha256") == context.dependency_lock_sha256
                 and "evaluate-heldout" in operations, "historical I1 runtime or operation differs")
        _runtime(runtime, trust, context.dependency_lock_sha256, full=False)
    c.ensure(context.catalog.get(protocol_ref["artifact_id"]) == protocol_ref
             and protocol_ref["kind"] == "learning-protocol", "I1 protocol reference is not sealed")
    path = c.safe_path(context.root, protocol_ref["path"], must_exist=True)
    protocol = c.read_artifact(path, context, expected_sha256=protocol_ref["sha256"])
    payload = protocol.payload
    c.ensure(payload is not None and payload["status"] == "registered"
             and (protocol.document["purpose"] == "contract-fixture") == trust.fixture_only
             and payload["split_units"] == context.authority.matrix["split_units"]
             and payload["network_seeds"] == list(c.SEEDS)
             and payload["source_entropy_prefix"] == ([20261105, 903] if trust.fixture_only else list(c.SOURCE_ENTROPY_PREFIX))
             and _digest({k: v for k, v in payload.items() if k != "registration_sha256"})
             == subject["protocol_core_sha256"], "I1 registered protocol or registration back-reference differs")
    return frozenset(operations), lock, runtime, (index["registration"], index["review"], *refs.values())


def _verify_historical_recovery(trust, context, protocol_ref, custody, *, request_sha256):
    from softqp_heldout_runtime_custody import historical_profile

    profile = historical_profile(custody, request_sha256=request_sha256, source_file=Path(__file__).resolve())
    _verify(trust, context, protocol_ref, held_recovery_profile=profile)
    c.ensure(historical_profile(custody, request_sha256=request_sha256,
                               source_file=Path(__file__).resolve()) == profile,
             "historical recovery capability expired")


@dataclass(frozen=True)
class _IssuedApproval:
    trust: ApprovalTrust
    context: c.AdmissionContext
    protocol_ref: dict
    operations: frozenset
    lock: dict
    runtime: dict
    approved_refs: tuple
    generator_scope: _GeneratorWorkerScope | None


class I1Authority:
    """Opaque process-local authority issued only after independent verification."""

    __slots__ = ("__weakref__",)

    @property
    def registration_sha256(self):
        return _ISSUED[self].context.registration_sha256

    @property
    def source_lock_sha256(self):
        return _ISSUED[self].context.source_lock_sha256

    @property
    def design_manifest_sha256(self):
        return c.DESIGN_MANIFEST_SHA256

    @property
    def protocol_id(self):
        return _ISSUED[self].context.protocol_id

    @property
    def protocol_sha256(self):
        return _ISSUED[self].context.protocol_sha256

    @property
    def runtime_profile_sha256(self) -> str | None:
        """The independently approved profile; fixture parser records have none."""
        state = _ISSUED.get(self)
        c.ensure(state is not None, "independently authenticated I1 authority unavailable")
        return state.runtime["profile_sha256"]

    def allows(self, operation):
        state = _ISSUED.get(self)
        return (state is not None and operation in state.operations and not state.trust.fixture_only
                and (operation != "generate-source" or state.generator_scope is not None))


def load_i1_authority(*, trust, context, protocol_ref, generator_scope=None):
    """Admit actual approved bytes from a separately configured governance root."""
    if generator_scope is not None:
        c.ensure(type(generator_scope) is _GeneratorWorkerScope and not trust.fixture_only,
                 "invalid scientific generator scope")
        _require_generator_scope(generator_scope, generator_scope.slot)
    operations, lock, runtime, approved_refs = _verify(trust, context, protocol_ref, generator_scope)
    authority = I1Authority()
    _ISSUED[authority] = _IssuedApproval(
        trust, context, dict(protocol_ref), operations, lock, runtime, approved_refs, generator_scope,
    )
    return authority


def require_i1(authority, operation, *, context, protocol_ref, generator_slot=None):
    """Recheck active source and runtime before scientific work."""
    state = _ISSUED.get(authority) if type(authority) is I1Authority else None
    c.ensure(state is not None and authority.allows(operation), "independently authenticated I1 authority unavailable")
    if operation == "generate-source":
        _require_generator_scope(state.generator_scope, generator_slot, profile_sha256=state.runtime["profile_sha256"])
    approved = state.context
    c.ensure(type(context) is c.AdmissionContext and not context.allow_fixture
             and context.root.resolve() == approved.root.resolve()
             and protocol_ref == state.protocol_ref
             and all(getattr(context, name) == getattr(approved, name) for name in (
                 "registration_sha256", "source_lock_sha256", "generator_sha256", "producer_source_sha256",
                 "dependency_lock_sha256", "protocol_id", "protocol_sha256", "source_lock_bytes",
                 "dependency_lock_bytes", "generator_source_bytes", "producer_source_bytes",
             )), "I1 runtime context differs")
    _read(state.trust.governance_root, state.trust.index_path, state.trust.expected_index_sha256)
    for ref in state.approved_refs:
        _reference(state.trust.governance_root, ref)
    c.ensure(context.catalog.get(protocol_ref["artifact_id"]) == protocol_ref, "I1 protocol is no longer sealed")
    _read(context.root, protocol_ref["path"], protocol_ref["sha256"])
    _sources(state.lock, state.trust)
    _runtime(state.runtime, state.trust, approved.dependency_lock_sha256)
    if operation == "generate-source":
        _require_generator_scope(state.generator_scope, generator_slot, profile_sha256=state.runtime["profile_sha256"])


def claim_generator_draw(authority, *, context, protocol_ref, generator_slot):
    """Consume the active worker's single scientific draw after fresh admission."""
    require_i1(authority, "generate-source", context=context, protocol_ref=protocol_ref,
               generator_slot=generator_slot)
    scope = _ISSUED[authority].generator_scope
    identity = (id(scope.custody), scope.request_sha256)
    c.ensure(identity not in _GENERATOR_DRAWS, "owned generator request already consumed its scientific draw")
    _GENERATOR_DRAWS.add(identity)


class SourceInvocation:
    """Opaque issued process-local identity; construction alone grants nothing."""
    __slots__=("__weakref__",)


@dataclass(frozen=True)
class _SourceBinding:
    authority: object
    context: object
    protocol_bytes: bytes
    callback: object
    budget: object
    scope_epoch: object
    ordinal: int
    slot: tuple
    plan_sha256: str
    worker: object
    token: object
    receipt: tuple

    @property
    def protocol_ref(self):
        return c.strict_loads(self.protocol_bytes)


_SOURCE_INVOCATIONS=WeakKeyDictionary()
_SOURCE_FAILURES=WeakKeyDictionary()


def _source_arguments(binding):
    return dict(callback=binding.callback,budget=binding.budget,scope_epoch=binding.scope_epoch,
                ordinal=binding.ordinal,slot=binding.slot)


def issue_source_invocation(authority,*,context,protocol_ref,callback,budget,ordinal,slot,plan_sha256):
    worker=None
    token=None
    try:
        approval=_ISSUED.get(authority) if type(authority) is I1Authority else None
        c.ensure(approval is not None and not approval.trust.fixture_only
                 and type(approval.generator_scope) is _GeneratorWorkerScope
                 and type(ordinal) is int and 0<=ordinal<5040 and _hex(plan_sha256),
                 "real issued source authority is required for invocation")
        require_i1(authority,"generate-source",context=context,protocol_ref=protocol_ref,generator_slot=slot)
        scope=approval.generator_scope
        c.ensure(scope.slot==slot and callable(callback),"source invocation authority slot differs")
        worker=_campaign_worker()
        token=worker.bind_source_construction(scope.custody,request_sha256=scope.request_sha256,
            source_file=_GENERATOR_FILE,profile_sha256=approval.runtime["profile_sha256"],ordinal=ordinal,
            plan_sha256=plan_sha256,slot=slot,callback=callback,budget=budget,scope_epoch=budget._scope_epoch)
        receipt=worker.check_source_construction(token,phase="check",callback=callback,budget=budget,
                                                scope_epoch=budget._scope_epoch,ordinal=ordinal,slot=slot)
        c.ensure(type(receipt) is tuple and len(receipt)==10 and receipt[2:8]==(
            ordinal,slot,scope.request_sha256,scope.policy_sha256,plan_sha256,approval.runtime["profile_sha256"]),
            "actual guardian construction binding differs")
        invocation=SourceInvocation()
        _SOURCE_INVOCATIONS[invocation]=_SourceBinding(authority,context,c.canonical_bytes(protocol_ref),callback,
            budget,budget._scope_epoch,ordinal,slot,plan_sha256,worker,token,receipt)
        return invocation
    except BaseException as error:
        if worker is not None and token is not None:
            try:
                worker.check_source_construction(token,phase="fail",callback=callback,budget=budget,
                     scope_epoch=budget._scope_epoch,ordinal=ordinal,slot=slot)
            except BaseException as secondary:
                error.add_note("source issuance failure also failed: "+str(secondary))
        _fail_active_source_budget(error)
        raise


def fail_source_invocation(invocation):
    binding=_SOURCE_INVOCATIONS.get(invocation) if type(invocation) is SourceInvocation else None
    if binding is None:
        return
    _SOURCE_FAILURES[invocation]=True
    try:
        binding.worker.check_source_construction(binding.token,phase="fail",**_source_arguments(binding))
    except (ValueError,RuntimeError,AttributeError,TypeError):
        pass  # Cleanup cannot revive permission.


def check_source_invocation(invocation,*,phase="check"):
    binding=_SOURCE_INVOCATIONS.get(invocation) if type(invocation) is SourceInvocation else None
    try:
        c.ensure(binding is not None,"unissued registered source invocation")
        c.ensure(invocation not in _SOURCE_FAILURES and _campaign_worker() is binding.worker,
                 "registered source invocation failed or worker changed")
        binding.budget._healthy()
        binding.budget._require_live()
        c.ensure(binding.scope_epoch is binding.budget._scope_epoch,"registered invocation epoch changed")
        require_i1(binding.authority,"generate-source",context=binding.context,
                   protocol_ref=binding.protocol_ref,generator_slot=binding.slot)
        observed=binding.worker.check_source_construction(binding.token,phase=phase,**_source_arguments(binding))
        c.ensure(observed==binding.receipt,"live guardian construction receipt changed")
        return binding
    except BaseException as error:
        fail_source_invocation(invocation)
        _fail_active_source_budget(error)
        raise


def close_source_invocation(invocation):
    binding=_SOURCE_INVOCATIONS.pop(invocation,None)
    _SOURCE_FAILURES.pop(invocation,None)
    if binding is None:
        return
    original=sys.exception()
    try:
        binding.worker.check_source_construction(binding.token,phase="close",**_source_arguments(binding))
    except BaseException as error:
        if original is not None:
            original.add_note("source invocation close also failed: "+str(error))
        else:
            raise


def _fail_active_source_budget(error):
    from . import generation_budget as storage
    from .generation_storage_windows import GenerationBudget3
    budget=storage.active()
    if type(budget) is GenerationBudget3:
        budget._fail(error)
