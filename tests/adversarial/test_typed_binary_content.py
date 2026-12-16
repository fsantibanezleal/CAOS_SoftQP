"""Typed raw numeric buffers remain binary even when all bytes decode as UTF-8."""

import importlib.util
from pathlib import Path

import pytest
from planting import git_commit, guard as run_guard, make_tree


@pytest.fixture
def guard():
    path = Path(__file__).resolve().parents[2] / "scripts/check_content_standards.py"
    spec = importlib.util.spec_from_file_location("typed_binary_content_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("suffix", [".f64", ".f32", ".i64", ".i32", ".u64", ".u32", ".u16", ".u8"])
def test_actual_guard_skips_all_zero_typed_numeric_buffer(tmp_path, suffix):
    repo = make_tree(tmp_path / "repo", "scripts/check_content_standards.py", "VERSION")
    (repo / ("checkpoint" + suffix)).write_bytes(b"\x00" * 8192)
    git_commit(repo)
    result = run_guard(repo, "check_content_standards.py")
    assert result.returncode == 0, result.stdout


def test_text_formats_keep_control_character_checks(guard):
    for suffix in (".tex", ".bib", ".md", ".json", ".csv", ".ipynb"):
        assert suffix not in guard.BINARY_SUFFIXES
