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
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEAF = ROOT / "environments/method-extension-scientific/native_metadata"
sys.path.insert(0, str(ROOT / "data-pipeline"))


def module():
    spec = importlib.util.spec_from_file_location("native_leaf_test_loader", LEAF / "loader.py")
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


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
