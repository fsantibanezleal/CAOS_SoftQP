"""Actual Windows/DLL producer-consumer and custody adversaries.

Set SOFTQP_NATIVE_BUILD_RESULT to the retained producer-result JSON. Missing
compiled evidence is an error, never a passing skip or a reference fallback.
"""
import copy
import ctypes as C
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import shutil
from types import ModuleType
from types import SimpleNamespace
import tracemalloc

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="local-only: actual Win32 metadata and source-bound MSVC artifact")

ROOT = Path(__file__).resolve().parents[1]
LEAF = ROOT / "environments/method-extension-scientific/native_metadata"
sys.path.insert(0, str(ROOT / "data-pipeline"))


def module():
    spec = importlib.util.spec_from_file_location("native_leaf_test_loader", LEAF / "loader.py")
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_native_expected_entry_cache_preserves_exact_wire_bytes(loader):
    loader._expected_entry.cache_clear()
    for parent, name, file_id, eof, attrs in (
        (0, "source.json", 17, 128, 32),
        (2, "é-測試.json", 19, 0, 16),
        (2, "é-測試.json", 20, 1, 32),
    ):
        expected = struct.pack("<Q", parent) + loader._expected_name(name, file_id, eof, attrs)
        assert loader._expected_entry(parent, name, file_id, eof, attrs) == expected
        assert loader._expected_entry(parent, name, file_id, eof, attrs) == expected
    assert loader._expected_entry.cache_info().hits == 3
    original = (0, "source.json", 17, 128, 32)
    for index, replacement in enumerate((1, "other.json", 18, 129, 16)):
        changed = list(original)
        changed[index] = replacement
        assert loader._expected_entry(*changed) != loader._expected_entry(*original)
    assert loader._expected_entry.cache_info().maxsize == 100000
    loader._expected_entry.cache_clear()


def test_held_byte_admission_rejects_mutation_and_closed_custody(loader, tmp_path, monkeypatch):
    path = tmp_path / "held.dll"
    path.write_bytes(b"admitted native bytes")
    with loader.HeldFile(path) as held:
        assert held.recheck_held() == held.recheck()
        with pytest.raises(OSError):
            path.write_bytes(b"replacement")
        with pytest.raises(OSError):
            path.rename(tmp_path / "other.dll")
        for name, value in (("_held_facts", ()), ("_identity", (-1, -1))):
            with monkeypatch.context() as patch:
                patch.setattr(held, name, lambda value=value: value)
                with pytest.raises(ValueError, match="custody or identity"):
                    held.recheck_held()
        with monkeypatch.context() as patch:
            patch.setattr(held, "held_facts", (0, b"wrong volume and id"))
            with pytest.raises(ValueError, match="path and held file identities"):
                held._check_path_handle()
    with pytest.raises(ValueError, match="custody or identity"):
        held.recheck_held()


@pytest.fixture(scope="module")
def loader():
    return module()


@pytest.fixture(scope="module")
def result():
    name = os.environ.get("SOFTQP_NATIVE_BUILD_RESULT")
    assert name, "An actual source-bound compiled native build result is required"
    value = json.loads(Path(name).read_text(encoding="utf-8"))
    assert Path(value["output"]).name == "generation-native"
    return value


def native_profile(tmp_path, result):
    profile = tmp_path / "committed-profile"
    profile.mkdir()
    shutil.copyfile(LEAF / "loader.py", profile / "loader.py")
    shutil.copytree(result["output"], profile / "generation-native")
    receipt = json.loads((Path(result["output"]) / "build-receipt.json").read_bytes())
    loader_path = "environments/method-extension-scientific/native_metadata/loader.py"
    loader_row = next(row for row in receipt["inputs"] if row["path"] == loader_path)
    committed = {loader_path: {"sha256": loader_row["sha256"]}}
    raw = (json.dumps(committed, sort_keys=True, separators=(",", ":")) + "\n").encode()
    (profile / "committed-source.json").write_bytes(raw)
    pinned = "a" * 64
    stamp = {
        "format": "softqp.product-runtime-custody/v2",
        "source_kind": "committed-product-checkout",
        "source_head": result["record"]["source_head"],
        "manifest_sha256": pinned,
        "source_manifest_sha256": pinned,
        "python_sha256": pinned,
        "base_python_sha256": pinned,
        "python_dll_sha256": pinned,
        "verifier_sha256": pinned,
        "custody_module_sha256": pinned,
        "learning_runtime_sha256": pinned,
        "native_runtime_sha256": pinned,
        "heldout_runtime_sha256": pinned,
        "evaluation_runtime_sha256": pinned,
        "controls_sha256": pinned,
        "sdk_verify_sha256": pinned,
        "engine_checker_sha256": pinned,
        "committed_git_manifest_sha256": __import__("hashlib").sha256(raw).hexdigest(),
        "committed_source_sha256": loader_row["sha256"],
        "host_native": {},
        "derived_python": {},
        "source_receipts": {},
        "generation_native": result["record"],
    }
    verify = __import__("runpy").run_path(
        str(ROOT / "environments/method-extension-scientific/verify.py")
    )
    return verify, SimpleNamespace(profile=profile), stamp


