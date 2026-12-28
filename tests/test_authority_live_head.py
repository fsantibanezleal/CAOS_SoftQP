"""Live ordinary-ref verification must never reuse a stale Git HEAD."""
from types import SimpleNamespace
import os
from pathlib import Path
import runpy

import pytest

from pipeline.learned_comparison import authority as a


class Worker:
    def hold_git_paths(self, root, paths):
        pass  # File custody is exercised separately by the Windows runtime tests.


def _objects(git):
    (git / "config").write_text("[core]\n bare = false\n", encoding="ascii")
    for char in ("a", "b"):
        obj = git / "objects" / (char * 2) / (char * 38)
        obj.parent.mkdir(parents=True, exist_ok=True)
        obj.write_bytes(b"test object")


def test_live_head_rechecks_ref_and_authenticates_each_observed_identity(tmp_path, monkeypatch):
    git = tmp_path / ".git"
    ref = git / "refs" / "heads" / "task" / "work"
    ref.parent.mkdir(parents=True)
    _objects(git)
    (git / "HEAD").write_text("ref: refs/heads/task/work\n", encoding="ascii")
    ref.write_text("a" * 40 + "\n", encoding="ascii")
    calls = []
    def git_head(root):
        calls.append(root)
        return ref.read_text(encoding="ascii").strip()
    monkeypatch.setattr(a, "_head", git_head)
    monkeypatch.setattr(a, "sys", SimpleNamespace(flags=SimpleNamespace(
        isolated=1, no_site=1, dont_write_bytecode=1)))
    worker = Worker()
    a._head_admitted.cache_clear()
    try:
        assert a._current_head(tmp_path, worker) == "a" * 40
        assert a._current_head(tmp_path, worker) == "a" * 40
        assert len(calls) == 1
        ref.write_text("b" * 40 + "\n", encoding="ascii")
        assert a._current_head(tmp_path, worker) == "b" * 40
        assert len(calls) == 2
        ref.write_text("ref: refs/heads/other\n", encoding="ascii")
        assert a._loose_head(tmp_path) is None
    finally:
        a._head_admitted.cache_clear()


def test_live_head_refuses_disagreement_and_falls_back_for_packed_refs(tmp_path, monkeypatch):
    git = tmp_path / ".git"
    ref = git / "refs" / "heads" / "main"
    ref.parent.mkdir(parents=True)
    _objects(git)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
    ref.write_text("a" * 40, encoding="ascii")
    monkeypatch.setattr(a, "_head", lambda root: "b" * 40)
    monkeypatch.setattr(a, "sys", SimpleNamespace(flags=SimpleNamespace(
        isolated=1, no_site=1, dont_write_bytecode=1)))
    a._head_admitted.cache_clear()
    try:
        with pytest.raises(a.c.ContractError, match="commit differs"):
            a._current_head(tmp_path, Worker())
        ref.unlink()
        assert a._current_head(tmp_path, Worker()) == "b" * 40
    finally:
        a._head_admitted.cache_clear()


def test_live_head_refuses_malformed_refs_and_changed_git_storage(tmp_path, monkeypatch):
    git = tmp_path / ".git"
    ref = git / "refs" / "heads" / "main"
    ref.parent.mkdir(parents=True)
    _objects(git)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
    ref.write_text("a" * 40, encoding="ascii")
    calls = []
    monkeypatch.setattr(a, "_head", lambda root: calls.append(root) or "a" * 40)
    monkeypatch.setattr(a, "sys", SimpleNamespace(flags=SimpleNamespace(
        isolated=1, no_site=1, dont_write_bytecode=1)))
    worker = Worker()
    a._head_admitted.cache_clear()
    try:
        assert a._current_head(tmp_path, worker) == "a" * 40
        ref.write_text(" " + "a" * 40, encoding="ascii")
        assert a._loose_head(tmp_path) is None
        a._current_head(tmp_path, worker)
        ref.write_text("a" * 40, encoding="ascii")
        (git / "config").write_text("[extensions]\n refStorage = reftable\n", encoding="ascii")
        assert a._git_snapshot(tmp_path, "a" * 40) is None
        a._current_head(tmp_path, worker)
        assert len(calls) == 3
        (git / "config").write_text("[core]\n bare = false\n", encoding="ascii")
        (git / "objects" / "aa" / ("a" * 38)).unlink()
        assert a._git_snapshot(tmp_path, "a" * 40) is None
    finally:
        a._head_admitted.cache_clear()


@pytest.mark.skipif(os.name != "nt", reason="Windows deny-write custody")
def test_git_object_and_config_are_held_against_in_place_mutation(tmp_path):
    script = Path(__file__).resolve().parents[1] / "environments/method-extension-scientific/custody.py"
    custody = runpy.run_path(str(script))
    git = tmp_path / ".git"
    git.mkdir()
    _objects(git)
    obj = git / "objects/aa" / ("a" * 38)
    with custody["HeldInventory"]() as held:
        held.hold_git_paths(tmp_path, [git / "config", obj])
        with pytest.raises(OSError):
            obj.write_bytes(b"evil object")
        with pytest.raises(OSError):
            (git / "config").write_bytes(b"evil config")
    obj.write_bytes(b"released")
