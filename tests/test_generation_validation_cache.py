"""Pure-result reuse uses real APIs inside actual Windows generation custody."""
from contextlib import contextmanager
from contextvars import copy_context
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import ctypes
import json
import os
import threading
import time
import tracemalloc
import pytest
from pipeline.learned_comparison import contracts as c
from pipeline.learned_comparison import generation_validation_cache as cache
from pipeline.learned_comparison.generation_storage_windows import GenerationBudget3
from test_learned_contracts import PROVIDER

pytestmark = pytest.mark.skipif(os.name != "nt", reason="actual policy3 lifetime")

@contextmanager
def admitted(tmp_path):
    root = tmp_path / "owned"
    root.mkdir()
    budget = GenerationBudget3([root], output=root, protected=[])
    with budget.scope():
        current = cache.active()
        assert current is not None
        with c._admission(None, fresh=True):
            yield budget, current

@pytest.fixture(scope="module")
def protocol(tmp_path_factory):
    context, docs, _ = PROVIDER["build"](tmp_path_factory.mktemp("cache-protocol"))
    return context, docs["protocol"]

def test_real_scope_curvature_hit_and_detached_pivots(tmp_path):
    assert cache.active() is None
    with admitted(tmp_path) as (budget, current):
        first = c.exact_curvature([[2, 0], [0, 3]])
        first[1][0] = "corrupted"
        assert c.exact_curvature([[2, 0], [0, 3]]) == (2, ["2", "3"])
        assert current.stats["hit"] >= 1
        assert current.retained_bytes <= current.max_bytes
    assert current.closed and current.retained_bytes == 0 and not current.entries
    assert cache.active() is None
    assert budget.opened_count == budget.closed_count

@pytest.mark.parametrize("invalid", [[[2**54+1]], [[True]], [[-0.0]], [[float("inf")]], [[-1]], [[1, 0]], [[1, 2], [0, 1]]])
def test_warm_curvature_does_not_widen_original_admission(tmp_path, invalid):
    with admitted(tmp_path):
        assert c.exact_curvature([[2**54]]) == (1, [str(2**54)])
        with pytest.raises(c.ContractError):
            c.exact_curvature(invalid)

def test_adversarial_schema_tuple_collision_and_exotic_const_parity(tmp_path, protocol):
    _, document = protocol
    original = deepcopy(document)
    c.schema_validate(original)
    exotic = deepcopy(original)
    exotic["payload"]["methods"] = tuple(exotic["payload"]["methods"])
    c.schema_validate(exotic)  # const-only old semantics accept this tuple
    with admitted(tmp_path) as (_, current):
        c.schema_validate(original)
        c.schema_validate(original)
        assert current.stats["hit"] >= 1
        bad = deepcopy(original)
        bad["payload"]["old_exclusions"] = tuple(bad["payload"]["old_exclusions"])
        assert c.canonical_bytes(bad) == c.canonical_bytes(original)
        with pytest.raises(c.ContractError):
            c.schema_validate(bad)
        c.schema_validate(exotic)
        class List(list):
            pass
        exotic["payload"]["old_exclusions"] = List(original["payload"]["old_exclusions"])
        c.schema_validate(exotic)

def test_adversarial_same_checker_object_mutation_cannot_authorize_hit(tmp_path):
    raw = c.canonical_bytes({"type":"object", "properties":{"n":{"type":"number", "format":"lossless-float64"}}})
    previous = c._formats.checkers["lossless-float64"]
    try:
        with admitted(tmp_path) as (_, current):
            c._validator(raw).validate({"n":1})
            c._validator(raw).validate({"n":1})
            assert current.stats["hit"] >= 1
            c._formats.checkers["lossless-float64"] = (lambda value: False, ())
            from jsonschema.exceptions import ValidationError
            with pytest.raises(ValidationError):
                c._validator(raw).validate({"n":1})
    finally:
        c._formats.checkers["lossless-float64"] = previous

