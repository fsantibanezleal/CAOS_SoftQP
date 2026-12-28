"""Cross-admission stream proofs never replace fresh bytes or validator checks."""
from contextlib import contextmanager
import os
from types import SimpleNamespace

import pytest
from jsonschema.exceptions import ValidationError
from pipeline.learned_comparison import contracts as c, generation_validation_cache as cache
from pipeline.learned_comparison import generator as g, stream_inputs as stream
from pipeline.learned_comparison.generation_storage_windows import GenerationBudget3

pytestmark = pytest.mark.skipif(os.name != "nt", reason="actual Windows generation custody")


@contextmanager
def owned(tmp_path):
    root = tmp_path / "owned"
    root.mkdir()
    with GenerationBudget3([root], output=root, protected=[]).scope():
        yield cache.active()


def validate(raw, doc):
    with c._admission(None, fresh=True):
        c._validator(raw).validate_stream(doc)


def test_stream_schema_proof_survives_only_fresh_bound_admissions(tmp_path):
    raw = c.canonical_bytes({"type": "object", "properties": {"n": {"type": "integer"}}})
    other = c.canonical_bytes({"type": "object", "required": ["absent"]})
    with owned(tmp_path) as current:
        validate(raw, {"n": 1})
        hits = current.stats["hit"]
        validate(raw, {"n": 1})
        assert current.stats["hit"] > hits
        with pytest.raises(ValidationError):
            validate(other, {"n": 1})
        with pytest.raises(ValidationError):
            validate(raw, {"n": "bad"})
        assert current.retained_bytes <= current.max_bytes
    assert current.closed and current.retained_bytes == 0


def test_stream_schema_compiled_validator_mutation_refuses_cached_proof(tmp_path):
    raw = c.canonical_bytes({"type": "object", "properties": {"n": {"type": "integer"}}})
    def reject(validator, value, instance, schema):
        yield ValidationError("injected rejection")
    base = c._validator_original(raw)
    previous = list(base._validators)
    try:
        with owned(tmp_path):
            validate(raw, {"n": 1})
            base._validators.append((reject, "extra", True))
            with pytest.raises(ValidationError, match="injected rejection"):
                validate(raw, {"n": 1})
    finally:
        base._validators[:] = previous


def test_stream_format_callback_mutation_refuses_cached_proof(tmp_path):
    raw = c.canonical_bytes({"type": "object", "properties": {
        "n": {"type": "number", "format": "lossless-float64"}
    }})
    original = c.lossless_float64_number
    try:
        with owned(tmp_path):
            validate(raw, {"n": 1})
            c.lossless_float64_number = lambda value: False
            with pytest.raises(ValidationError):
                validate(raw, {"n": 1})
    finally:
        c.lossless_float64_number = original


def test_stream_format_checker_instance_override_refuses_cached_proof(tmp_path):
    raw = c.canonical_bytes({"type": "object", "properties": {
        "n": {"type": "number", "format": "lossless-float64"}
    }})
    def refuse(value, format):
        raise ValueError("changed format checker")
    try:
        with owned(tmp_path):
            validate(raw, {"n": 1})
            c._formats.check = refuse
            with pytest.raises(ValueError, match="changed format checker"):
                validate(raw, {"n": 1})
    finally:
        del c._formats.check


def test_curvature_pivot_binding_is_rechecked_across_segments(tmp_path):
    original = c._exact_pivot_text
    try:
        with owned(tmp_path) as current:
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                assert c.exact_curvature([[2]]) == (1, ["2"])
            hits = current.stats["hit"]
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                assert c.exact_curvature([[2]]) == (1, ["2"])
            assert current.stats["hit"] > hits
            c._exact_pivot_text = lambda pivot: "changed"
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                assert c.exact_curvature([[2]]) == (1, ["changed"])
    finally:
        c._exact_pivot_text = original


def test_stream_transform_proof_is_detached_and_binding_checked(tmp_path):
    unit = g.generate_fixture_unit(g.SourceSlot("N01", 0, "train", 0))
    original = unit.problem(0)["original"]
    dense = c.dense
    try:
        with owned(tmp_path) as current:
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                expected = c.canonical_transform(original)
            hits = current.stats["hit"]
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                actual = c.canonical_transform(original)
                assert actual == expected
                actual["q"][0] = 12345
                assert c.canonical_transform(original) == expected
            assert current.stats["hit"] > hits
            def reject(value):
                raise c.ContractError("changed dense dependency")
            c.dense = reject
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                with pytest.raises(c.ContractError, match="changed dense dependency"):
                    c.canonical_transform(original)
    finally:
        c.dense = dense


def test_stream_graph_coordinates_are_detached_and_binding_checked(tmp_path):
    unit = g.generate_fixture_unit(g.SourceSlot("N01", 0, "train", 0))
    transform = unit.problem(0)["transform"]
    original = c.dense
    try:
        with owned(tmp_path) as current:
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                expected = c.graph_coordinates(transform)
            hits = current.stats["hit"]
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                actual = c.graph_coordinates(transform)
                assert actual == expected
                import json
                assert json.dumps(actual) == json.dumps(expected)
                actual[0]["node_kind"].clear()
                assert c.graph_coordinates(transform) == expected
            assert current.stats["hit"] > hits
            def reject(value):
                raise c.ContractError("changed graph dependency")
            c.dense = reject
            with c._admission(None, fresh=True), cache.stream_graph_scope():
                with pytest.raises(c.ContractError, match="changed graph dependency"):
                    c.graph_coordinates(transform)
    finally:
        c.dense = original


def test_transform_malformed_unused_field_falls_back(tmp_path):
    unit = g.generate_fixture_unit(g.SourceSlot("N01", 0, "train", 0))
    original = unit.problem(0)["original"]
    expected = c.canonical_transform(original)
    with owned(tmp_path), c._admission(None, fresh=True), cache.stream_graph_scope():
        assert c.canonical_transform({**original, "unused": float("nan")}) == expected


def test_stream_source_proof_binds_exact_payload_and_context(tmp_path):
    unit = g.generate_fixture_unit(g.SourceSlot("N01", 0, "train", 0))
    payload = c.strict_loads(c.canonical_bytes(stream.factor_source(unit.problem(0))))
    context = SimpleNamespace(generator_sha256=g.generator_sha256())
    def check(value, ctx):
        with c._admission(None, fresh=True):
            stream._source(value, ctx)
    with owned(tmp_path) as current:
        check(payload, context)
        # Source proof dependencies are deliberately recomputed across admissions.
        check(payload, context)
        original = c.rational
        def refuse(value):
            raise c.ContractError("changed rational dependency")
        try:
            c.rational = refuse
            with pytest.raises(c.ContractError, match="changed rational dependency"):
                check(payload, context)
        finally:
            c.rational = original
        with pytest.raises(c.ContractError):
            check(payload, SimpleNamespace(generator_sha256="0" * 64))
        bad = c.strict_loads(c.canonical_bytes(payload))
        bad["generator_sha256"] = "0" * 64
        with pytest.raises(c.ContractError):
            check(bad, context)
    assert current.closed