def test_adversarial_v2_profile_binds_exact_native_source_and_members(tmp_path, result):
    verify, args, stamp = native_profile(tmp_path, result)
    verify["validate_runtime_stamp"](stamp)
    loader = verify["validate_generation_native_profile"](args, stamp)
    assert loader["validate_record"](stamp["generation_native"]) is None
    with pytest.raises(ValueError, match="unknown"):
        verify["validate_runtime_stamp"](stamp | {"unexpected-v2-member": True})
    with pytest.raises(ValueError, match="checker identity"):
        verify["validate_runtime_stamp"](stamp | {"engine_checker_sha256": "not-a-digest"})
    missing = dict(stamp)
    del missing["engine_checker_sha256"]
    with pytest.raises(ValueError, match="stamp fields differ"):
        verify["validate_runtime_stamp"](missing)
    for mutate in (
        lambda value: value.__setitem__("unknown", True),
        lambda value: value.__setitem__("source_head", "0" * 40),
    ):
        altered = dict(stamp)
        altered["generation_native"] = dict(stamp["generation_native"])
        mutate(altered["generation_native"])
        with pytest.raises((ValueError, KeyError)):
            verify["validate_generation_native_profile"](args, altered)
    with (args.profile / "generation-native" / "census.dll").open("ab") as changed:
        changed.write(b"substitution")
    with pytest.raises(ValueError, match="member bytes"):
        verify["validate_generation_native_profile"](args, stamp)


def test_adversarial_policy3_campaign_budget_uses_bound_native_census(tmp_path, result, loader):
    from pipeline.learned_comparison.generation_storage_windows import (
        GenerationBudget3,
        registered_census_scope,
    )

    root = tmp_path / "owned-generation"
    root.mkdir()
    (root / "owned.json").write_bytes(b"{}")
    expected = result["record_sha256"]
    with loader.Binding(Path(result["output"]).parent, result["record"],
                        expected_record_sha256=expected) as binding:
        census = loader.Census(binding)
        guardian = ModuleType("softqp_runtime_custody")
        for name in (
            "check_source_construction", "verify_active_worker", "read_active_campaign_policy",
            "activate_generator_slot",
        ):
            setattr(guardian, name, lambda *unused, **kwargs: None)
        assert guardian.__name__ not in sys.modules
        sys.modules[guardian.__name__] = guardian
        try:
            with registered_census_scope(
                census, binding, profile_sha256="a" * 64, guardian=guardian,
                verify_live=binding.recheck,
            ) as capability:
                budget = GenerationBudget3([root], output=root, protected=[])
                original_inspect = budget.native.inspect
                with budget.scope():
                    def forbidden_python_observation(*unused):
                        raise AssertionError("registered audit fell back to Python metadata observations")

                    budget.native.inspect = forbidden_python_observation
                    try:
                        budget.check("adversarial-bound-native-census")
                    finally:
                        budget.native.inspect = original_inspect
                    assert capability.budget is budget
                    assert budget.native_census_queries > 0
            assert capability.closed
        finally:
            sys.modules.pop(guardian.__name__)


@pytest.fixture
def census(loader, result):
    with loader.Binding(Path(result["output"]).parent, result["record"],
                        expected_record_sha256=result["record_sha256"]) as binding:
        yield loader.Census(binding)


