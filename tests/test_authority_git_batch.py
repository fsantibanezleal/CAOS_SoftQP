"""Exact Git object verification for the I1 source inventory."""

import subprocess

import pytest

from pipeline.learned_comparison import authority as a, contracts as c


@pytest.fixture
def committed(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", str(tmp_path), *args],
                                       stderr=subprocess.DEVNULL).strip()

    git("init")
    files = {"a.py": b"first\n", "sub/b.py": b"second\0\n"}
    for name, raw in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    git("add", "--all")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")
    return tmp_path, git("rev-parse", "HEAD").decode(), {k: c.digest(v) for k, v in files.items()}


def test_committed_batch_checks_exact_objects_and_ignores_replacement(committed):
    root, commit, files = committed
    (root / "a.py").write_bytes(b"replacement\n")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL).strip()
    git("add", "a.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "replacement")
    alternate = git("rev-parse", "HEAD").decode()
    git("replace", commit, alternate)
    assert git("show", f"{commit}:a.py") == b"replacement"
    a._committed_sources(root, commit, files)
    with pytest.raises(c.ContractError, match="reviewed Git object"):
        a._committed_sources(root, commit, {**files, "a.py": "0" * 64})
    with pytest.raises(c.ContractError, match="reviewed Git object"):
        a._committed_sources(root, commit, {**files, "missing.py": "0" * 64})
    with pytest.raises(c.ContractError, match="source commit"):
        a._committed_sources(root, "--help", files)


@pytest.mark.parametrize("corruption", ["header", "payload", "trailer", "failure"])
def test_batch_refuses_corrupt_or_failed_git_output(committed, monkeypatch, corruption):
    root, commit, files = committed
    original = subprocess.run

    def corrupt(command, **kwargs):
        result = original(command, **kwargs)
        if "cat-file" in command:
            raw = result.stdout
            if corruption == "header":
                result.stdout = b"x" + raw[1:]
            elif corruption == "payload":
                start = raw.index(b"\n") + 1
                result.stdout = raw[:start] + b"x" + raw[start + 1:]
            elif corruption == "trailer":
                result.stdout = raw + b"x"
            else:
                result.returncode = 1
        return result

    monkeypatch.setattr(a.subprocess, "run", corrupt)
    with pytest.raises(c.ContractError, match="reviewed Git object"):
        a._committed_sources(root, commit, files)

def test_worker_git_proof_is_bound_to_worker_and_complete_lock(committed, monkeypatch):
    root, commit, files = committed
    calls = []
    original = a._committed_sources

    def observed(*args):
        calls.append(args)
        return original(*args)

    monkeypatch.setattr(a, "_committed_sources", observed)
    a._committed_in_worker.cache_clear()
    try:
        worker = object()
        entries = tuple(sorted(files.items()))
        a._committed_in_worker(worker, root, commit, entries)
        a._committed_in_worker(worker, root, commit, entries)
        assert len(calls) == 1
        changed = dict(files, **{"a.py": "0" * 64})
        with pytest.raises(c.ContractError):
            a._committed_in_worker(worker, root, commit, tuple(sorted(changed.items())))
        a._committed_in_worker(object(), root, commit, entries)
        assert len(calls) == 3
    finally:
        a._committed_in_worker.cache_clear()
