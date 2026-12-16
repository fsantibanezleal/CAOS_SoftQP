"""Meaningful negative controls, kept distinct from positive code-generation conformance."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is required for real CLI controls")


def test_adversarial_definition_name_and_target_refusals() -> None:
    names = (
        "adversarial: generated names cannot collide with an original component",
        "adversarial: incompatible external definitions and component collisions retain refusal",
        "adversarial: a reference cannot target an annotation value instead of a schema",
    )
    pattern = "^(?:" + "|".join(re.escape(name) for name in names) + ")$"
    result = subprocess.run(
        [NODE, "--test", "--test-reporter=tap", "--test-name-pattern=" + pattern,
         "frontend/scripts/normalize-contract-document.test.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    count = re.search(r"^# pass (\d+)$", result.stdout, re.MULTILINE)
    assert count and int(count.group(1)) == len(names), result.stdout
    assert "# fail 0" in result.stdout, result.stdout
    for name in names:
        assert name in result.stdout, result.stdout


def _npm_cli() -> Path:
    launcher = shutil.which("npm")
    assert launcher, "A normal npm installation and populated cache are required"
    path = Path(launcher)
    candidates = (path.resolve(), path.parent / "node_modules/npm/bin/npm-cli.js",
                  Path(NODE).parent / "node_modules/npm/bin/npm-cli.js")
    for candidate in candidates:
        if candidate.name == "npm-cli.js" and candidate.is_file():
            return candidate
    raise AssertionError("Cannot locate the installed npm CLI")


def test_adversarial_cli_refusals_preserve_existing_target(tmp_path) -> None:
    """One normal offline install, positive CLI control, then nine actual pre-write refusals."""
    fixture = tmp_path / "fixture"
    frontend = fixture / "frontend"
    for name in ("package.json", "package-lock.json", "scripts/gen-contract-types.mjs",
                 "scripts/normalize-contract-document.mjs", "scripts/codegen-compatibility.mjs"):
        target = frontend / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "frontend" / name, target)
    installed = subprocess.run([NODE, str(_npm_cli()), "ci", "--offline"], cwd=frontend,
                               capture_output=True, text=True, timeout=180)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    contracts = fixture / "docs/contracts"
    contracts.mkdir(parents=True)
    target = frontend / "src/lib/contract.gen.ts"
    target.parent.mkdir(parents=True)
    api = contracts / "api.openapi.json"

    def generate(schemas):
        api.write_text(json.dumps({"openapi": "3.1.0", "info": {"title": "CLI boundary", "version": "1"},
                                   "paths": {}, "components": {"schemas": schemas}}), encoding="utf-8")
        return subprocess.run([NODE, "scripts/gen-contract-types.mjs"], cwd=frontend,
                              capture_output=True, text=True, timeout=60)

    target.write_bytes(b"// positive sentinel\n")
    positive = generate({"Positive": {"type": "string"}})
    assert positive.returncode == 0, positive.stdout + positive.stderr
    assert b"Positive: string" in target.read_bytes()
    cases = {
        "dangling": {"A": {"$ref": "#/components/schemas/Missing"}},
        "escape": {"A": {"$ref": "#/components/schemas/A/~2"}},
        "resource": {"A": {"$id": "urn:unsupported:A", "type": "string"}},
        "anchor": {"A": {"$anchor": "entry", "type": "string"}},
        "cycle": {"A": {"$ref": "#/components/schemas/B"}, "B": {"$ref": "#/components/schemas/A"}},
        "sibling": {"A": {"$ref": "external.json", "maxLength": 2}},
        "legacy": {"A": {"dependencies": {"x": {"type": "string"}}}},
        "remote": {"A": {"$ref": "https://example.invalid/do-not-fetch.json"}},
    }
    identity = json.dumps(["inline", "Container", "$defs", "Entry"], separators=(",", ":")).encode()
    collision = "__caos_inline_def__" + identity.hex()
    cases["collision"] = {"Container": {"$defs": {"Entry": {"type": "string"}},
                                         "$ref": "#/components/schemas/Container/$defs/Entry"}, collision: True}
    (contracts / "external.json").write_text('{"type":"string"}', encoding="utf-8")
    evidence = []
    for name, schemas in cases.items():
        sentinel = ("// prior target: " + name + "\n").encode()
        target.write_bytes(sentinel)
        result = generate(schemas)
        assert result.returncode != 0, name
        assert "Contract normalization:" in result.stderr, result.stdout + result.stderr
        assert target.read_bytes() == sentinel, name
        evidence.append({"case": name, "exit_code": result.returncode, "target_unchanged": True,
                         "sha256": hashlib.sha256(sentinel).hexdigest()})
    assert len(evidence) == 9
    (tmp_path / "cli-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    assert os.path.commonpath((str(fixture.resolve()), str(tmp_path.resolve()))) == str(tmp_path.resolve())