@pytest.mark.parametrize("extra", [{"$ref":"#/$defs/x", "$defs":{"x":{"type":"string"}}}, {"$dynamicRef":"#x"}, {"$anchor":"x"}, {"properties":{"x":{"$id":"nested"}}}])
def test_schema_resolution_forms_bypass_cache(tmp_path, extra):
    raw = c.canonical_bytes({"$schema":"https://json-schema.org/draft/2020-12/schema", **extra})
    with admitted(tmp_path) as (_, current):
        before = current.stats["insert"]
        # Classification itself must not resolve or normalize unsupported schemas.
        assert not cache.schema_eligible(c.strict_loads(raw))
        assert current.stats["insert"] == before

def test_authority_properties_are_detached_and_source_scoped(tmp_path, protocol):
    context, _ = protocol
    with admitted(tmp_path) as (_, current):
        for name in ("manifest", "matrix", "rules", "inventory", "controls"):
            original = getattr(context.authority, name)
            again = getattr(context.authority, name)
            assert original == again and original is not again
            if isinstance(original, dict):
                original["foreign"] = []
            else:
                original.append("foreign")
            assert getattr(context.authority, name) == again
        assert current.stats["hit"] >= 5
    assert cache.active() is None

def test_adversarial_heap_eviction_oversize_fraction_and_duplicate_misses(tmp_path):
    with admitted(tmp_path) as (_, current):
        current.max_bytes = 16384
        current.max_entry_bytes = 8192
        huge = Fraction(2**100000, 3)
        current.put(("huge", huge), ("value",))
        assert not current.entries
        for i in range(100):
            current.put(("small", i), ("x" * 120,))
            assert current.retained_bytes <= current.max_bytes
        assert current.stats["evict"] > 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            contexts = [copy_context() for _ in range(16)]
            list(pool.map(lambda ctx: ctx.run(current.put, ("same",), ("v",)), contexts))
        assert sum(k == ("same",) for k in current.entries) == 1
        assert current.retained_bytes <= current.max_bytes

def test_adversarial_transient_memory_and_process_commit_are_measured(tmp_path, protocol):
    class ProcessMemoryCountersEx(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ProcessMemoryCountersEx),
        ctypes.c_ulong,
    ]
    psapi.GetProcessMemoryInfo.restype = ctypes.c_int

    def process_memory():
        counters = ProcessMemoryCountersEx()
        counters.cb = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return {
            "working_set": counters.WorkingSetSize,
            "private_commit": counters.PrivateUsage,
            "peak_working_set": counters.PeakWorkingSetSize,
            "peak_pagefile": counters.PeakPagefileUsage,
        }

    with admitted(tmp_path) as (_, current):
        current.max_bytes = 1 * 2**20
        before = process_memory()
        samples = [before]
        stop = threading.Event()

        def sample_process_memory():
            while not stop.is_set():
                samples.append(process_memory())
                time.sleep(0.002)

        sampler = threading.Thread(target=sample_process_memory, daemon=True)
        tracemalloc.start()
        sampler.start()
        try:
            context, document = protocol
            c.schema_validate(document)
            c.schema_validate(document)
            context.authority.matrix
            context.authority.matrix
            c.exact_curvature([[2, 0], [0, 3]])
            c.exact_curvature([[2, 0], [0, 3]])
            c.exact_curvature([[5e-324]])
            c.exact_curvature([[5e-324]])
            current.put(("large-fraction", Fraction(2**100000, 3)), ("proof",))
            # A near-maximum entry exercises cold sizing/insertion and a hit;
            # the oversized value exercises the non-retaining bypass.
            key = ("bounded", "x" * (768 * 1024))
            current.put(key, ("proof",))
            assert current.get(key) == ("proof",)
            oversized_key = ("oversized", "y" * (1100 * 1024))
            current.put(oversized_key, ("proof",))
            assert current.get(oversized_key) is cache.MISSING
            for index in range(100):
                current.put(("evict", index), ("z" * 12 * 1024,))
            _, transient_peak = tracemalloc.get_traced_memory()
            retained = current.retained_bytes
        finally:
            stop.set()
            sampler.join(timeout=2)
            tracemalloc.stop()
        assert not sampler.is_alive()
        after = process_memory()
        samples.append(after)
        peak_working_set = max(item["working_set"] for item in samples)
        peak_private_commit = max(item["private_commit"] for item in samples)
        assert retained <= current.max_bytes
        # Bound one entry's temporary key/freeze/thaw work separately from the
        # retained cache: 4 MiB transient headroom plus the configured 1 MiB cap.
        # The Windows sampler measures actual RSS and private commit while schema,
        # Authority, exact-curvature, and cache operations run. tracemalloc is a
        # supplemental Python-allocation measurement.
        assert transient_peak < 4 * 2**20
        assert peak_private_commit - before["private_commit"] <= current.max_bytes + 4 * 2**20
        assert peak_working_set - before["working_set"] <= current.max_bytes + 4 * 2**20
        metrics = {
            "scenario": "schema-authority-curvature-cold-hit-oversize-eviction",
            "python_transient_peak_bytes": transient_peak,
            "retained_bytes": retained,
            "retained_limit_bytes": current.max_bytes,
            "sampled_peak_working_set_delta_bytes": peak_working_set - before["working_set"],
            "sampled_peak_private_commit_delta_bytes": peak_private_commit - before["private_commit"],
            "process_lifetime_peak_working_set_bytes": after["peak_working_set"],
            "process_lifetime_peak_pagefile_bytes": after["peak_pagefile"],
            "process_peak_working_set_increment_bytes": max(
                0, after["peak_working_set"] - before["peak_working_set"]
            ),
            "process_peak_pagefile_increment_bytes": max(
                0, after["peak_pagefile"] - before["peak_pagefile"]
            ),
        }
        print(json.dumps(metrics, sort_keys=True))
        assert current.stats["evict"] > 0

