"""Owned diagnostic reservations use byte-only excluded fixtures."""

import io
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


V = runpy.run_path(str(Path(__file__).resolve().parents[1]
                         / "environments/method-extension-scientific/verify.py"))


def test_adversarial_actual_profile_recipe_and_retained_render_shape_are_admitted(tmp_path):
    import hashlib

    raw = b"# excluded retained render bytes\n"
    name = "torch_geometric.nn.conv.le_conv_LEConv_propagate"
    (tmp_path / (name + "_12345678.py")).write_bytes(raw)
    (tmp_path / "imports.json").write_bytes(b"{}")
    stamp = {"derived_python": {name: {"identity": [len(raw), hashlib.sha256(raw).hexdigest()], "recipe": {}}}}
    assert V["generation_supervisor_bytes"](tmp_path, {}, stamp, imports_verified=True) == len(raw) + 2
    (tmp_path / (name + "_12345678.py")).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest|byte|SHA|identity|size|incomplete"):
        V["generation_supervisor_bytes"](tmp_path, {}, stamp, imports_verified=True)


@pytest.mark.parametrize("name", ["arbitrary.json", "slot-05040-start.json", "empty-bytecode-prefix"])
def test_adversarial_unknown_supervisor_files_and_slot_escape_refuse(tmp_path, name):
    (tmp_path / name).write_bytes(b"{}")
    with pytest.raises(ValueError):
        V["generation_supervisor_bytes"](tmp_path, {}, {})


def test_adversarial_log_pipe_drains_retain_only_the_fixed_reserved_bytes():
    out, err = io.BytesIO(), io.BytesIO()
    process = SimpleNamespace(stdout=io.BytesIO(b"x" * (16 * 2**20 + 1)), stderr=io.BytesIO(b"error"))
    exceeded, threads = V["bounded_generation_logs"](process, out, err)
    for thread in threads:
        thread.join(timeout=5)
    assert not any(thread.is_alive() for thread in threads)
    assert exceeded.is_set() and len(out.getvalue()) == 16 * 2**20 and err.getvalue() == b"error"


def test_adversarial_marker_size_refuses_before_a_pending_file_is_created(tmp_path):
    with pytest.raises(ValueError, match="fixed reservation"):
        V["write_marker"](tmp_path, "slot-00000-start.json", {"oversize": "x" * 8192})
    assert not list(tmp_path.iterdir())


