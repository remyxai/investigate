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


# ─── review round 2: trust-boundary narrow corrections ─────────────────────


def test_refused_external_path_is_never_hashed_or_read(tmp_path, monkeypatch):
    """A rejected reference must not even be opened — for content OR for a
    digest. digest() uses Path.read_bytes, so the spy covers BOTH channels;
    the round-2 test spied only read_text and missed the hash read."""
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"metric": "m", "value": 42.0}\n')
    d = tmp_path / "b"
    d.mkdir()
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({
        "runner": "x", "observations": "../outside.jsonl",
    }))
    opened_text, opened_bytes = [], []
    real_text, real_bytes = Path.read_text, Path.read_bytes

    def spy_text(self, *a, **kw):
        opened_text.append(str(self))
        return real_text(self, *a, **kw)

    def spy_bytes(self, *a, **kw):
        opened_bytes.append(str(self))
        return real_bytes(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy_text)
    monkeypatch.setattr(Path, "read_bytes", spy_bytes)
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "invalid"' in text
    assert "escapes the evidence bundle" in text
    assert "42.0" not in text
    # the refused file's digest slot is empty (None), never a hash
    assert "source_sha256_16: None" in text
    import re as _re
    assert not _re.search(r'source_sha256_16: "[0-9a-f]{16}"', text)
    assert not any(p.endswith("outside.jsonl") for p in opened_text), opened_text
    assert not any(p.endswith("outside.jsonl") for p in opened_bytes), opened_bytes


def test_sibling_symlink_escape_is_refused(tmp_path, monkeypatch):
    """A symlink inside the bundle pointing outside must not be followed."""
    outside = tmp_path / "evil.jsonl"
    outside.write_text('{"metric": "m", "value": 7.0}\n')
    d = tmp_path / "b"
    d.mkdir()
    (d / "observations.jsonl").symlink_to(outside)
    evidence = d / "evidence.json"
    evidence.write_text(json.dumps({"runner": "x"}))
    opened = []
    real_read = Path.read_text

    def spy(self, *a, **kw):
        opened.append(str(self))
        return real_read(self, *a, **kw)

    opened_bytes = []
    real_bytes = Path.read_bytes

    def spy_bytes(self, *a, **kw):
        opened_bytes.append(str(self))
        return real_bytes(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy)
    monkeypatch.setattr(Path, "read_bytes", spy_bytes)
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "invalid"' in text
    assert "resolves outside the bundle" in text
    assert not any("evil.jsonl" in p for p in opened), opened
    assert not any("evil.jsonl" in p for p in opened_bytes), opened_bytes


def test_unusable_rows_marked_invalid_not_acquired(tmp_path):
    """A nonempty observations file whose rows carry no usable measurement
    must not read as acquired evidence."""
    evidence = _write_bundle(
        tmp_path, {"runner": "x"},
        [{"note": "some prose"}, {"other": 1}],
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    text = out.read_text()
    assert 'status: "invalid"' in text
    assert "no observation row carries a usable measurement" in text


def test_usable_rows_still_acquired(tmp_path):
    evidence = _write_bundle(
        tmp_path, {"runner": "x"},
        [{"note": "ignored extra key"}, {"metric": "m", "value": 1.0}],
    )
    out = emit_receipt(evidence, claims=["c"], scope={})
    assert 'status: "acquired"' in out.read_text()
