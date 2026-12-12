"""Teaching inputs have independent sign and solution checks."""

import os

import pytest
from softqp.solvers import solve

from pipeline.notebook_method_examples import (
    elastic_dispatch_example,
    run_initializer_lesson,
    shared_peak_example,
    signed_row_example,
)


@pytest.mark.parametrize(
    ("target", "lower", "upper", "expected_x", "expected_y"),
    [(-2.0, -1.0, 1.0, -1.0, -1.0), (2.0, -1.0, 1.0, 1.0, 1.0), (2.0, 0.5, 0.5, 0.5, 1.5)],
)
def test_native_lift_recovers_analytic_signed_row(target, lower, upper, expected_x, expected_y):
    observed = solve(signed_row_example(target, lower, upper), "lifted", reference_backend="stock")
    assert observed["x"] == pytest.approx([expected_x], abs=1e-5)
    assert observed["y"] == pytest.approx([expected_y], abs=1e-5)


@pytest.mark.parametrize(
    ("method", "module", "version"),
    [("clarabel", "clarabel", "0.11.1"), ("proxqp", "proxsuite", "0.7.2"), ("piqp", "piqp", "0.6.4")],
)
def test_official_sparse_backend_matches_stock_on_authored_peak(method, module, version):
    pytest.importorskip(module, reason="Official comparator is installed in the notebook profile")
    from softqp.comparators.vertical import ComparatorSession
    from softqp.peak import solve_peak

    problem = shared_peak_example(target=2.0)
    expected = solve_peak(problem, method="epigraph")
    observed = ComparatorSession(problem, method).solve()
    assert observed["backend_version"] == version
    assert observed["status"] == "candidate", observed
    assert observed["metrics"]["epigraph"]["accepted"]
    assert sum(observed["x"]) == pytest.approx(0.5, abs=1e-7)
    assert observed["x"] == pytest.approx(expected["x"], abs=1e-6)
    assert observed["metrics"]["objective"] == pytest.approx(expected["metrics"]["objective"], abs=1e-6)


@pytest.mark.parametrize(("request_value", "dispatch", "price"), [(-0.4, 0.3, 0.0), (0.2, 0.5, 0.2), (1.4, 0.75, 0.9)])
def test_proxqp_recovers_the_three_analytic_regimes(request_value, dispatch, price):
    pytest.importorskip("proxsuite", reason="Official comparator is installed in the notebook profile")
    result = solve(elastic_dispatch_example(request_value), "proxqp")
    assert result["status"] == "candidate"
    assert result["x"] == pytest.approx([dispatch, 1.0 - dispatch], abs=1e-6)
    assert result["y"][0] == pytest.approx(price, abs=1e-6)


@pytest.mark.parametrize("kwargs", [{"mode": "registered"}, {"study": "unseen-path"}, {"study": []}])
def test_initializer_rejects_operations_outside_authored_studies(kwargs):
    with pytest.raises(ValueError, match="Unknown bounded synthetic teaching exercise"):
        run_initializer_lesson("osqp", **kwargs)


def test_initializer_requires_explicit_external_educational_worker(monkeypatch):
    monkeypatch.delenv("SOFTQP_EDUCATIONAL_PYTHON", raising=False)
    with pytest.raises(ValueError, match="SOFTQP_EDUCATIONAL_PYTHON"):
        run_initializer_lesson("daqp")


@pytest.mark.skipif(not os.environ.get("SOFTQP_EDUCATIONAL_PYTHON"), reason="Requires isolated CPU teaching worker")
@pytest.mark.parametrize("method", ["osqp", "daqp"])
def test_real_teaching_fit_and_native_controls(method):
    learned = run_initializer_lesson(method, study="shifted", mode="learned")
    cold = run_initializer_lesson(method, study="shifted", mode="cold")
    previous = run_initializer_lesson(method, study="shifted", mode="previous")
    fit = learned["fit"]
    assert fit["initial_sha256"] != fit["weights_sha256"]
    assert fit["best_epoch"] > 0 and any(epoch["optimizer_steps"] for epoch in fit["history"])
    assert set(fit["train_sources"]).isdisjoint(fit["validation_sources"])
    assert learned["held_out_sha256"] == cold["held_out_sha256"] == previous["held_out_sha256"]
    assert not previous["rows"][0]["used_previous"]
    assert previous["rows"][1]["used_previous"]
    for run in (learned, cold, previous):
        for row in run["rows"]:
            assert row["status"] == "accepted"
            assert row["x"][0] == pytest.approx(row["expected_x"], abs=1e-5)
            assert row["gap"] <= 1e-6
    if method == "daqp":
        assert learned["calibration"]["threshold"] == 0.7
        assert set(learned["calibration"]["sources"]).isdisjoint(fit["train_sources"] + fit["validation_sources"])
        assert all(attempt["flags"][-1] == 5 for row in learned["rows"] for attempt in row["attempts"])
        boundary = {row["request"]: row["mask"] for row in learned["rows"]}
        assert not boundary[-1.0][2] and not boundary[1.0][0]
    else:
        assert len(fit["normalizer_sha256"]) == 64
        assert all(row["k0"] >= 0 and row["k5"] >= 0 for row in learned["rows"])