@pytest.fixture
def actual_tree(tmp_path):
    from pipeline.learned_comparison.generation_storage_windows import Native
    native = Native()
    root = tmp_path / "actual namespace"
    root.mkdir()
    for name, raw in [("ordinary.json", b"{}"), ("caf\u00e9-\u6f22-\U0001f642.txt", b"abc")]:
        (root / name).write_bytes(raw)
    handles, rows = [], []
    try:
        for path in [root, *sorted(root.iterdir())]:
            directory = path.is_dir()
            handle = native.opened(path, directory)
            handles.append(handle)
            rows.append(native.inspect(path, handle, directory))
        namespaces = {r.path: native.namespace(r.handle) for r in rows if r.directory}
        yield native, root, rows, namespaces, handles
    finally:
        for handle in reversed(handles):
            native.close(handle)


def restore_directory_basic(native, row):
    from pipeline.learned_comparison.generation_storage_windows import Basic
    handle = native.k.CreateFileW(str(row.path), 0x100, 3, None, 3, 0x02200000, None)
    assert handle != C.c_void_p(-1).value
    try:
        value = Basic(row.basic[0], 0, row.basic[1], row.basic[2], row.basic[3])
        assert native.k.SetFileInformationByHandle(handle, 0, C.byref(value), C.sizeof(value))
    finally:
        assert native.k.CloseHandle(handle)


def test_adversarial_abi_offsets_are_exact_and_not_packed(loader):
    assert C.sizeof(loader.Object) == 80
    assert C.sizeof(loader.Request) == 96 and C.sizeof(loader.Result) == 80
    assert [getattr(loader.Object, name).offset for name, _ in loader.Object._fields_] == [
        0, 8, 16, 32, 40, 48, 56, 64, 68, 72, 76]
    assert C.sizeof(loader.Directory) == 32 and C.sizeof(loader.Name) == 40


def test_adversarial_actual_native_matches_complete_python_observations(census, actual_tree):
    native, _, rows, namespaces, _ = actual_tree
    for row in rows:
        current = native.inspect(row.path, row.handle, row.directory)
        assert (current.identity, current.size, current.basic) == (row.identity, row.size, row.basic)
    assert {r.path: native.namespace(r.handle) for r in rows if r.directory} == namespaces
    measured = census.query(rows, namespaces)
    assert measured["objects"] == 3 and measured["directories"] == 1
    assert measured["entries"] == 2 and measured["queries"] == 14
    assert measured["name_bytes"] == sum(len(n.encode("utf-16-le")) for n in next(iter(namespaces.values())))


def test_actual_native_decoder_copies_only_used_blob_once(census, actual_tree, monkeypatch):
    """Observe real C output/buffer access, not a source-text optimization check."""
    _, _, rows, namespaces, _ = actual_tree
    raw_reads, blob_reads, allocated = [], [], []
    original_string_at = C.string_at

    def tracked_buffer(size):
        array_type = C.c_char * size

        class ObservedBuffer(array_type):
            def __getattribute__(self, name):
                if name == "raw":
                    raw_reads.append(size)
                return super().__getattribute__(name)

        value = ObservedBuffer()
        allocated.append((C.addressof(value), size))
        return value

    def tracked_string_at(pointer, size=-1):
        if any(pointer == address for address, _ in allocated):
            blob_reads.append(size)
        return original_string_at(pointer, size)

    # Oversized capacity makes a whole-capacity copy observable without a
    # large namespace, filesystem population or source-generation workload.
    capacity = 4 * 2**20
    # A real same-capacity empty query includes the held-file recheck's own
    # hashing scratch. Compare against it, rather than pretending ctypes
    # allocation is the query's only legitimate peak-memory contributor.
    assert not tracemalloc.is_tracing()
    tracemalloc.start()
    try:
        census.query([], {}, name_capacity=capacity)
        _, empty_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    with monkeypatch.context() as patch:
        patch.setattr(C, "create_string_buffer", tracked_buffer)
        patch.setattr(C, "string_at", tracked_string_at)
        assert not tracemalloc.is_tracing()
        tracemalloc.start()
        try:
            measured = census.query(rows, namespaces, name_capacity=capacity)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    expected_bytes = sum(len(name.encode("utf-16-le")) for names in namespaces.values() for name in names)
    print(json.dumps({"raw_capacity_reads": raw_reads, "bounded_blob_reads": blob_reads,
                      "allocated_capacities": allocated, "traced_peak_bytes": peak,
                      "same_capacity_empty_query_peak_bytes": empty_peak,
                      "observations": measured}, sort_keys=True))
    assert raw_reads == [], "per-entry whole-capacity materialization is forbidden"
    assert blob_reads == [expected_bytes]
    assert measured["objects"] == len(rows) and measured["entries"] == 2
    assert measured["marshalling"]["name_blob_copy_calls"] == 1
    assert measured["marshalling"]["name_blob_copied_bytes"] == expected_bytes
    assert measured["marshalling"]["entry_slice_count"] == 2
    assert measured["marshalling"]["entry_slice_copied_bytes"] == expected_bytes
    assert measured["marshalling"]["rows_tuple_bytes"] == sys.getsizeof(tuple(rows))
    assert measured["marshalling"]["index_dict_bytes"] > 0
    assert measured["marshalling"]["namespace_value_tuple_bytes"] > 0
    assert measured["marshalling"]["decoded_name_object_bytes"] > 0
    assert peak < empty_peak + 2**20, "unused name capacity must not be copied into another full buffer"


