"""Product adoption controls for the shared executive schema and writing guard."""

from test_spec_guards import example_data, view_run


def test_adversarial_missing_schema_field_is_not_accepted(tmp_path):
    data = example_data()
    del data["context"]
    result = view_run(tmp_path, data)
    assert result.returncode == 1 and "context" in result.stdout, result.stdout


def test_adversarial_missing_installed_executive_schema_is_not_accepted(tmp_path):
    result = view_run(tmp_path, schema=False)
    assert result.returncode == 1 and "executive.schema.json" in result.stdout and "npm ci" in result.stdout


def test_adversarial_unknown_causal_weight_needs_both_evidence_notes(tmp_path):
    data = example_data()
    cause = data["pain"]["causes"][0]
    cause["weight"] = None
    cause["weight_note"] = {
        "en": "No causal share has been measured for this source population.",
        "es": "Unknown",
    }
    result = view_run(tmp_path, data)
    assert result.returncode == 1 and "weight_note" in result.stdout, result.stdout
