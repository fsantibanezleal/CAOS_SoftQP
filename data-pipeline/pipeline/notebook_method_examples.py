"""Small authored inputs for solver-comparison teaching exercises."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


def _isolated_sites():
    prefix = Path(sys.executable).parent.parent
    sites = [prefix / "Lib/site-packages", prefix / "lib/python3.12/site-packages"]
    valid = [site for site in sites if site.is_dir() and site.resolve().is_relative_to(prefix.resolve())]
    if len(valid) != 1 or not (prefix / "pyvenv.cfg").is_file():
        raise ValueError("Educational worker requires a dedicated CPython 3.12 virtual environment")
    return valid[0]


if __name__ == "__main__" and sys.flags.isolated and sys.flags.no_site:
    sys.path.append(str(_isolated_sites()))

import numpy as np  # noqa: E402 - admitted venv path is added before imports
from scipy import sparse  # noqa: E402 - admitted venv path is added before imports
from softqp.problem import Penalty, Problem  # noqa: E402 - admitted venv path is added before imports


def signed_row_example(target, lower, upper):
    """Minimize x²/2 - target*x subject to an exact hard interval."""
    return Problem(
        sparse.eye(1, format="csc"),
        np.array([-target], dtype=np.float64),
        sparse.eye(1, format="csc"),
        np.array([lower], dtype=np.float64),
        np.array([upper], dtype=np.float64),
        Penalty.uniform(1, linear=0.0, quadratic=0.0, soft=False),
    )


def shared_peak_example(target):
    """Two soft rows share one asymmetric peak, with a separate hard equality."""
    from softqp.peak import PeakGroup, PeakProblem

    return PeakProblem(
        sparse.eye(2, format="csc"),
        np.array([-target, -0.25]),
        sparse.csc_matrix([[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]),
        np.array([-0.5, -0.5, 0.5]),
        np.array([0.5, 0.5, 0.5]),
        (
            PeakGroup(
                rows=(0, 1), lower_scale=(1.0, 2.0), upper_scale=(2.0, 1.0),
                linear=0.25, quadratic=0.5,
            ),
        ),
    )


def elastic_dispatch_example(target, cap=0.5):
    """Two dispatches sum to one, with a linear-quadratic upper price on the first."""
    return Problem(
        sparse.eye(2, format="csc"),
        np.array([-target, 0.0]),
        sparse.csc_matrix([[1.0, 0.0], [1.0, 1.0]]),
        np.array([-np.inf, 1.0]),
        np.array([cap, 1.0]),
        Penalty(
            np.array([0.0, 0.0]), np.array([0.4, 0.0]),
            np.array([0.0, 0.0]), np.array([2.0, 0.0]), np.array([True, False]),
        ),
    )


_TRAIN = ((-1.7, -1.4, -0.6), (-0.3, 0.4, 1.4), (1.6, 1.9, 2.1))
_VALIDATION = ((-1.35, -0.4, 0.2), (0.65, 1.15, 1.75))
_CALIBRATION = ((-1.45, -0.5, 0.6), (0.85, 1.27, 1.88))
_HELD_OUT = {"nominal": (-1.6, -1.2, -0.1, 0.55, 1.33, 1.65),
             "shifted": (-3.2, -1.0, 0.35, 1.0, 2.7, 3.4)}
_MODES = ("cold", "previous", "learned")
_VERSIONS = {"softqp": "0.3.0", "numpy": "2.4.6", "scipy": "1.18.1", "osqp": "1.1.3",
             "daqp": "0.10.3", "clarabel": "0.11.1", "piqp": "0.6.4", "torch": "2.15.0+cpu",
             "torch-geometric": "2.8.1"}


def _json_bytes(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _dispatch_problem(request):
    return Problem(
        sparse.eye(2, format="csc"), np.array([-request, 0.0]),
        sparse.csc_matrix([[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]),
        np.array([-0.5, -0.5, 0.5]), np.array([0.75, 0.75, 0.5]),
        Penalty.uniform(3, linear=0.0, quadratic=0.0, soft=False),
    )


def _phase_samples(trajectories, phase, make_frame):
    from softqp.learning.training import SourceUnit, balance_sources

    return balance_sources([
        SourceUnit(f"{phase}-{index}", "synthetic-dispatch", 0, phase,
                   tuple(make_frame(request) for request in requests))
        for index, requests in enumerate(trajectories, 1)
    ], phase)


def _fit(method, prepare):
    from softqp.learning.fixed_point import L2WSHead, Normalizer
    from softqp.learning.graph import ActiveSetGNN, fit_classes
    from softqp.learning.parameters import load_weights, weight_bytes
    from softqp.learning.solvers import cold_labels
    from softqp.learning.training import HeadTrainer

    def fixed_frame(request):
        return prepare(request).fixed_point()

    def graph_frame(request):
        problem = prepare(request)
        labels, _ = cold_labels(problem, reference=problem.reference())
        return labels

    make_frame = fixed_frame if method == "osqp" else graph_frame
    train = _phase_samples(_TRAIN, "train", make_frame)
    validation = _phase_samples(_VALIDATION, "validation", make_frame)
    source = sha256(_json_bytes(["synthetic-dispatch-v1", method, _TRAIN, _VALIDATION])).hexdigest()

    if method == "osqp":
        normalizer = Normalizer.fit(train)
        model = L2WSHead(2, 3, 41001)
        def loss(model, frame):
            return frame.loss(model, normalizer)
    else:
        normalizer = None
        statistics = fit_classes(train)
        model = ActiveSetGNN(41001, statistics.positive_prior)
        def loss(model, frame):
            return frame.loss(model, statistics)

    trainer = HeadTrainer(model, train, validation, loss, source_sha256=source)
    for _ in range(14):
        if trainer.stopped:
            break
        trainer.advance()
    weights = sha256(trainer.best).hexdigest()
    if trainer.best_epoch < 1 or weights == sha256(trainer.initial).hexdigest():
        raise ValueError("Synthetic fixture selected no genuinely fitted checkpoint")
    load_weights(model, trainer.best, expected_sha256=weights)
    if sha256(weight_bytes(model)).hexdigest() != weights:
        raise ValueError("Synthetic checkpoint changed during numeric reload")
    model.eval()
    history = [{"epoch": row.epoch, "validation_loss": row.validation_objective,
                "optimizer_steps": row.optimizer_steps} for row in trainer.history]
    state = {"best_epoch": trainer.best_epoch, "weights_sha256": weights, "source_sha256": source,
             "initial_sha256": sha256(trainer.initial).hexdigest(), "history": history,
             "train_sources": [item.source_id for item, _ in train],
             "validation_sources": [item.source_id for item, _ in validation]}
    return model, normalizer, state


def _calibrate(model, prepare):
    import torch
    from softqp.learning.graph import Observation, calibrate
    from softqp.learning.solvers import cold_labels

    def observation(request):
        problem = prepare(request)
        frame, _ = cold_labels(problem, reference=problem.reference())
        with torch.no_grad():
            return Observation(model.probabilities(frame.graph), frame.labels, frame.graph.inequality_mask)

    sources = _phase_samples(_CALIBRATION, "calibration", observation)
    outcome = calibrate(sources)
    calibration_sha256 = sha256(_json_bytes(["synthetic-dispatch-v1", _CALIBRATION])).hexdigest()
    return outcome | {"sources": [source.source_id for source, _ in sources],
                      "calibration_sha256": calibration_sha256}


def _summarize(problem, reference, result, request, method, mode, previous, units):
    from softqp.learning.solvers import cold_labels
    from softqp.learning.parameters import cpu64

    metrics = result["metrics"] or {}
    gap = result["objective_gap"]
    expected = np.clip((request + 0.5) / 2, -0.25, 0.75)
    recovered_x, recovered_y = result["x"], result["y"]
    row = {"request": request, "status": result["status"], "native_flag": result["native_flag"],
           "iterations": result["iterations"], "used_previous": previous is not None,
           "x": recovered_x.tolist() if recovered_x is not None else None,
           "y": recovered_y.tolist() if recovered_y is not None else None,
           "expected_x": float(expected), "objective": metrics.get("objective"), "gap": gap,
           "stationarity": metrics.get("K"), "hard_violation": metrics.get("hard_violation")}
    if method == "osqp":
        # Convert the recorded physical lift start back to the canonical map before measuring K0/K5.
        dx, dr, sf = units
        prediction = cpu64(np.r_[result["initial_x"] / dx, result["initial_y"] * dr / sf])
        frame = problem.fixed_point()
        row["k0"] = float(frame.residual_loss(prediction, steps=0))
        row["k5"] = float(frame.residual_loss(prediction))
    else:
        lift = problem.one_sided()
        frame, cold = cold_labels(problem, reference=reference)
        row["canonical_sides"] = [[item.canonical_row, item.side] for item in lift.row_map]
        row["mask"] = frame.labels.mask[lift.q.size:].tolist()
        row["labels"] = frame.labels.target[lift.q.size:].tolist()
        row["label_raw_side_dual"] = [float(value) for value in cold["raw_side_dual"]]
        row["scores"] = result["scores"].tolist() if mode == "learned" else None
        row["attempts"] = [{"flags": list(item.flags), "native_flag": item.native_flag,
                            "removed_row": item.removed_row, "iterations": item.iterations}
                           for item in result["attempts"]]
    return row


def _execute_study(method, study, mode):
    from softqp.learning.solvers import (InferenceBinding, PreparedLearningProblem, previous_working_set,
                                         solve_daqp, solve_osqp)

    units = np.array([2.0, 2.0]), np.array([2.0, 2.0, 4.0]), 3.0

    def prepare(request):
        dx, dr, sf = units
        return PreparedLearningProblem(_dispatch_problem(request), variable_units=dx,
                                       row_units=dr, objective_unit=sf)

    fit_receipt, calibration = None, None
    if mode == "learned":
        model, normalizer, fit_receipt = _fit(method, prepare)
        if method == "daqp":
            calibration = _calibrate(model, prepare)
    rows, prior_problem, prior_result = [], None, None
    for request in _HELD_OUT[study]:
        problem = prepare(request)
        reference = problem.reference()
        previous, options = None, {}
        if mode == "previous" and prior_result and prior_result["status"] == "accepted":
            previous = ((prior_result["lifted_x"], prior_result["lifted_y"]) if method == "osqp"
                        else previous_working_set(prior_problem, prior_result, problem))
        if mode == "learned":
            binding = InferenceBinding(problem.transform_sha256, fit_receipt["weights_sha256"],
                                       normalizer_sha256=normalizer.numeric_sha256 if normalizer else None,
                                       threshold=calibration["threshold"] if calibration else None)
            options = {"model": model, "binding": binding}
            if normalizer is not None:
                options["normalizer"] = normalizer
                fit_receipt["normalizer_sha256"] = normalizer.numeric_sha256
        solver = solve_osqp if method == "osqp" else solve_daqp
        result = solver(problem, reference=reference, mode=mode, previous=previous, **options)
        rows.append(_summarize(problem, reference, result, request, method, mode, previous, units))
        prior_problem, prior_result = problem, result
    digest = sha256(_json_bytes(["synthetic-dispatch-v1", study, _HELD_OUT[study]])).hexdigest()
    return {"scope": "authored-synthetic-teaching", "method": method, "study": study, "mode": mode,
            "held_out_sha256": digest, "fit": fit_receipt, "calibration": calibration, "rows": rows}


def _validate_request(method, study, mode):
    if (type(method) is not str or type(study) is not str or type(mode) is not str
            or method not in ("osqp", "daqp") or study not in _HELD_OUT or mode not in _MODES):
        raise ValueError("Unknown bounded synthetic teaching exercise")


def run_initializer_lesson(method, *, study="nominal", mode="learned"):
    """Run one declared synthetic trajectory through the isolated educational CPU worker."""
    from .lesson_process import WorkerCleanupError, execute

    _validate_request(method, study, mode)
    python = Path(os.environ.get("SOFTQP_EDUCATIONAL_PYTHON", ""))
    scratch_root = Path(os.environ.get("CAOS_TEMP_ROOT", ""))
    worker = Path(__file__).resolve()
    checkout = worker.parents[2]
    if (not python.is_absolute() or not python.is_file() or python.resolve().is_relative_to(checkout)
            or python.parent.parent.name != ".venv-notebooks-current"):
        raise ValueError("Set SOFTQP_EDUCATIONAL_PYTHON to the separate .venv-notebooks-current executable")
    if (not scratch_root.is_absolute() or not scratch_root.is_dir()
            or scratch_root.resolve().is_relative_to(checkout)
            or scratch_root.resolve().is_relative_to(python.parent.parent.resolve())):
        raise ValueError("CAOS_TEMP_ROOT must name an external existing scratch directory")
    request = {"method": method, "study": study, "mode": mode}
    command = [str(python), "-I", "-S", "-B", str(worker)]
    names = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "COMSPEC", "PATHEXT")
    env = {name: os.environ[name] for name in names if name in os.environ}
    scratch = Path(tempfile.mkdtemp(prefix="softqp-educational-", dir=scratch_root))
    env.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch), OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    cleanup = True
    try:
        receipt = json.loads(execute(command, _json_bytes(request), scratch, env, timeout=120))
        if (receipt.get("scope") != "authored-synthetic-teaching" or receipt.get("versions") != _VERSIONS
                or any(receipt.get(key) != value for key, value in request.items())
                or [row["request"] for row in receipt["rows"]] != list(_HELD_OUT[study])):
            raise ValueError("Educational worker returned an inconsistent receipt")
        return receipt
    except WorkerCleanupError:
        cleanup = False
        raise
    finally:
        if cleanup:
            shutil.rmtree(scratch)


def _worker():
    from importlib.metadata import version
    import torch

    request = json.loads(sys.stdin.buffer.read(1024))
    _validate_request(**request)
    versions = {name: version(name) for name in _VERSIONS}
    if (sys.version_info[:2] != (3, 12) or versions != _VERSIONS or torch.version.cuda is not None):
        raise ValueError("Educational CPU package identity mismatch")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    receipt = _execute_study(**request) | {"versions": versions}
    sys.stdout.buffer.write(_json_bytes(receipt))


if __name__ == "__main__":
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        raise SystemExit("Use the isolated educational launcher")
    _worker()