@pytest.mark.parametrize("fault", ["status", "returned-bound"])
def test_actual_native_decoder_does_not_copy_before_result_admission(loader, census, actual_tree, monkeypatch, fault):
    _, _, rows, namespaces, _ = actual_tree
    native_function = census.function
    copies = []
    original_string_at = C.string_at

    def observed_string_at(pointer, size=-1):
        copies.append(size)
        return original_string_at(pointer, size)

    def actual_then_invalid(request, result):
        status = native_function(request, result)
        assert status == 0  # Actual complete C observation occurred.
        output = C.cast(result, C.POINTER(loader.Result)).contents
        if fault == "status":
            output.status = 9
        else:
            output.name_bytes = 2**63
        return status

    monkeypatch.setattr(census, "function", actual_then_invalid)
    monkeypatch.setattr(C, "string_at", observed_string_at)
    with pytest.raises(ValueError, match="native observation refused|native partial visit or output bound"):
        census.query(rows, namespaces)
    assert copies == []


def test_adversarial_directory_eof_and_links_keep_original_reference_semantics(census, actual_tree):
    from pipeline.learned_comparison.generation_storage_windows import Standard
    native, _, rows, namespaces, _ = actual_tree
    actual = native.query(rows[0].handle, 1, Standard())
    # The reference records directory charged size as zero, rather than storing
    # Standard EOF or imposing a newly invented directory link=1 invariant.
    assert rows[0].size == 0 and actual.directory and not actual.pending
    assert 0 <= actual.eof <= 8 * 2**30
    assert census.query(rows, namespaces)["objects"] == 3


@pytest.mark.parametrize("entry_capacity,name_capacity", [(0, 4096), (20, 0)])
def test_adversarial_small_namespace_buffers_never_return_partial_success(census, actual_tree, entry_capacity, name_capacity):
    _, _, rows, namespaces, _ = actual_tree
    with pytest.raises(ValueError, match="status=9"):
        census.query(rows, namespaces, entry_capacity=entry_capacity, name_capacity=name_capacity)


def test_adversarial_namespace_addition_survives_basic_timestamp_restoration(census, actual_tree):
    native, root, rows, namespaces, _ = actual_tree
    (root / "foreign.json").write_bytes(b"x")
    restore_directory_basic(native, rows[0])
    assert native.basics(rows[0].handle) == rows[0].basic
    assert native.namespace(rows[0].handle) != namespaces[root]
    with pytest.raises(ValueError, match="complete namespace differs"):
        census.query(rows, namespaces)


def test_adversarial_directory_ads_survives_basic_timestamp_restoration(census, actual_tree):
    native, root, rows, namespaces, _ = actual_tree
    with open(str(root) + ":foreign", "wb") as output:
        output.write(b"hidden")
    try:
        restore_directory_basic(native, rows[0])
        assert native.basics(rows[0].handle) == rows[0].basic
        with pytest.raises(Exception, match="named stream"):
            native.inspect(root, rows[0].handle, True)
        with pytest.raises(ValueError, match="status=7"):
            census.query(rows, namespaces)
    finally:
        os.remove(str(root) + ":foreign")


