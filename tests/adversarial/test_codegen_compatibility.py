"""Bind the real Node dependency adversaries to the SDD's named-test boundary."""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest
from planting import ROOT


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is required for the real vendor adversaries")
def test_adversarial_codegen_dependency_boundary() -> None:
    result = subprocess.run(
        [shutil.which("node"), "--test", "--test-reporter=tap",
         "frontend/scripts/codegen-compatibility.test.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=180,  # bounded allowance for slow Windows hosts
    )
    assert result.returncode == 0, result.stdout + result.stderr
    count = re.search(r"^# pass (\d+)$", result.stdout, re.MULTILINE)
    assert count and int(count.group(1)) >= 18, result.stdout
    assert "# fail 0" in result.stdout and "# skipped 0" in result.stdout, result.stdout
    assert "unsupported minimatch@11.0.1 fails before vendor mutation" in result.stdout, result.stdout
