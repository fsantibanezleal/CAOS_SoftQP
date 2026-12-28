"""Quota refusal tests use excluded byte fixtures, never scientific generation."""

import os
from pathlib import Path

import pytest

from pipeline.learned_comparison import contracts as c
from pipeline.learned_comparison.generation_budget import GenerationBudget, active


def budget(tmp_path, *, limit=100):
    output = tmp_path / "artifacts"
    output.mkdir()
    protected = tmp_path / "authority"
    protected.mkdir()
    return output, GenerationBudget([output], output=output, protected=[protected], limit=limit)


def test_adversarial_pending_overwrite_and_duplicate_publication_count_simultaneous_bytes(tmp_path):
    output, b = budget(tmp_path)
    target = output / "source.json"
    with b.write(target, 60):
        target.write_bytes(b"a" * 60)
    with pytest.raises(c.ContractError, match="disk budget exceeded"):
        with b.write(target, 41):
            pytest.fail("quota must refuse before overwrite")
    with pytest.raises(c.ContractError, match="disk budget exceeded"):
        with b.write(output / "copied.json", 41):
            pytest.fail("staging and final copy must both count")
    with b.write(target, 40):
        target.write_bytes(b"b" * 40)
    assert b.high_water == 101 and b.check() == 40


@pytest.mark.parametrize("mutation", ["new", "grow", "remove", "replace"])
def test_adversarial_foreign_mutation_between_census_and_reservation_refuses(tmp_path, mutation):
    output, b = budget(tmp_path)
    path = output / "owned.json"
    with b.write(path, 2):
        path.write_bytes(b"ok")
    if mutation == "new":
        (output / "foreign.log").write_bytes(b"new")
    elif mutation == "grow":
        path.write_bytes(b"grown")
    elif mutation == "remove":
        path.unlink()
    else:
        path.unlink()
        path.write_bytes(b"no")
    with pytest.raises(c.ContractError, match="outside an owned write"):
        with b.write(output / "next.json", 1):
            pytest.fail("unexplained mutation reached a write")


def test_adversarial_foreign_growth_during_publication_is_not_accepted(tmp_path):
    output, b = budget(tmp_path)
    target = output / "source.json"
    with pytest.raises(c.ContractError, match="during an owned write"):
        with b.write(target, 2):
            target.write_bytes(b"ok")
            (output / "foreign.log").write_bytes(b"unowned")
    assert target.read_bytes() == b"ok"  # Preserve failed evidence; do not invent a successful receipt.


@pytest.mark.parametrize("kind", ["ancestor", "descendant", "equal"])
def test_adversarial_protected_roots_refuse_before_traversal(tmp_path, monkeypatch, kind):
    protected = tmp_path / "authority"
    protected.mkdir()
    root = {"ancestor": tmp_path, "descendant": protected / "inside", "equal": protected}[kind]
    if kind == "descendant":
        root.mkdir()
    monkeypatch.setattr(os, "scandir", lambda *_: pytest.fail("protected tree traversed"))
    with pytest.raises(c.ContractError, match="protected roots"):
        GenerationBudget([root], output=root, protected=[protected])


def test_adversarial_nested_roots_refuse_and_existing_hardlinks_are_not_double_owned(tmp_path):
    output = tmp_path / "artifacts"
    output.mkdir()
    child = output / "child"
    child.mkdir()
    with pytest.raises(c.ContractError, match="roots overlap"):
        GenerationBudget([output, child], output=output, protected=[])
    source = output / "a"
    source.write_bytes(b"owned")
    os.link(source, output / "b")
    with pytest.raises(c.ContractError, match="hardlinks"):
        GenerationBudget([output], output=output, protected=[])


def test_adversarial_exact_frontier_exception_never_traverses_other_governance(tmp_path, monkeypatch):
    output, _ = budget(tmp_path)
    authority = tmp_path / "authority"
    frontier = authority / "frontier.json"
    frontier.write_bytes(b"old")
    frontier.with_name("frontier.json.lease").write_bytes(b"lease")
    (authority / "unrelated-secret").write_bytes(b"unrelated" * 1000)
    original = os.scandir

    def guarded(path):
        assert Path(path) != authority
        return original(path)

    monkeypatch.setattr(os, "scandir", guarded)
    b = GenerationBudget([output], output=output, protected=[authority], frontier=frontier, limit=100)
    assert b.check() == 8
    with b.write(frontier, 7):
        frontier.write_bytes(b"updated")
    assert b.check() == 12 and b.high_water == 15
    with pytest.raises(c.ContractError, match="outside accounted roots"):
        with b.write(authority / "not-frontier", 1):
            pytest.fail("general governance write admitted")


def test_adversarial_verified_cleanup_and_scoped_budget_survive_failure_without_resetting_inventory(tmp_path):
    output, b = budget(tmp_path)
    target = output / "stage.json"
    with pytest.raises(RuntimeError, match="excluded crash"):
        with b.scope():
            assert active(required=True) is b
            with b.write(target, 3):
                target.write_bytes(b"raw")
            raise RuntimeError("excluded crash")
    assert active() is None and target.read_bytes() == b"raw"
    b.remove([target])
    assert b.check() == 0
    with pytest.raises(c.ContractError, match="storage admission"):
        active(required=True)


def test_adversarial_partial_write_reservation_never_advances_known_inventory(tmp_path):
    output, b = budget(tmp_path)
    target = output / "failed.json"
    with pytest.raises(OSError, match="excluded crash"):
        with b.write(target, 10):
            target.write_bytes(b"partial")
            raise OSError("excluded crash")
    with pytest.raises(c.ContractError, match="outside an owned write"):
        b.check()


def test_adversarial_nested_reservations_refuse_before_second_payload_is_written(tmp_path):
    output, b = budget(tmp_path)
    with b.write(output / "first", 60):
        with pytest.raises(c.ContractError, match="overlapping generation reservation"):
            with b.write(output / "second", 60):
                pytest.fail("nested reservation reached bytes")
        (output / "first").write_bytes(b"a" * 60)
    assert b.check() == 60 and not (output / "second").exists()


def test_adversarial_orphaned_exact_governance_pending_file_is_counted_and_refused(tmp_path):
    output, _ = budget(tmp_path)
    authority = tmp_path / "authority"
    frontier = authority / "frontier.json"
    frontier.write_bytes(b"old")
    frontier.with_name("frontier.json.lease").write_bytes(b"lease")
    frontier.with_name("frontier.json.pending").write_bytes(b"x" * 200)
    with pytest.raises(c.ContractError, match="disk budget exceeded"):
        GenerationBudget([output], output=output, protected=[authority], frontier=frontier, limit=100)
    with pytest.raises(c.ContractError, match="orphaned generation frontier"):
        GenerationBudget([output], output=output, protected=[authority], frontier=frontier)


def test_adversarial_cleanup_refuses_a_foreign_replacement_after_initial_census(tmp_path, monkeypatch):
    output, b = budget(tmp_path)
    target = output / "stage.json"
    with b.write(target, 3):
        target.write_bytes(b"old")
    original = b._unlink_owned

    def replaced(path, expected):
        path.unlink()
        path.write_bytes(b"foreign")
        original(path, expected)

    monkeypatch.setattr(b, "_unlink_owned", replaced)
    with pytest.raises(c.ContractError, match="cleanup file identity changed"):
        b.remove([target])
    assert target.read_bytes() == b"foreign"
