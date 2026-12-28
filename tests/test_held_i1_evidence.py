"""Windows custody controls for the exact approved I1 evidence set."""
import hashlib
import os
from pathlib import Path
import runpy
import threading

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows file custody")
H = runpy.run_path(str(Path(__file__).resolve().parents[1] / "environments/method-extension-scientific/custody.py"))


def test_held_evidence_is_exact_scoped_and_revoked(tmp_path):
    root = tmp_path / "governance"
    root.mkdir()
    file = root / "index.json"
    raw = b'{"index":1}\n'
    file.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    with H["HeldInventory"]() as held:
        held.seal_evidence(root, {"index.json": digest})
        (root / "new-output.json").write_bytes(b"allowed")
        assert held.read_evidence(root, "index.json", digest) == raw
        assert held.read_evidence(root, "../index.json", digest) is None
        assert held.read_evidence(tmp_path, "index.json", digest) is None
        with pytest.raises(ValueError):
            held.read_evidence(root, "index.json", "0" * 64)
        with pytest.raises(OSError):
            file.write_bytes(b"changed")
        errors = []
        def foreign():
            try:
                held.read_evidence(root, "index.json", digest)
            except ValueError as error:
                errors.append(error)
        thread = threading.Thread(target=foreign)
        thread.start()
        thread.join()
        assert len(errors) == 1
    with pytest.raises(ValueError):
        held.read_evidence(root, "index.json", digest)
    file.write_bytes(b"released")
