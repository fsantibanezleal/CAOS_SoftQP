"""The profile factory retains externally pinned host and generated-source evidence."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1] / "environments/method-extension-scientific"
spec = importlib.util.spec_from_file_location("custody", ROOT / "custody.py")
custody = importlib.util.module_from_spec(spec)
spec.loader.exec_module(custody)
sys.modules.setdefault("custody", custody)
spec = importlib.util.spec_from_file_location("receipt_factory", ROOT / "build_profile.py")
factory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(factory)


def write_json(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    host = tmp_path / "MpOAV.dll"
    host.write_bytes(b"Excluded host identity control")
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    publisher = "CN=Microsoft Windows, O=Microsoft Corporation, L=Redmond, S=Washington, C=US"
    host_receipt = tmp_path / "host.json"
    host_hash = write_json(host_receipt, dict(bytes=host.stat().st_size, path=str(host),
        sha256=digest(host), status="Valid", publisher=publisher, thumbprint="control"))
    generated = tmp_path / "render.py"
    generated.write_bytes(b"# Excluded render, never executed\n")
    recipe = {}
    for relative in factory.DERIVED_RECIPE_FILES:
        path = runtime / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("# " + relative + "\n").encode())
        recipe[relative] = digest(path)
    scope = {factory.DERIVED_MODULE: dict(identity=[generated.stat().st_size, digest(generated)], recipe=recipe)}
    reviewed = tmp_path / "reviewed-profile.json"
    reviewed_hash = write_json(reviewed, {"scientific_runtime": {"derived_python": scope}})
    derived = tmp_path / "derived.json"
    derived_hash = write_json(derived, dict(recipe_only_excluded_software_control=True,
        torch="2.15.0+cpu", observed=[dict(module=factory.DERIVED_MODULE,
            sha256=digest(generated), bytes=generated.stat().st_size,
            template_sha256=recipe["Lib/site-packages/torch_geometric/nn/conv/propagate.jinja"])]))
    monkeypatch.setattr(factory, "_authenticode", lambda path: dict(status="Valid", publisher=publisher,
                                                                  thumbprint="control"))
    return dict(runtime=runtime, host_receipt=host_receipt, host_receipt_sha256=host_hash,
        derived_receipt=derived, derived_receipt_sha256=derived_hash,
        derived_profile=reviewed, derived_profile_sha256=reviewed_hash, derived_source=generated)


def test_reviewed_receipts_bind_actual_bytes_without_executing_render(receipts):
    fields, retained = factory.validate_receipts(**receipts)
    assert set(fields) == {"host_native", "derived_python", "source_receipts"}
    assert fields["host_native"]["signature_receipt_sha256"] == receipts["host_receipt_sha256"]
    assert retained["host-native-receipt.json"] == receipts["host_receipt"].read_bytes()
    assert retained["derived-recipe-receipt.json"] == receipts["derived_receipt"].read_bytes()
    assert b"never executed" in retained["derived-render.py"]
    assert json.loads(retained["derived-recipe-receipt.json"])["recipe_only_excluded_software_control"]


@pytest.mark.parametrize("key", ["host_receipt_sha256", "derived_receipt_sha256", "derived_profile_sha256"])
def test_adversarial_missing_or_wrong_independent_pin_refuses(receipts, key):
    for value in (None, "0" * 64):
        with pytest.raises(ValueError):
            factory.validate_receipts(**(receipts | {key: value}))


@pytest.mark.parametrize("mutation", ["host", "signature", "recipe", "render", "scope", "receipt"])
def test_adversarial_actual_bytes_signature_or_source_substitution_refuses(receipts, monkeypatch, mutation):
    if mutation == "host":
        host = Path(json.loads(receipts["host_receipt"].read_bytes())["path"])
        host.write_bytes(b"Changed host bytes")
    elif mutation == "signature":
        monkeypatch.setattr(factory, "_authenticode", lambda path: dict(status="NotSigned", publisher="", thumbprint=""))
    elif mutation == "recipe":
        (receipts["runtime"] / factory.DERIVED_RECIPE_FILES[0]).write_bytes(b"Changed recipe")
    elif mutation == "render":
        receipts["derived_source"].write_bytes(b"Changed render")
    elif mutation == "scope":
        value = json.loads(receipts["derived_profile"].read_bytes())
        value["scientific_runtime"]["derived_python"]["foreign.module"] = {}
        receipts["derived_profile_sha256"] = write_json(receipts["derived_profile"], value)
    else:
        value = json.loads(receipts["derived_receipt"].read_bytes())
        value["observed"][0]["module"] = "foreign.module"
        receipts["derived_receipt_sha256"] = write_json(receipts["derived_receipt"], value)
    with pytest.raises(ValueError):
        factory.validate_receipts(**receipts)


def test_adversarial_receipt_alias_refuses_before_signature_probe(receipts, tmp_path):
    import os

    alias = tmp_path / "alias.json"
    os.link(receipts["host_receipt"], alias)
    try:
        with pytest.raises(ValueError):
            factory.validate_receipts(**receipts)
    finally:
        alias.unlink()


def test_retained_receipts_are_rechecked_by_runtime_verifier(receipts, tmp_path):
    import runpy

    fields, retained = factory.validate_receipts(**receipts)
    profile = tmp_path / "retained"
    profile.mkdir()
    for name, raw in retained.items():
        (profile / name).write_bytes(raw)
    check = runpy.run_path(str(ROOT / "verify.py"))["verify_source_receipts"]
    stamp = fields | {"source_kind": "committed-product-checkout"}
    check(profile, stamp)
    path = profile / "derived-render.py"
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    with pytest.raises(ValueError, match="identity"):
        check(profile, stamp)
    with pytest.raises(ValueError, match="absent"):
        check(profile, {"source_kind": "committed-product-checkout"})


def test_derived_worker_receipt_uses_factory_pinned_source_receipt(receipts, tmp_path):
    import runpy

    fields, retained = factory.validate_receipts(**receipts)
    profile = tmp_path / "worker-profile"
    profile.mkdir()
    for name, raw in retained.items():
        (profile / name).write_bytes(raw)
    stamp = fields | {"source_kind": "committed-product-checkout"}
    load_receipt = runpy.run_path(str(ROOT / "verify.py"))["load_derived_recipe_receipt"]
    actual = load_receipt(profile, stamp)
    assert actual["observed"][0]["module"] == factory.DERIVED_MODULE
    assert stamp["source_receipts"]["derived-recipe-receipt.json"] == [
        len(retained["derived-recipe-receipt.json"]), receipts["derived_receipt_sha256"]
    ]
    missing = stamp | {"source_receipts": stamp["source_receipts"] | {}}
    del missing["source_receipts"]["derived-recipe-receipt.json"]
    with pytest.raises(ValueError, match="identity is absent"):
        load_receipt(profile, missing)
    tampered = stamp | {"source_receipts": stamp["source_receipts"] | {
        "derived-recipe-receipt.json": [len(retained["derived-recipe-receipt.json"]), "0" * 64]}}
    with pytest.raises(ValueError, match="identity"):
        load_receipt(profile, tampered)

    verify_source_receipts = runpy.run_path(str(ROOT / "verify.py"))["verify_source_receipts"]
    verify_source_receipts(profile, stamp)
    receipt_path = profile / "derived-recipe-receipt.json"
    raw = receipt_path.read_bytes()
    receipt_path.write_bytes(raw[:-1] + (b" " if raw[-1:] != b" " else b"\n"))
    with pytest.raises(ValueError, match="identity"):
        load_receipt(profile, stamp)


def test_system_signature_probe_does_not_inherit_incompatible_module_path(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("PSModulePath", "Excluded-PowerShell-7-module-control")
    observed = {}
    def run(command, **kwargs):
        observed.update(command=command, **kwargs)
        return SimpleNamespace(stdout='{"status":"Valid","publisher":"control","thumbprint":"control"}',
                               stderr="")
    monkeypatch.setattr(factory.subprocess, "run", run)
    assert factory._authenticode(tmp_path / "MpOAV.dll")["status"] == "Valid"
    assert Path(observed["command"][0]).is_absolute()
    assert not any(key.casefold() == "psmodulepath" for key in observed["env"])
    assert "-ErrorAction Stop" in observed["command"][-1]