def test_adversarial_external_hardlink_is_refused(census, actual_tree, tmp_path):
    native, _, rows, namespaces, _ = actual_tree
    target = rows[1]
    outside = tmp_path / "outside-link"
    os.link(target.path, outside)
    try:
        with pytest.raises(Exception, match="hardlinks"):
            native.inspect(target.path, target.handle, False)
        with pytest.raises(ValueError, match="status=5"):
            census.query(rows, namespaces)
    finally:
        outside.unlink()


def test_adversarial_closed_handle_does_not_create_an_observation(census, actual_tree):
    native, _, rows, namespaces, handles = actual_tree
    native.close(rows[1].handle)
    handles.remove(rows[1].handle)
    with pytest.raises(ValueError, match="status=3.*winerror=6"):
        census.query(rows, namespaces)


def test_adversarial_full_object_identity_is_not_truncated(census, actual_tree):
    _, _, rows, namespaces, _ = actual_tree
    altered = copy.copy(rows[1])
    altered.identity = (altered.identity[0], altered.identity[1] + 2**80)
    with pytest.raises(ValueError, match="status=4"):
        census.query([rows[0], altered, *rows[2:]], namespaces)
    broken = copy.deepcopy(namespaces)
    name, fields = next(iter(broken[rows[0].path].items()))
    broken[rows[0].path][name] = (fields[0] + 2**80, *fields[1:])
    with pytest.raises(ValueError, match="unsupported.*identity"):
        census.query(rows, broken)


@pytest.mark.parametrize("field,value", [("magic", 0), ("version", 1), ("header_bytes", 80),
                                          ("entry_bytes", 79), ("pointer_bits", 32), ("reserved0", 1),
                                          ("object_count", 100001), ("name_capacity", 2**64 - 1)])
def test_adversarial_native_header_and_count_checks_run_before_pointer_access(census, loader, field, value):
    request = loader.Request(loader.MAGIC, 2, 96, 80, 64, 0, 0, 0)
    setattr(request, field, value)
    answer = loader.Result()
    status = census.function(C.byref(request), C.byref(answer))
    assert status != 0 and answer.status == status
    assert answer.visited_objects == answer.visited_directories == answer.queries == 0


def test_adversarial_closed_binding_cannot_reuse_loaded_leaf(loader, result):
    binding = loader.Binding(Path(result["output"]).parent, result["record"],
                             expected_record_sha256=result["record_sha256"])
    owned = loader.Census(binding)
    binding.close()
    with pytest.raises(ValueError, match="closed or foreign"):
        owned.query([], {})
    assert binding.closed and owned.dll._handle == 0


@pytest.mark.parametrize("mutation", ["abi", "extra", "recipe", "receipt", "member"])
def test_adversarial_record_edits_never_become_an_admitted_leaf(loader, result, mutation):
    record = copy.deepcopy(result["record"])
    if mutation == "abi":
        record["abi"] = "softqp.metadata-census/1"
    elif mutation == "extra":
        record["members"]["foreign.dll"] = record["members"]["census.dll"]
    elif mutation == "recipe":
        record["recipe"]["path"] = "arbitrary.py"
    elif mutation == "receipt":
        record["receipt_sha256"] = "0" * 64
    else:
        record["members"]["census.dll"]["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        loader.Binding(Path(result["output"]).parent, record,
                       expected_record_sha256=loader.digest(loader.canonical(record)))


def test_adversarial_pe_parser_rejects_unbounded_or_non_pe_data(loader, tmp_path):
    path = tmp_path / "not-a-dll"
    for raw in [b"x", b"MZ" + b"\0" * 62, b"MZ" + b"\0" * 58 + struct.pack("<I", 2**32 - 1)]:
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            loader.pe_imports(path)