def test_owned_slot_marker_retries_transient_permission_only(tmp_path, monkeypatch):
    marker = tmp_path / "slot-00035-ack.json"
    marker.write_text('{"ordinal": 35}', encoding="utf-8")
    original = Path.open
    attempts = []
    ticks = []

    def transient(path, *args, **kwargs):
        if path == marker:
            attempts.append(path)
            if len(attempts) <= 2:
                raise PermissionError(13, "sharing violation")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", transient)
    assert V["read_marker"](marker, tick=lambda: ticks.append(True)) == {"ordinal": 35}
    assert len(attempts) == 3
    assert len(ticks) == 2
    other = tmp_path / "other.json"
    other.write_text('{"ordinal": 35}', encoding="utf-8")
    monkeypatch.setattr(Path, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied")))
    with pytest.raises(PermissionError):
        V["read_marker"](other)


def test_owned_slot_marker_permission_retry_expires_and_preserves_refusal(tmp_path, monkeypatch):
    marker = tmp_path / "slot-00035-done.json"
    marker.write_text("{}", encoding="utf-8")
    clock = SimpleNamespace(now=0.0)
    fake_time = SimpleNamespace(monotonic=lambda: clock.now,
                                sleep=lambda seconds: setattr(clock, "now", clock.now + seconds))
    monkeypatch.setitem(V["read_marker"].__globals__, "time", fake_time)
    monkeypatch.setattr(Path, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied")))
    with pytest.raises(PermissionError):
        V["read_marker"](marker)
    assert 2 <= clock.now < 2.02


def test_generation_supervisor_audits_at_boundaries_and_bounded_intervals(tmp_path, monkeypatch):
    audit_type = V["GenerationSupervisorAudit"]
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setitem(audit_type.check.__globals__, "time", SimpleNamespace(monotonic=lambda: clock.now))
    calls = []
    monkeypatch.setitem(audit_type.check.__globals__, "generation_supervisor_bytes",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    audit = audit_type(tmp_path, {}, {})
    audit.check(imports_verified=True)
    clock.now = 9.99
    audit.check(imports_verified=True)
    assert len(calls) == 1
    audit.check(imports_verified=True, force=True)
    clock.now = 20
    audit.check(imports_verified=True)
    assert len(calls) == 3 and all(c[1]["imports_verified"] for c in calls)
    audit_type(tmp_path, None, {}).check(force=True)
    assert len(calls) == 3


def test_slot_observation_precedes_slow_boundary_audit(tmp_path, monkeypatch):
    marker = tmp_path / "slot-00001-done.json"
    marker.write_text(json.dumps(dict(ordinal=1, pid=42, request_sha256="abc", worker_seconds=2)))
    clock = SimpleNamespace(ns=29_000_000_000)
    monkeypatch.setitem(V["observe_slot_terminal"].__globals__, "time",
                        SimpleNamespace(monotonic=lambda: clock.ns / 10**9, monotonic_ns=lambda: clock.ns))
    calls = []

    def slow_audit(**kwargs):
        calls.append(kwargs)
        clock.ns += 20_000_000_000

    ended, observed = V["audit_slot_terminal"](marker, ordinal=1, request="abc", owned_pids={42},
        deadline_ns=30_000_000_000, tick=lambda: calls.append("campaign check"),
        audit=SimpleNamespace(check=slow_audit))
    assert ended["pid"] == 42 and observed == 29_000_000_000
    assert calls == [{"imports_verified": True, "force": True}, "campaign check"]


@pytest.mark.parametrize("now,pid,req", [(30, 42, "abc"), (31, 42, "abc"), (29, 43, "abc"), (29, 42, "other")])
def test_slot_observation_rejects_late_or_foreign_terminal(tmp_path, monkeypatch, now, pid, req):
    marker = tmp_path / "slot-00001-done.json"
    marker.write_text(json.dumps(dict(ordinal=1, pid=pid, request_sha256=req, worker_seconds=2)))
    monkeypatch.setitem(V["observe_slot_terminal"].__globals__, "time",
                        SimpleNamespace(monotonic=lambda: now, monotonic_ns=lambda: now * 10**9))
    with pytest.raises(ValueError):
        V["audit_slot_terminal"](marker, ordinal=1, request="abc", owned_pids={42},
            deadline_ns=30 * 10**9, tick=lambda: None,
            audit=SimpleNamespace(check=lambda **kw: pytest.fail("invalid terminal audited")))


def test_slot_ack_allows_bounded_boundary_work(tmp_path, monkeypatch):
    marker = tmp_path / "slot-00001-ack.json"
    clock = SimpleNamespace(now=0.)

    def sleep(seconds):
        clock.now += 10
        if clock.now == 20:
            marker.write_text('{"ordinal": 1}')

    monkeypatch.setitem(V["read_slot_ack"].__globals__, "time",
                        SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    assert V["read_slot_ack"](marker) == {"ordinal": 1}
    marker.unlink()
    with pytest.raises(ValueError, match="ACK deadline"):
        V["read_slot_ack"](marker, limit=10)


def test_export_checks_supervisor_timing_inventory_and_bounds():
    from pipeline.learned_comparison import contracts as c, pack_export as export

    terminals = ["a" * 64, "b" * 64]
    campaign = {"slot_observations": [[1, 10, terminals[0]], [11, 20, terminals[1]]],
                "terminal_inventory_sha256": c.digest(json.dumps(terminals, separators=(",", ":")).encode())}
    export.verify_slot_observations(campaign, 2)
    for rows in ([], [[1, 30 * 10**9 + 1, terminals[0]], [11, 20, terminals[1]]],
                 [[1, 10, terminals[0]], [9, 20, terminals[1]]],
                 [[1, 10, "c" * 64], [11, 20, terminals[1]]],
                 [[True, 10, terminals[0]], [11, 20, terminals[1]]]):
        with pytest.raises(ValueError):
            export.verify_slot_observations({**campaign, "slot_observations": rows}, 2)

    # The complete 5,040-slot projection fits the existing receipt reservation.
    rows = [[10**17 + i * 100, 10**17 + i * 100 + 50, "a" * 64] for i in range(5040)]
    assert len(json.dumps({"slot_observations": rows}, indent=2).encode()) < 4 * 2**20


def test_adversarial_supervisor_scope_binds_actual_profile_before_traversing_accounting(tmp_path):
    run, source, profile, runtime, base, tools, authority, design, engine = (
        tmp_path / name for name in ("run", "source", "profile", "runtime", "base", "tools", "authority", "design", "engine")
    )
    for directory in (run, source, profile, runtime, base, tools, authority, design, engine):
        directory.mkdir()
    args = SimpleNamespace(campaign=True, run=run, source=source, profile=profile,
                           python=runtime / "Scripts/python.exe", base_python=base / "python.exe", tools=tools)
    policy = dict(schema="softqp.r4.generate-campaign-policy/7", supervisor_root=str(run),
                  supervisor_allowance_bytes=256 * 2**20, max_artifact_bytes=8 * 2**30,
                  artifact_roots=[str(profile)], engine_root=str(engine), design_root=str(design),
                  approval={"root": str(authority)})
    with pytest.raises(ValueError, match="protected profile"):
        V["generation_storage_scope"](args, (b"{}", json.dumps(policy).encode()))
    output = tmp_path / "output"
    output.mkdir()
    policy["artifact_roots"] = [str(output)]
    assert V["generation_storage_scope"](args, (b"{}", json.dumps(policy).encode())) == policy
    args.campaign = False
    with pytest.raises(ValueError, match="durable campaign route"):
        V["generation_storage_scope"](args, (b"{}", json.dumps(policy).encode()))
