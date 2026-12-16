"""Positive conformance of the real normalization, producer and compiler boundary."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is required for real code-generation controls")
def test_contract_normalization_conformance() -> None:
    result = subprocess.run(
        [shutil.which("node"), "--test", "--test-reporter=tap",
         "frontend/scripts/normalize-contract-document.test.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    count = re.search(r"^# pass (\d+)$", result.stdout, re.MULTILINE)
    assert count and int(count.group(1)) >= 45, result.stdout
    assert "# fail 0" in result.stdout and "# skipped 0" in result.stdout, result.stdout
    for meaning in (
        "actual producer and TypeScript compile inline unions, unrelated payloads and structural recursion",
        "direct external definitions keep names, equivalent sharing and nested ownership",
        "escaped tokens, nested definitions and property tails preserve source targets",
        "property names, annotations and standard $comment remain literal data",
        "emits a valid output fragment for c%d",
        "emits a valid root-component fragment for c%d",
        "roundtrips encoded percent tails through hoisted nested definitions",
        "actual producer and TypeScript compile encoded fragment targets with exact string types",
    ):
        assert meaning in result.stdout, result.stdout