def test_adversarial_import_library_output_is_not_a_preheld_static_input(tmp_path):
    spec = importlib.util.spec_from_file_location("native_build_parser_test", LEAF / "build.py")
    producer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(producer)
    library = Path("C:/explicit-sdk/kernel32.lib")
    generated = tmp_path / "census.lib"
    text = "Searching " + str(library) + ":\nCreating library " + str(generated) + " and object census.exp\n"
    known = {str(library).casefold()}
    assert producer.used_libraries(text, import_library=generated, held_paths=known) == known
    with pytest.raises(ValueError, match="unheld static"):
        producer.used_libraries(text + "Searching C:/foreign/injected.lib:\n",
                                import_library=generated, held_paths=known)
    with pytest.raises(ValueError, match="unheld static"):
        producer.used_libraries(text + "Searching C:/foreign/kernel32.lib.surprise.lib:\n",
                                import_library=generated, held_paths=known)


@pytest.mark.parametrize("mutation", ["source", "tool", "environment", "unknown-input"])
def test_adversarial_nested_receipt_configuration_is_strict(loader, result, mutation):
    path = Path(result["output"]) / "build-receipt.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "source":
        receipt["inputs"][0]["extra"] = True
    elif mutation == "tool":
        receipt["toolchain"]["compiler"]["signature"]["status"] = "UnknownError"
    elif mutation == "environment":
        receipt["command"]["environment"]["CL"] = "/fake"
    else:
        receipt["inputs"].append({"path": "foreign", "bytes": 1, "sha256": "0" * 64})
    with pytest.raises(ValueError):
        loader.validate_receipt(receipt, result["record"])


def test_adversarial_leaf_delay_imports_are_not_silently_treated_as_system_metadata(loader, result, tmp_path):
    raw = bytearray((Path(result["output"]) / "census.dll").read_bytes())
    pe = struct.unpack_from("<I", raw, 60)[0]
    # A leaf with a nonempty delay table has no approved loading contract, even
    # though Microsoft OS modules may expose latent optional feature metadata.
    struct.pack_into("<II", raw, pe + 24 + 112 + 13 * 8, 1, 32)
    path = tmp_path / "unsupported-delayed-leaf.dll"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="delay imports"):
        loader.pe_imports(path)


def restore_file_basic(native, path, basic):
    from pipeline.learned_comparison.generation_storage_windows import Basic
    handle = native.k.CreateFileW(str(path), 0x100, 3, None, 3, 0x00200000, None)
    assert handle != C.c_void_p(-1).value
    try:
        value = Basic(basic[0], 0, basic[1], basic[2], basic[3])
        assert native.k.SetFileInformationByHandle(handle, 0, C.byref(value), C.sizeof(value))
    finally:
        assert native.k.CloseHandle(handle)


def test_adversarial_file_ads_refuses_even_with_restored_basic_and_same_identity(census, actual_tree):
    native, _, rows, namespaces, handles = actual_tree
    row = rows[1]
    native.close(row.handle)
    handles.remove(row.handle)
    with open(str(row.path) + ":foreign", "wb") as output:
        output.write(b"hidden")
    restore_file_basic(native, row.path, row.basic)
    row.handle = native.opened(row.path, False)
    handles.append(row.handle)
    assert native.ident(row.handle) == row.identity and native.basics(row.handle) == row.basic
    with pytest.raises(Exception, match="named stream"):
        native.inspect(row.path, row.handle, False)
    with pytest.raises(ValueError, match="status=7"):
        census.query(rows, namespaces)


def test_adversarial_same_bytes_new_physical_file_is_not_the_admitted_object(census, actual_tree):
    native, root, rows, namespaces, handles = actual_tree
    row = rows[1]
    raw = row.path.read_bytes()
    native.close(row.handle)
    handles.remove(row.handle)
    replacement = root / "new-physical-object"
    replacement.write_bytes(raw)
    os.replace(replacement, row.path)
    restore_file_basic(native, row.path, row.basic)
    restore_directory_basic(native, rows[0])
    row.handle = native.opened(row.path, False)
    handles.append(row.handle)
    assert row.path.read_bytes() == raw and native.ident(row.handle) != row.identity
    with pytest.raises(ValueError, match="status=4"):
        census.query(rows, namespaces)


def copied_artifact(result, tmp_path):
    root = tmp_path / "copied profile" / "generation-native"
    root.mkdir(parents=True)
    for name in ("census.dll", "build-receipt.json"):
        (root / name).write_bytes((Path(result["output"]) / name).read_bytes())
    return root