def test_adversarial_sticky_failure_immediately_clears_and_disables_cache(tmp_path):
    with pytest.raises(c.ContractError, match="failed"):
        with admitted(tmp_path) as (budget, current):
            c.exact_curvature([[2]])
            assert current.entries
            budget._fail(RuntimeError("deliberate lifecycle failure"))
            assert not current.entries  # failure clears synchronously, before lookup
            assert cache.active() is None
            assert not current.entries and current.retained_bytes == 0
            assert c.exact_curvature([[3]]) == (1, ["3"])


def test_new_admission_session_clears_cross_role_reuse(tmp_path):
    with admitted(tmp_path) as (_, current):
        c.exact_curvature([[2]])
        assert current.entries
        with c._admission(object(), fresh=True):
            assert not current.entries
            c.exact_curvature([[2]])
        assert not current.entries


def test_escaped_adapter_and_lazy_errors_use_original_after_scope(tmp_path):
    from jsonschema.exceptions import ValidationError
    raw = c.canonical_bytes({"type":"object", "properties":{"n":{"type":"number", "format":"lossless-float64"}}})
    with admitted(tmp_path) as (_, current):
        adapter = c._validator(raw)
        adapter.validate({"n":2**54})
        adapter.validate({"n":2**54})
        lazy = adapter.iter_errors({"n":True})
        assert current.stats["hit"] >= 1
    assert list(lazy)
    with pytest.raises(ValidationError):
        adapter.validate({"n":2**54 + 1})
    assert current.closed and not current.entries
    assert c._validator(raw) is c._validator_original(raw)


def test_adversarial_fresh_reader_raw_sha_refuses_after_warm_calls(tmp_path, protocol):
    context, document = protocol
    ref = context.catalog[document["artifact_id"]]
    path = context.root / ref["path"]
    before = path.read_bytes()
    stamp = path.stat()
    with admitted(tmp_path):
        c.read_artifact(path, context, expected_sha256=ref["sha256"])
        c.read_artifact(path, context, expected_sha256=ref["sha256"])
        changed = before.replace(b"accepted-design", b"accepted-desigX", 1)
        assert changed != before and len(changed) == len(before)
        try:
            path.write_bytes(changed)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            with pytest.raises(c.ContractError):
                c.read_artifact(path, context, expected_sha256=ref["sha256"])
        finally:
            path.write_bytes(before)


