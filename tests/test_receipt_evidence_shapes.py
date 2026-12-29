"""Receipts accept controlled-comparison evidence shapes — and bind them.

remyx-validate bundles keep observations in a sibling ``observations.jsonl``
referenced (or omitted) by the evidence doc, and emit generic
``(metric, value)`` rows rather than eval-style keys. emit_receipt must read
both shapes, bind BOTH artifacts to the receipt, and never present missing,
malformed or empty evidence as successfully acquired.
"""
import hashlib
import json
from pathlib import Path

from investigate.receipts import emit_receipt, digest


def _write_bundle(tmp_path, doc, observation_lines, name="bundle"):
    d = tmp_path / name
    d.mkdir()
    (d / "evidence.json").write_text(json.dumps(doc))
    (d / "observations.jsonl").write_text("\n".join(
        json.dumps(o) for o in observation_lines) + "\n")
    return d / "evidence.json"


# ─── acquisition and provenance ────────────────────────────────────────────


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
    assert "count: 3" in text
    assert 'status: "acquired"' in text
    assert 'source: "observations.jsonl"' in text


def test_receipt_binds_both_artifacts_by_digest(tmp_path):
    """Modifying observations.jsonl must be detectable: the receipt carries
    the observations file's own digest, not just the evidence doc's."""
    evidence = _write_bundle(
        tmp_path, {"runner": "x"},
        [{"arm": "a", "seed": 0, "metric": "m", "value": 1.0}],
    )
    obs_path = evidence.parent / "observations.jsonl"
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    expected = hashlib.sha256(obs_path.read_bytes()).hexdigest()[:16]
    assert f'source_sha256_16: "{expected}"' in text
    # and a modified measurement file yields a different binding
    obs_path.write_text(json.dumps(
        {"arm": "a", "seed": 0, "metric": "m", "value": 999.0}) + "\n")
    out2 = emit_receipt(evidence, claims=["c"], scope={})
    expected2 = hashlib.sha256(obs_path.read_bytes()).hexdigest()[:16]
    assert expected2 != expected
    assert f'source_sha256_16: "{expected2}"' in out2.read_text()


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
    assert "count: 1" in text
    assert 'status: "acquired"' in text
    assert 'source: "inline"' in text
    assert "dev_accuracy: 0.9" in text


# ─── failure semantics: nothing failed reads as acquired ───────────────────


def test_missing_reference_preserves_pointer_and_reason(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({
        "runner": "x",
        "observations": "missing_file.jsonl",
    }))
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert "count: 0" in text
    assert 'status: "missing"' in text
    assert "source_path" in text            # the pointer survives
    assert "unreadable" in text             # so does the failure reason


def test_malformed_observations_is_invalid_not_acquired(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({"runner": "x"}))
    (d / "observations.jsonl").write_text(
        '{"metric": "m", "value": 1.0}\n{not json}\n'
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "invalid"' in text
    assert "line 2" in text                 # the parse failure is located
    assert "count: 1" in text               # valid rows still reported


def test_explicit_empty_does_not_fall_back_to_sibling(tmp_path):
    """An explicit empty observation list is a statement by the evidence —
    the sibling file must not be silently substituted for it."""
    evidence = _write_bundle(
        tmp_path, {"runner": "x", "observations": []},
        [{"arm": "a", "seed": 0, "metric": "m", "value": 1.0}],
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "empty"' in text
    assert "count: 0" in text
    assert "1.0" not in text                # sibling value never leaked in


def test_reference_outside_bundle_is_refused(tmp_path):
    outside = tmp_path / "secret_observations.jsonl"
    outside.write_text('{"metric": "m", "value": 42.0}\n')
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({
        "runner": "x",
        "observations": "../secret_observations.jsonl",
    }))
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "invalid"' in text
    assert "escapes the evidence bundle" in text
    assert "42.0" not in text               # nothing outside was read


def test_malformed_observations_field_type_is_invalid(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({"runner": "x", "observations": 12}))
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "invalid"' in text
    assert "unsupported type" in text


# ─── measurement identity: repeated readings are preserved ─────────────────


def test_repeated_measurements_are_never_overwritten(tmp_path):
    evidence = _write_bundle(
        tmp_path, {"runner": "x"},
        [
            {"arm": "baseline", "seed": 0, "metric": "max_delta", "value": 0.0},
            {"arm": "candidate", "seed": 0, "metric": "max_delta", "value": 0.51},
            {"arm": "candidate", "seed": 0, "metric": "max_delta", "value": 0.53},
        ],
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert "max_delta.baseline: 0.0" in text
    assert "max_delta.candidate: 0.51" in text
    assert "max_delta.candidate#2: 0.53" in text   # identity kept, not clobbered


def test_repeated_eval_style_seed_keeps_both(tmp_path):
    evidence = _write_bundle(
        tmp_path, {"runner": "x"},
        [
            {"seed": 7, "dev_accuracy": 0.9, "train_seconds": 10.0},
            {"seed": 7, "dev_accuracy": 0.95, "train_seconds": 12.0},
        ],
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert "dev_accuracy: 0.9" in text
    assert "dev_accuracy#2: 0.95" in text


# ─── placement: receipts never mutate checksummed bundles ──────────────────


def test_bundle_evidence_gets_sidecar_receipt_outside_bundle(tmp_path):
    d = tmp_path / "bundle"
    d.mkdir()
    (d / "checksums.json").write_text("{}")     # bundle-shaped (validate layout)
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({"runner": "x"}))
    out = emit_receipt(evidence, claims=["c"], scope={})
    assert out.parent == d.parent               # sibling of the bundle dir
    assert out.name == "bundle.receipt.yaml"
    assert not [p for p in d.iterdir() if p.name != "evidence.json"
                and p.name != "checksums.json"]  # bundle itself untouched