def test_adversarial_unknown_artifact_member_is_not_a_loader_exemption(loader, result, tmp_path):
    root = copied_artifact(result, tmp_path)
    (root / "foreign.bin").write_bytes(b"not admitted")
    with pytest.raises(ValueError, match="inventory differs"):
        loader.Binding(root.parent, result["record"], expected_record_sha256=result["record_sha256"])


def test_adversarial_same_bytes_artifact_replacement_is_denied_during_custody(loader, result, tmp_path):
    root = copied_artifact(result, tmp_path)
    replacement = tmp_path / "replacement.dll"
    replacement.write_bytes((root / "census.dll").read_bytes())
    with loader.Binding(root.parent, result["record"], expected_record_sha256=result["record_sha256"]) as binding:
        with pytest.raises(PermissionError):
            os.replace(replacement, root / "census.dll")
        binding.recheck()


@pytest.mark.parametrize("field", [0, 1, 2, 3])
def test_adversarial_every_basic_comparison_is_observed(census, actual_tree, field):
    _, _, rows, namespaces, _ = actual_tree
    row = copy.copy(rows[1])
    values = list(row.basic)
    values[field] ^= 1
    row.basic = tuple(values)
    with pytest.raises(ValueError, match="status=6"):
        census.query([rows[0], row, *rows[2:]], namespaces)


def test_adversarial_default_stream_eof_mismatch_is_observed(census, actual_tree):
    _, _, rows, namespaces, _ = actual_tree
    row = copy.copy(rows[1])
    row.size += 1
    with pytest.raises(ValueError, match="status=5"):
        census.query([rows[0], row, *rows[2:]], namespaces)


def producer_module():
    spec = importlib.util.spec_from_file_location("native_producer_admission_test", LEAF / "build.py")
    producer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(producer)
    return producer


def compiler_arguments():
    names = ("SOFTQP_NATIVE_COMPILER", "SOFTQP_NATIVE_SDK_ROOT", "SOFTQP_NATIVE_SDK_VERSION")
    configured = [os.environ.get(name) for name in names]
    if any(configured):
        assert all(configured), "Configure all three actual native compiler/SDK environment values"
        compiler, sdk_root, version = configured
    else:
        name = os.environ.get("SOFTQP_NATIVE_BUILD_RESULT")
        assert name, "Configure an actual native toolchain or provide its source-bound build result"
        result = json.loads(Path(name).read_text(encoding="utf-8"))
        receipt = json.loads((Path(result["output"]) / "build-receipt.json").read_text(encoding="utf-8"))
        toolchain = receipt["toolchain"]
        assert "sdk" in toolchain, "The build result must declare the actual SDK configuration"
        compiler, sdk_root, version = toolchain["compiler"]["path"], toolchain["sdk"]["root"], toolchain["sdk"]["version"]
    return {"compiler": Path(compiler), "sdk_root": Path(sdk_root), "sdk_version": version}


