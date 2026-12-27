"""Excluded controls for scientific supervisor scratch and storage admission."""

import hashlib
import os
from pathlib import Path
import runpy
import tempfile

import pytest

VERIFY = Path(__file__).resolve().parents[1] / "environments/method-extension-scientific/verify.py"


@pytest.fixture
def verifier():
    return runpy.run_path(str(VERIFY))


def test_owned_scratch_avoids_default_probe_and_inductor_subdirectory(tmp_path, monkeypatch, verifier):
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(tempfile, "_get_default_tempdir", lambda: pytest.fail("unexpected temp probe"))
    monkeypatch.setenv("TORCHINDUCTOR_CACHE_DIR", "previous")
    verifier["generation_worker_scratch"](tmp_path)
    assert Path(tempfile.gettempdir()) == tmp_path
    assert Path(os.environ["TORCHINDUCTOR_CACHE_DIR"]) == tmp_path
    os.makedirs(os.environ["TORCHINDUCTOR_CACHE_DIR"], exist_ok=True)
    assert list(tmp_path.iterdir()) == []


def test_supervisor_still_rejects_unknown_files_and_directories(tmp_path, verifier):
    unknown = tmp_path / "unapproved"
    unknown.write_bytes(b"x")
    with pytest.raises(ValueError, match="unapproved"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, {})
    unknown.unlink()
    unknown.mkdir()
    with pytest.raises(ValueError, match="nonregular"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, {})


def test_supervisor_checks_pinned_derived_bytes_and_size(tmp_path, verifier):
    name = "torch_geometric.nn.conv.le_conv_LEConv_propagate"
    raw = b"approved"
    stamp = {"derived_python": {name: {"identity": [len(raw), hashlib.sha256(raw).hexdigest()]}}}
    path = tmp_path / (name + "_abcdefgh.py")
    path.write_bytes(b"")
    assert verifier["generation_supervisor_bytes"](tmp_path, {}, stamp) == 0
    path.write_bytes(raw[:3])
    assert verifier["generation_supervisor_bytes"](tmp_path, {}, stamp) == 3
    duplicate = tmp_path / (name + "_ijklmnop.py")
    duplicate.write_bytes(b"")
    with pytest.raises(ValueError, match="duplicate"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, stamp)
    duplicate.unlink()
    path.write_bytes(raw + b"x")
    with pytest.raises(ValueError, match="oversized"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, stamp)
    path.write_bytes(raw)
    (tmp_path / "imports.json").write_bytes(b"{}")
    assert verifier["generation_supervisor_bytes"](tmp_path, {}, stamp) == len(raw) + 2
    path.write_bytes(raw[:3])
    with pytest.raises(ValueError, match="incomplete"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, stamp)
    path.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="identity"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, stamp)
    (tmp_path / "imports.json").unlink()
    with pytest.raises(ValueError, match="receipt disappeared"):
        verifier["generation_supervisor_bytes"](tmp_path, {}, stamp, imports_verified=True)
    (tmp_path / "imports.json").write_bytes(b"{}")
    path.write_bytes(raw + b"x")
    with pytest.raises(ValueError):
        verifier["generation_supervisor_bytes"](tmp_path, {}, stamp)