@pytest.mark.parametrize("carrier", [bytearray, type("Bytes", (bytes,), {})])
def test_authority_non_exact_bytes_preserve_original_uncached_path(tmp_path, protocol, carrier):
    from dataclasses import replace
    context, _ = protocol
    authority = replace(context.authority, _matrix=carrier(context.authority._matrix))
    expected = authority.matrix
    with admitted(tmp_path) as (_, current):
        before = dict(current.stats)
        assert authority.matrix == expected
        assert current.stats == before


def test_old_copied_context_cannot_reactivate_finished_admission(tmp_path):
    with admitted(tmp_path) as (_, current):
        with c._admission(object(), fresh=True):
            stale = copy_context()
            c.exact_curvature([[2]])
            assert current.entries
        assert not current.entries
        stale.run(c.exact_curvature, [[2]])
        assert not current.entries


def test_changed_schema_bytes_and_type_checker_contents_do_not_hit(tmp_path):
    from jsonschema.exceptions import ValidationError
    raw = c.canonical_bytes({"type":"object", "properties":{"n":{"type":"string"}}})
    with admitted(tmp_path) as (_, current):
        c._validator(raw).validate({"n":"a"})
        c._validator(raw).validate({"n":"a"})
        assert current.stats["hit"] >= 1
        changed = c.canonical_bytes({"type":"object", "properties":{"n":{"type":"integer"}}})
        with pytest.raises(ValidationError):
            c._validator(changed).validate({"n":"a"})
        previous = c.StrictValidator.VALIDATORS["type"]
        def reject(validator, types, instance, schema):
            yield ValidationError("changed checker contents")
        try:
            c.StrictValidator.VALIDATORS["type"] = reject
            # Newly constructed validators use the changed binding; existing
            # original validators retain their own original binding as before.
            newer = c.canonical_bytes({"type":"string", "title":"new"})
            with pytest.raises(ValidationError):
                c._validator(newer).validate("a")
        finally:
            c.StrictValidator.VALIDATORS["type"] = previous


def test_deep_cycle_and_oversized_eligibility_preserve_fallback(tmp_path):
    cycle = {}
    cycle["self"] = cycle
    deep = value = {}
    for _ in range(70):
        value["next"] = {}
        value = value["next"]
    with admitted(tmp_path) as (_, current):
        for value in (cycle, deep, {"large":"x" * 2**20}):
            assert not cache.native_tree(value)
            c._validator(c.canonical_bytes({"type":"object"})).validate(value)
        assert not current.entries


def test_local_ref_actual_validator_uses_original_without_cache(tmp_path):
    from jsonschema.exceptions import ValidationError
    raw = c.canonical_bytes({"type":"object", "$ref":"#/$defs/v", "$defs":{"v":{"properties":{"n":{"type":"string"}}}}})
    with admitted(tmp_path) as (_, current):
        before = dict(current.stats)
        c._validator(raw).validate({"n":"accepted"})
        c._validator(raw).validate({"n":"accepted"})
        with pytest.raises(ValidationError):
            c._validator(raw).validate({"n":5})
        assert current.stats == before


def test_no_cache_outside_real_admission_or_other_thread_context(tmp_path):
    root = tmp_path / "owned"
    root.mkdir()
    budget = GenerationBudget3([root], output=root, protected=[])
    with budget.scope():
        current = cache.active()
        c.exact_curvature([[2]])
        assert not current.entries
        with c._admission(None, fresh=True):
            c.exact_curvature([[2]])
            assert current.entries
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(cache.active).result() is None
                assert pool.submit(c.exact_curvature, [[3]]).result() == (1, ["3"])
            assert not any(k[0] == "curvature" and k[1] == ((Fraction(3),),) for k in current.entries)
    assert cache.active() is None
