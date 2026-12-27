"""Windows source custody must never admit changed or unheld source bytes."""
import hashlib
import os
from pathlib import Path
import runpy

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows share-mode custody")
Custody = runpy.run_path(str(Path(__file__).resolve().parents[1] /
    "environments/method-extension-scientific/custody.py"))["HeldInventory"]


def test_held_source_matches_only_live_exact_identity(tmp_path):
    source = tmp_path / "source.py"
    source.write_bytes(b"original")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    inventory = {"source.py": [source.stat().st_size, digest]}
    with Custody() as held:
        held.check(tmp_path, "source", inventory, selected=True)
        assert held.matched_source_files(tmp_path, {"source.py": digest, "other.py": digest}) == {"source.py"}
        with pytest.raises(ValueError, match="identity differs"):
            held.matched_source_files(tmp_path, {"source.py": "0" * 64})
        with pytest.raises(ValueError, match="invalid locked source path"):
            held.matched_source_files(tmp_path, {"../source.py": digest})
        with pytest.raises(OSError):
            source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="closed or foreign"):
        held.matched_source_files(tmp_path, {"source.py": digest})
    source.write_bytes(b"changed")

def test_acquisition_rejects_handle_for_another_file(tmp_path, monkeypatch):
    source = tmp_path / "source.py"
    other = tmp_path / "other.py"
    source.write_bytes(b"same")
    other.write_bytes(b"same")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    globals_ = Custody.check.__globals__
    original = globals_["hold_handle"]

    def substituted(path, **kwargs):
        return original(other if path == source else path, **kwargs)

    monkeypatch.setitem(globals_, "hold_handle", substituted)
    with Custody() as held:
        with pytest.raises(ValueError, match="held handle differs from hashed file"):
            held.check(tmp_path, "source", {"source.py": [4, digest]},
                       selected=True, hold_directories=False)

def test_foreign_thread_cannot_close_or_attest_custody(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    source = tmp_path / "source.py"
    source.write_bytes(b"original")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with Custody() as held:
        held.check(tmp_path, "source", {"source.py": [8, digest]}, selected=True)
        with ThreadPoolExecutor(max_workers=1) as executor:
            for call in (lambda: held.__exit__(None, None, None),
                         lambda: held.matched_source_files(tmp_path, {"source.py": digest})):
                with pytest.raises(ValueError, match="closed or foreign"):
                    executor.submit(call).result()
        assert held.matched_source_files(tmp_path, {"source.py": digest}) == {"source.py"}
