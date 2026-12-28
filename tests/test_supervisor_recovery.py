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


def test_historical_supervisor_executes_only_the_verified_bytes(tmp_path, monkeypatch):
    import hashlib
    import json
    scope = runpy.run_path(str(Path(__file__).resolve().parents[1]
                               / "environments/method-extension-scientific/supervisor_recovery.py"))
    monkeypatch.setitem(scope["load_supervisor"].__globals__, "supervisor_source", lambda raw: raw)
    raw = b"def supervise(): return __file__\n"
    (tmp_path / "verify.py").write_bytes(raw)
    sha = lambda data: hashlib.sha256(data).hexdigest()
    provenance = json.dumps({"scientific_runtime": {"verifier_sha256": sha(raw)}}).encode()
    (tmp_path / "provenance.json").write_bytes(provenance)
    assert scope["load_supervisor"](tmp_path, sha(provenance))() == str(tmp_path / "verify.py")
    (tmp_path / "verify.py").write_bytes(b"raise RuntimeError('unverified')\n")
    with pytest.raises(ValueError, match="verifier differs"):
        scope["load_supervisor"](tmp_path, sha(provenance))


def test_supervisor_deadline_patch_requires_exact_historical_block():
    scope = runpy.run_path(str(Path(__file__).resolve().parents[1]
                               / "environments/method-extension-scientific/supervisor_recovery.py"))
    patched = scope["supervisor_source"](scope["OLD_SLOT_BLOCK"].encode())
    assert patched == scope["NEW_SLOT_BLOCK"]
    assert patched.index("if done.is_file()") < patched.index("else:")
    assert patched.count("source slot deadline exceeded") == 1
    with pytest.raises(ValueError, match="deadline block differs"):
        scope["supervisor_source"](b"unexpected source")


@pytest.mark.parametrize("present,seconds,accepted", [(True, 14.0, True), (True, 31.0, False), (False, 14.0, False)])
def test_late_supervisor_observation_requires_valid_worker_terminal(present, seconds, accepted):
    from types import SimpleNamespace
    import textwrap
    scope = runpy.run_path(str(Path(__file__).resolve().parents[1]
                               / "environments/method-extension-scientific/supervisor_recovery.py"))
    events = []
    env = dict(slot_started=0, slot=0, done=SimpleNamespace(is_file=lambda: present),
               read_marker=lambda *a, **k: dict(ordinal=0, pid=42, request_sha256="request", worker_seconds=seconds),
               sample_stage=None, result={"owned_pids": [42]}, expected_request="request",
               LIMITS={"generate": 30}, time=SimpleNamespace(monotonic=lambda: 40),
               supervisor_audit=SimpleNamespace(check=lambda **k: events.append("audit")))
    def require(ok, message):
        if not ok:
            raise ValueError(message)
    env["require"] = require
    block = textwrap.dedent(scope["NEW_SLOT_BLOCK"])
    if accepted:
        exec(block, env)
        assert env["slot"] == 1 and events == ["audit"]
    else:
        with pytest.raises(ValueError):
            exec(block, env)
