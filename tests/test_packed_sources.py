import json

import pytest

from pipeline.learned_comparison import contracts as c, packed_sources as p


def test_pack_is_canonical_and_rejects_aliases_and_modified_bytes():
    records = {"N01-r0-train-u00/source.json": b'{"a":1}\n',
               "N01-r0-train-u00/frame.json": b'{"b":2}\n'}
    raw = p.encode("N01-r0-train-u00", records)
    assert p.decode(raw, "N01-r0-train-u00") == records
    for mutate in ("path", "duplicate", "digest", "encoding", "owner"):
        doc = json.loads(raw)
        if mutate == "path":
            doc["records"][0]["path"] = "../source.json"
        elif mutate == "duplicate":
            doc["records"][1] = doc["records"][0]
        elif mutate == "digest":
            doc["records"][0]["sha256"] = "0" * 64
        elif mutate == "encoding":
            doc["records"][0]["data"] = "!"
        else:
            doc["source_id"] = "other"
        with pytest.raises(c.ContractError):
            p.decode(c.canonical_bytes(doc), "N01-r0-train-u00")
    with pytest.raises(c.ContractError):
        p.decode(raw.rstrip(), "N01-r0-train-u00")


def test_pack_scope_is_root_bound_and_cleared(tmp_path):
    root = tmp_path / "root"
    other = tmp_path / "other"
    records = {"source/frame.json": b"exact"}
    with p.active(root, records):
        assert p.lookup(root, "source/frame.json") == b"exact"
        assert p.lookup(other, "source/frame.json") is None
    assert p.lookup(root, "source/frame.json") is None


def test_all_registered_source_slots_have_distinct_bounded_pack_paths():
    from pathlib import Path
    from collections import Counter
    from pipeline.learned_comparison import generator as g
    authority = c.Authority.load(Path(__file__).parent / "fixtures/learned-contracts/accepted-design")
    paths = [p.relative(slot.source_id) for slot in g.source_slots(authority)]
    assert len(paths) == len(set(paths)) == 5040
    assert max(Counter(Path(path).parent for path in paths).values()) <= 32


def test_export_gate_requires_pinned_terminal_and_exact_population(tmp_path):
    from types import SimpleNamespace
    from pipeline.learned_comparison.pack_export import verify_export

    refs = [{"path": "a/source.json", "sha256": "a" * 64},
            {"path": "a/frame.json", "sha256": "b" * 64}]
    inventory = {"schema": "softqp.r4.pack-export/1", "source_root": str(tmp_path),
                 "policy_sha256": "1" * 64, "frontier_sha256": "2" * 64,
                 "supervisor_sha256": "3" * 64, "source_count": 1, "artifact_count": 2,
                 "inventory": refs, "inventory_sha256": c.digest(c.canonical_bytes(refs))}
    raw = c.canonical_bytes(inventory)
    (tmp_path / "pack-export-inventory.json").write_bytes(raw)
    binding = {key: inventory[key] for key in
               ("source_root", "policy_sha256", "frontier_sha256", "supervisor_sha256")}
    binding["inventory_sha256"] = c.digest(raw)
    observed = json.dumps({"status": "registered-dispatch-observed", "cleanup": "owned-process-tree-closed",
                           "total_seconds": 20, "profile_sha256": "p", "source_head": "head",
                           "pack_export": binding}).encode()
    (tmp_path / "receipt.json").write_bytes(observed)
    terminal = {"schema": "softqp.r4.pack-export-terminal/1", "source_root": str(tmp_path),
                **{key: inventory[key] for key in ("policy_sha256", "frontier_sha256", "supervisor_sha256")},
                "inventory_sha256": c.digest(raw), "campaign_seconds": 10, "export_seconds": 20,
                "profile_sha256": "p", "source_head": "head", "export_supervisor_root": str(tmp_path),
                "export_supervisor_sha256": c.digest(observed),
                "cleanup": "owned-process-tree-closed"}
    sealed = c.canonical_bytes(terminal)
    (tmp_path / "pack-export-terminal.json").write_bytes(sealed)
    context = SimpleNamespace(root=tmp_path, source_lock_bytes=c.canonical_bytes({"product_commit": "head"}))
    payload = {"sources": refs[:1], "frames": refs[1:]}
    verify_export(context, payload, c.digest(sealed))
    with pytest.raises(c.ContractError):
        verify_export(context, payload, "0" * 64)
    with pytest.raises(c.ContractError):
        verify_export(context, {"sources": refs[:1], "frames": []}, c.digest(sealed))
    with pytest.raises(c.ContractError):
        verify_export(context, payload, None)
