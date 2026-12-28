"""PIQP's native module alias must remain bound to the reviewed runtime."""

import hashlib
import json
import sys
from types import ModuleType

import pytest

from pipeline.learned_comparison import authority as a, contracts as c


def test_wrapper_resolution_follows_search_path_even_with_loaded_alias(tmp_path, monkeypatch):
    wrapper = tmp_path / "piqp/__init__.py"
    wrapper.parent.mkdir()
    wrapper.write_text("# shadow\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setitem(sys.modules, "piqp", ModuleType("piqp"))
    assert a._piqp_wrapper_spec().origin == str(wrapper)


def test_native_alias_requires_pinned_owned_bytes(tmp_path):
    prefix, profile = tmp_path / "runtime", tmp_path / "profile"
    native = prefix / "Lib/site-packages/piqp/piqp_python_avx2.pyd"
    native.parent.mkdir(parents=True)
    profile.mkdir()
    native.write_bytes(b"native")
    relative = native.relative_to(prefix).as_posix()
    manifest = {"runtime": {relative: [6, c.digest(b"native")]}, "module_owners": {relative: "piqp"}}
    raw = (json.dumps(manifest, indent=2) + "\n").encode()
    (profile / "custody.json").write_bytes(raw)
    fingerprint = hashlib.sha256(raw).hexdigest()
    a._verify_piqp_native(str(native), prefix, profile, fingerprint)
    with pytest.raises(c.ContractError, match="outside runtime"):
        a._verify_piqp_native(str(tmp_path / "other.pyd"), prefix, profile, fingerprint)
    with pytest.raises(c.ContractError, match="not pinned"):
        a._verify_piqp_native(str(native.with_name("other.pyd")), prefix, profile, fingerprint)
    native.write_bytes(b"forged")
    with pytest.raises(c.ContractError, match="identity"):
        a._verify_piqp_native(str(native), prefix, profile, fingerprint)
    manifest["module_owners"][relative] = "other"
    raw = (json.dumps(manifest, indent=2) + "\n").encode()
    (profile / "custody.json").write_bytes(raw)
    with pytest.raises(c.ContractError, match="not pinned"):
        a._verify_piqp_native(str(native), prefix, profile, c.digest(raw))