@pytest.mark.parametrize("which", ["output", "scratch"])
def test_adversarial_producer_dotdot_cannot_create_inside_protected_source(tmp_path, which):
    producer = producer_module()
    product = tmp_path / "product"
    product.mkdir()
    (product / "sentinel").write_bytes(b"unchanged")
    outside = tmp_path / "outside"
    outside.mkdir()
    output, scratch = tmp_path / "safe/generation-native", tmp_path / "safe-build"
    if which == "output":
        output = outside / ".." / "product" / "generation-native"
    else:
        scratch = outside / ".." / "product" / "forbidden-build-scratch"
    before = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")}
    with pytest.raises(ValueError, match="exact"):
        producer.build(product, output, scratch, **compiler_arguments())
    assert {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")} == before
    assert (product / "sentinel").read_bytes() == b"unchanged"


def test_adversarial_producer_ancestor_junction_refuses_before_any_creation(tmp_path):
    producer = producer_module()
    product, alias = tmp_path / "product", tmp_path / "ancestor-alias"
    product.mkdir()
    (product / "sentinel").write_bytes(b"unchanged")
    command = [str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"), "/d", "/c", "mklink", "/J", str(alias), str(product)]
    completed = subprocess.run(command, capture_output=True, timeout=20)
    assert completed.returncode == 0, completed.stderr
    try:
        before = sorted(p.name for p in product.iterdir())
        with pytest.raises(ValueError, match="resolution|reparse|alias"):
            producer.build(product, tmp_path / "safe/generation-native", alias / "forbidden", **compiler_arguments())
        assert sorted(p.name for p in product.iterdir()) == before
        assert not (product / "forbidden").exists()
    finally:
        os.rmdir(alias)
    assert (product / "sentinel").read_bytes() == b"unchanged"


def test_adversarial_native_api_wrapper_is_shared_without_duplicate_file_wrappers(loader, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    with loader.HeldFile(a) as first, loader.HeldFile(b) as second:
        assert first.api is second.api is loader.windows()
        assert first.handle != second.handle
        first.recheck()
        second.recheck()


@pytest.mark.parametrize("mutation", ["flag", "foreign-lib", "include", "derived-output"])
def test_adversarial_consumer_reconstructs_exact_ordered_recipe(loader, result, mutation):
    receipt = json.loads((Path(result["output"]) / "build-receipt.json").read_text(encoding="utf-8"))
    loader.validate_receipt(receipt, result["record"])
    changed = copy.deepcopy(receipt)
    argv = changed["command"]["argv"]
    if mutation == "flag":
        argv.append("/DUNREVIEWED_FLAG=1")
    elif mutation == "foreign-lib":
        argv.append("C:/foreign/unheld.lib")
    elif mutation == "include":
        slot = next(i for i, value in enumerate(argv) if value.startswith("/I") and value != "/INCREMENTAL:NO")
        argv[slot] = "/IC:/foreign/include"
    else:
        slot = next(i for i, value in enumerate(argv) if value.startswith("/IMPLIB:"))
        argv[slot] = "/IMPLIB:C:/foreign/output.lib"
    with pytest.raises(ValueError, match="ordered recipe"):
        loader.validate_receipt(changed, result["record"])

def test_parallel_exact_namespace_matches_serial_and_refuses_mutations(census, actual_tree):
    _, _, rows, namespaces, _ = actual_tree
    parallel = census.function
    try:
        census.function = census.serial
        ordinary = census.query(rows, namespaces)
    finally:
        census.function = parallel
    compact = census.query_verified(rows, namespaces)
    assert all(compact[k] == ordinary[k] for k in compact)
    for change in ("identity", "size", "attributes", "name", "missing", "alias"):
        altered = copy.deepcopy(namespaces)
        values = next(iter(altered.values()))
        name = next(iter(values))
        ident, size, attrs = values[name]
        if change == "identity":
            values[name] = (ident + 1, size, attrs)
        elif change == "size":
            values[name] = (ident, size + 1, attrs)
        elif change == "attributes":
            values[name] = (ident, size, attrs ^ 1)
        elif change == "name":
            values[name + "-different"] = values.pop(name)
        elif change == "missing":
            values.pop(name)
        else:
            values[name.upper()] = values[name]
        with pytest.raises(ValueError):
            census.query_verified(rows, altered)


def test_parallel_exact_namespace_above_worker_threshold(census, tmp_path):
    from pipeline.learned_comparison.generation_storage_windows import Native

    root = tmp_path / "parallel"
    root.mkdir()
    for i in range(1024):
        (root / f"item-{i:04d}.json").write_bytes(b"{}")
    native = Native()
    handles, rows = [], []
    try:
        for path in (root, *sorted(root.iterdir())):
            directory = path == root
            handle = native.opened(path, directory)
            handles.append(handle)
            rows.append(native.inspect(path, handle, directory))
        namespaces = {root: native.namespace(handles[0])}
        parallel = census.function
        try:
            census.function = census.serial
            ordinary = census.query(rows, namespaces)
        finally:
            census.function = parallel
        compact = census.query_verified(rows, namespaces)
        assert all(compact[k] == ordinary[k] for k in compact)
        changed = copy.deepcopy(namespaces)
        last = next(reversed(changed[root]))
        changed[root][last] = (0, 2, 0)
        with pytest.raises(ValueError, match="native observation refused"):
            census.query_verified(rows, changed)
    finally:
        for handle in reversed(handles):
            native.close(handle)
