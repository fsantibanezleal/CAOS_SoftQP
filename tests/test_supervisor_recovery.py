"""Excluded controls for bounded Windows process-inventory retries."""
from pathlib import Path
import runpy

import pytest

R = runpy.run_path(str(Path(__file__).resolve().parents[1]
                       / "environments/method-extension-scientific/supervisor_recovery.py"))["retry_inventory"]


def test_transient_incomplete_inventory_is_requeried():
    attempts = []
    def query(job):
        attempts.append(job)
        if len(attempts) < 3:
            raise ValueError("incomplete owned process inventory")
        return (42,)
    clock = iter((0, 0.01, 0.02))
    assert R(query, "job", clock=lambda: next(clock), sleep=lambda _: None) == (42,)
    assert attempts == ["job"] * 3


def test_persistent_or_unrelated_inventory_failure_is_closed():
    clock = iter((0, 0.11))
    def incomplete(_):
        raise ValueError("incomplete owned process inventory")
    with pytest.raises(ValueError, match="incomplete"):
        R(incomplete, None, clock=lambda: next(clock), sleep=lambda _: None)
    def unrelated(_):
        raise ValueError("cannot query owned process tree")
    with pytest.raises(ValueError, match="cannot query"):
        R(unrelated, None, clock=lambda: 0, sleep=lambda _: pytest.fail("unexpected retry"))


def test_recovery_arguments_are_not_forwarded_to_historical_worker():
    scope = runpy.run_path(str(Path(__file__).resolve().parents[1]
                               / "environments/method-extension-scientific/supervisor_recovery.py"))
    args = ["--campaign", "--expected-supervisor-commit", "commit", "--profile", "profile",
            "--expected-supervisor-source-sha256", "digest", "--expected-profile-sha256", "profile-digest"]
    args += ["--expected-supervisor-commit=commit", "--expected-supervisor-source-sha256=digest"]
    assert scope["worker_arguments"](args) == [
        "--campaign", "--profile", "profile", "--expected-profile-sha256", "profile-digest"]


def test_historical_supervisor_executes_only_the_verified_bytes(tmp_path):
    import hashlib
    import json
    scope = runpy.run_path(str(Path(__file__).resolve().parents[1]
                               / "environments/method-extension-scientific/supervisor_recovery.py"))
    raw = b"def supervise(): return __file__\n"
    (tmp_path / "verify.py").write_bytes(raw)
    sha = lambda data: hashlib.sha256(data).hexdigest()
    provenance = json.dumps({"scientific_runtime": {"verifier_sha256": sha(raw)}}).encode()
    (tmp_path / "provenance.json").write_bytes(provenance)
    assert scope["load_supervisor"](tmp_path, sha(provenance))() == str(tmp_path / "verify.py")
    (tmp_path / "verify.py").write_bytes(b"raise RuntimeError('unverified')\n")
    with pytest.raises(ValueError, match="verifier differs"):
        scope["load_supervisor"](tmp_path, sha(provenance))
