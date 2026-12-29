"""Receipts accept controlled-comparison evidence shapes.

remyx-validate bundles keep observations in a sibling ``observations.jsonl``
referenced (or omitted) by the evidence doc, and emit generic
``(metric, value)`` rows rather than eval-style keys. emit_receipt must
read both shapes without presenting a fabricated count.
"""
import json
from pathlib import Path

from investigate.receipts import emit_receipt


def _write_bundle(tmp_path, doc, observation_lines):
    d = tmp_path / "bundle"
    d.mkdir()
    (d / "evidence.json").write_text(json.dumps(doc))
    (d / "observations.jsonl").write_text("\n".join(
        json.dumps(o) for o in observation_lines) + "\n")
    return d / "evidence.json"


def test_sibling_observations_jsonl_is_loaded(tmp_path):
    evidence = _write_bundle(
        tmp_path,
        {"runner": "remyx-validate", "verdict": "PASS"},   # no inline observations
        [
            {"arm": "baseline", "seed": 0, "metric": "max_delta", "value": 0.0},
            {"arm": "candidate", "seed": 0, "metric": "max_delta", "value": 0.51},
            {"arm": "baseline", "seed": 0, "metric": "n_params_reference", "value": 74},
        ],
    )
    out = emit_receipt(evidence, claims=["parity holds"], scope={"k": "v"})
    text = out.read_text()
    assert 'count: 3' in text
    assert 'source: "observations.jsonl"' in text


def test_generic_metric_value_rows_per_arm_no_silent_overwrite(tmp_path):
    evidence = _write_bundle(
        tmp_path, {"runner": "x"},
        [
            {"arm": "baseline", "seed": 0, "metric": "max_delta", "value": 0.0},
            {"arm": "candidate", "seed": 0, "metric": "max_delta", "value": 0.51},
        ],
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    # both arms' readings survive; the second is suffixed, not overwritten
    assert 'max_delta: 0.0' in text
    assert 'max_delta.candidate: 0.51' in text


def test_inline_observations_still_supported(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({
        "runner": "x",
        "observations": [{"seed": 7, "dev_accuracy": 0.9}],
    }))
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'count: 1' in text
    assert 'source: "inline"' in text
    assert 'dev_accuracy: 0.9' in text


def test_unresolvable_reference_reports_zero_never_fabricates(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({
        "runner": "x",
        "observations": "missing_file.jsonl",
    }))
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'count: 0' in text
