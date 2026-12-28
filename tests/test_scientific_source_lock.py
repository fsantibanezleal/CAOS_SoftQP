"""Source-lock production controls use real, excluded Git repositories."""

import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

import test_committed_runtime_source as committed_controls
from test_committed_runtime_source import git, source
from pipeline.learned_comparison import authority

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/build_scientific_source_lock.py"
spec = importlib.util.spec_from_file_location("scientific_source_lock", SCRIPT)
lock_tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock_tool)


@pytest.fixture
def product_repo(tmp_path):
    root, _ = committed_controls.repo.__wrapped__(tmp_path)
    helper = root / "environments/method-extension-scientific/committed_source.py"
    helper.write_bytes(lock_tool.HELPER.read_bytes())
    git(root, "add", str(helper))
    git(root, "commit", "-qm", "Use the real committed source policy")
    return root, git(root, "rev-parse", "HEAD")


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "engine"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Fixture Owner")
    git(root, "config", "user.email", "fixture@example.invalid")
    checker = root / lock_tool.CHECKER
    checker.parent.mkdir(parents=True)
    checker.write_bytes(b"# excluded checker\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Create excluded checker")
    return root, git(root, "rev-parse", "HEAD")


def test_source_lock_binds_the_complete_committed_numerical_scope(product_repo, engine, tmp_path):
    product, product_head = product_repo
    engine_root, engine_head = engine
    lock = lock_tool.build_lock(product, product_head, engine_root, engine_head)
    rows, _ = source.admitted_checkout(product, product_head)
    assert lock["files"] == {name: row["sha256"] for name, row in rows.items()}
    output = tmp_path / "lock.json"
    digest = lock_tool.write_lock(output, product, engine_root, lock)
    assert hashlib.sha256(output.read_bytes()).hexdigest() == digest
    assert json.loads(output.read_bytes()) == lock
    with pytest.raises(FileExistsError):
        lock_tool.write_lock(output, product, engine_root, lock)
    with pytest.raises(ValueError, match="outside"):
        lock_tool.write_lock(product / "lock.json", product, engine_root, lock)


def test_scientific_authority_required_files_are_in_source_custody(product_repo, engine):
    product, product_head = product_repo
    engine_root, engine_head = engine
    lock = lock_tool.build_lock(product, product_head, engine_root, engine_head)
    assert set(source.DOCUMENTS) <= lock["files"].keys()
    assert all(any(path == scope or path.startswith(scope + "/")
                   for scope in source.PREFIXES + source.SUPPORT + source.DOCUMENTS)
               for path in authority._REQUIRED_FILES)
    rows, _ = source.admitted_checkout(product, product_head)
    assert set(source.DOCUMENTS) <= source.source_manifest(rows).keys()


def test_required_registration_document_cannot_be_missing(product_repo, engine):
    product, _ = product_repo
    engine_root, engine_head = engine
    git(product, "rm", source.DOCUMENTS[0])
    git(product, "commit", "-qm", "Remove required document in excluded control")
    head = git(product, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="scope incomplete"):
        lock_tool.build_lock(product, head, engine_root, engine_head)


def test_adversarial_changed_engine_or_product_cannot_issue_lock(product_repo, engine):
    product, product_head = product_repo
    engine_root, engine_head = engine
    (engine_root / lock_tool.CHECKER).write_bytes(b"# substituted\n")
    with pytest.raises(ValueError, match="checker differs"):
        lock_tool.build_lock(product, product_head, engine_root, engine_head)
    (engine_root / lock_tool.CHECKER).write_bytes(b"# excluded checker\n")
    (product / source.SUPPORT[0]).write_bytes(b"# modified\n")
    with pytest.raises(ValueError, match="dirty"):
        lock_tool.build_lock(product, product_head, engine_root, engine_head)
    with pytest.raises(ValueError, match="HEAD"):
        lock_tool.build_lock(product, "0" * 40, engine_root, engine_head)


def test_adversarial_dirty_helper_is_not_executed(product_repo, monkeypatch):
    product, _ = product_repo
    helper = product / "environments/method-extension-scientific/committed_source.py"
    helper.write_bytes(b"raise AssertionError('dirty helper executed')\n")
    monkeypatch.setattr(lock_tool, "ROOT", product)
    monkeypatch.setattr(lock_tool, "HELPER", helper)
    with pytest.raises(ValueError, match="helper differs"):
        lock_tool._source_helper()


def test_adversarial_source_mutation_during_engine_check_refuses(product_repo, engine, monkeypatch):
    product, product_head = product_repo
    engine_root, engine_head = engine
    helper = lock_tool._source_helper()
    original = helper.git

    def change(root, *args, **kwargs):
        result = original(root, *args, **kwargs)
        if root == engine_root and args[0] == "show":
            (product / source.SUPPORT[0]).write_bytes(b"# concurrent change\n")
        return result

    monkeypatch.setattr(helper, "git", change)
    monkeypatch.setattr(lock_tool, "_source_helper", lambda: helper)
    with pytest.raises(ValueError, match="dirty"):
        lock_tool.build_lock(product, product_head, engine_root, engine_head)


def test_adversarial_redirected_output_parent_is_refused(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "redirect"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="absolute parent"):
            lock_tool.write_lock(link / "lock.json", tmp_path / "product", tmp_path / "engine", {})
        assert not (target / "lock.json").exists()
    finally:
        if os.name == "nt":
            os.rmdir(link)
        else:
            link.unlink()


def test_adversarial_different_committed_helper_cannot_choose_scope(product_repo, engine):
    product, _ = product_repo
    engine_root, engine_head = engine
    helper = product / "environments/method-extension-scientific/committed_source.py"
    helper.write_bytes(b"# alternate policy\n")
    git(product, "add", str(helper))
    git(product, "commit", "-qm", "Change excluded policy")
    with pytest.raises(ValueError, match="different committed source helper"):
        lock_tool.build_lock(product, git(product, "rev-parse", "HEAD"), engine_root, engine_head)


@pytest.mark.parametrize("name", ["existing.json:stream", "NUL", "COM1.txt", "trailing.", "trailing "])
def test_adversarial_nonregular_output_names_are_refused(tmp_path, name):
    with pytest.raises(ValueError, match="regular filename"):
        lock_tool.write_lock(tmp_path / name, tmp_path / "product", tmp_path / "engine", {})
