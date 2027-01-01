"""Close evidence accounting across record kinds (the original gap).

A measurement-shaped investigation records evidence as observations and
receipts; a close that counted only ingested evidence files reported
"none" over a ledger full of grounded measurements (that run's close:24).
These tests pin the corrected contract: active observations and receipts
are counted; citations via evidence_refs distinguish what the conclusion
RESTS ON from what merely exists; inactive citations refuse; citing
removes the nothing-recorded warning for evidence-requiring dispositions.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from investigate import core as K
from investigate.core import InvestigateError


def DESIGN(question="Does caching cut p95 latency?"):
    return {
        "question": question,
        "alternatives": [
            {"name": "candidate", "description": "response cache"},
            {"name": "baseline", "description": "no cache"},
        ],
        "adversarial_baseline": {
            "name": "no cache",
            "description": "current serving path",
            "why_strongest": "simplest known-good configuration",
            "rejected_candidates": [
                {"name": "client cache", "why_rejected": "two layers at once"},
            ],
        },
        "critical_unknowns": ["p95 delta under production read mix"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read p95 from dashboards",
             "est_cost": "0"},
            {"fidelity": 1, "description": "load-test candidate vs baseline",
             "est_cost": "20"},
        ],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 2},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "enable cache",
             "condition": "p95 -20%"},
            {"label": "reject", "decision": "keep no cache",
             "condition": "no delta"},
            {"label": "inconclusive", "decision": "re-scope",
             "condition": "mixed"},
        ]},
    }


def _locked(tmp_path):
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    K.decide_submit(DESIGN(rec["question"]), actor="t", root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit({"_review_binding": rendered["review_binding"],
                        "verdict": "upheld", "reasoning": "ok"},
                       actor="t", root=rec["root"])
    K.decide_lock(root=rec["root"], actor="t")
    return rec


def _observe(root, value, prop="p95_delta_ms"):
    ex = K.record_external_execution(["python3", "bench.py"], actor="t",
                                     exit_code=0, root=root, rung=1)
    return K.record_observation(
        prop, value, "two-arm load test, n=1000", "locust+prometheus",
        provenance="tool_attested", root=root,
        intervention_ref=f"external_execution:{ex['entry']}")


def test_measurement_shaped_close_counts_observations_and_receipts(tmp_path):
    """The defect shape: no evidence FILES, several grounded observations and
    receipts — the basis must not read 'none', and must not collapse the
    distinction between cited and merely-present records."""
    rec = _locked(tmp_path)
    obs = _observe(rec["root"], 42.0)
    out = K.close("adopt", "measured", root=rec["root"])
    assert out["evidence_basis"] != "none"
    assert "1 active observation(s)" in out["evidence_basis"]
    assert out["evidence_basis"].startswith("0 cited records")
    # existence alone did not silence the nothing-recorded warning for a
    # confirmed disposition — only citation does
    assert out["evidence_warning"]

    # citing the observation is the explicit act of resting on it
    (tmp_path / "second").mkdir(parents=True, exist_ok=True)
    rec2 = _locked(tmp_path / "second")
    obs2 = _observe(rec2["root"], 42.0)
    out2 = K.close("adopt", "measured", root=rec2["root"],
                   evidence_refs=[f"observation:{obs2['entry']}"])
    assert out2["evidence_basis"].startswith("1 cited observation(s)")
    assert out2["evidence_warning"] is None
    saved = json.loads(_close_row(rec2["root"])["notes"])
    assert saved["cited_evidence"] == [f"observation:{obs2['entry']}"]
    assert saved["evidence_accounting"]["active_counts"]["observations"] == 1


def test_receipts_count_and_can_be_cited(tmp_path):
    rec = _locked(tmp_path)
    _observe(rec["root"], 7.5)
    # a receipt over a small evidence file, recorded as a ledger row the
    # way the CLI does it
    ev = Path(rec["root"]).parent / "measurement.json"
    ev.write_text(json.dumps({"p95_delta_ms": 7.5, "n": 1000}))
    from investigate.receipts import emit_receipt
    from investigate.ledger import Ledger
    out_path = emit_receipt(ev, ["measurement grounded"],
                            scope={"n": 1000}, rung=1,
                            execution_ref="external_execution:1")
    led = Ledger(Path(rec["root"]))
    try:
        eid = led.entry_add("receipt", 0.0, notes=json.dumps(
            {"path": str(out_path), "claims": ["measurement grounded"],
             "scope": {"n": 1000}, "rung": 1}))
    finally:
        led.close()
    out = K.close("inconclusive", "mixed", root=rec["root"],
                  evidence_refs=[f"receipt:{eid}"])
    assert "1 cited receipt(s)" in out["evidence_basis"]
    assert out["evidence_warning"] is None


def test_citing_inactive_or_nonexistent_records_refuses(tmp_path):
    rec = _locked(tmp_path)
    obs = _observe(rec["root"], 1.0)
    K.void_observation(obs["entry"], "instrument miscalibrated",
                       root=rec["root"])
    with pytest.raises(InvestigateError) as exc:
        K.close("adopt", "rests on a voided record", root=rec["root"],
                evidence_refs=[f"observation:{obs['entry']}"])
    assert "voided" in str(exc.value)
    with pytest.raises(InvestigateError):
        K.close("adopt", "rests on nothing", root=rec["root"],
                evidence_refs=["observation:99"])
    with pytest.raises(InvestigateError):
        K.close("adopt", "bad kind", root=rec["root"],
                evidence_refs=["dragon:1"])


def test_cited_set_participates_in_close_identity(tmp_path):
    """The same outcome with different citations is a different close, not
    an idempotent retry."""
    rec = _locked(tmp_path)
    o1 = _observe(rec["root"], 1.0)
    K.close("adopt", "measured", root=rec["root"],
            evidence_refs=[f"observation:{o1['entry']}"])
    o2 = _observe(rec["root"], 2.0)
    with pytest.raises(InvestigateError) as exc:
        K.close("adopt", "measured", root=rec["root"],
                evidence_refs=[f"observation:{o2['entry']}"])
    assert "already closed" in str(exc.value)
    # the identical retry (same cited set) is idempotent
    again = K.close("adopt", "measured", root=rec["root"],
                    evidence_refs=[f"observation:{o1['entry']}"])
    assert again.get("idempotent_retry") is True


def test_cited_records_retain_binding_validity_applicability(tmp_path):
    """Citation names the records a conclusion rests on; it does not
    establish that they satisfy the registered evidentiary requirements.
    The close therefore carries each cited record's design binding,
    validity and applicability metadata WITH the citation — retained from
    the underlying records, and rendered as explicit nulls where a record
    legitimately lacks a field, so a reviewer sees the gap instead of
    inferring it from silence."""
    rec = _locked(tmp_path)
    led_root = Path(rec["root"])
    # an execution explicitly bound to the committed design
    from investigate.ledger import Ledger
    led = Ledger(led_root)
    try:
        pr = led.prereg_latest()
        design_ref = f"preregistration:{pr['id']}"
    finally:
        led.close()
    ex = K.record_external_execution(["python3", "bench.py"], actor="t",
                                     exit_code=0, root=led_root, rung=1,
                                     governing_design=design_ref)
    obs = K.record_observation(
        "p95_delta_ms", 42.0, "two-arm load test, n=1000",
        "locust+prometheus", provenance="tool_attested", root=led_root,
        intervention_ref=f"external_execution:{ex['entry']}")
    # a CLI-shaped receipt row carrying binding + validity metadata
    ev = led_root.parent / "measurement.json"
    ev.write_text(json.dumps({"p95_delta_ms": 42.0, "n": 1000}))
    from investigate.receipts import emit_receipt
    out_path = emit_receipt(ev, ["measurement grounded"],
                            scope={"n": 1000}, rung=1,
                            execution_ref=f"external_execution:{ex['entry']}")
    led = Ledger(led_root)
    try:
        rid = led.entry_add("receipt", 0.0, notes=json.dumps(
            {"path": str(out_path), "claims": ["measurement grounded"],
             "ladder_rung": 1, "governing_design": design_ref,
             "validity_conditions": ["holds at the measured load"],
             "revalidation_guidance": ["on config change"],
             "execution_ref": f"external_execution:{ex['entry']}"}))
    finally:
        led.close()
    # a hand-written receipt row WITHOUT binding or validity: explicit
    # nulls, not a refusal and not silent omission
    led = Ledger(led_root)
    try:
        bare = led.entry_add("receipt", 0.0, notes=json.dumps(
            {"path": str(out_path), "claims": ["imported legacy row"]}))
    finally:
        led.close()

    out = K.close("adopt", "measured", root=led_root,
                  evidence_refs=[f"observation:{obs['entry']}",
                                 f"receipt:{rid}", f"receipt:{bare}"])
    saved = json.loads(_close_row(led_root)["notes"])
    acct = saved["evidence_accounting"]
    details = {d["ref"]: d for d in acct["cited_detail"]}
    assert len(details) == 3
    od = details[f"observation:{obs['entry']}"]
    assert od["applicability_conditions"] == "two-arm load test, n=1000"
    assert od["instrument"] == "locust+prometheus"
    assert od["provenance"] == "tool_attested"
    # binding resolved through the producing execution, not asserted
    assert od["design_binding"] == design_ref
    rd = details[f"receipt:{rid}"]
    assert rd["design_binding"] == design_ref
    assert rd["validity_conditions"] == ["holds at the measured load"]
    assert rd["revalidation_guidance"] == ["on config change"]
    assert rd["execution_ref"] == f"external_execution:{ex['entry']}"
    bd = details[f"receipt:{bare}"]
    assert bd["design_binding"] is None  # visible gap, not a silent blank
    assert bd["validity_conditions"] is None
    # and the accounting survives to the close's return value too
    assert out["evidence_basis"].startswith("1 cited observation(s)")


def _close_row(root):
    from investigate.ledger import Ledger
    led = Ledger(Path(root))
    try:
        return next(e for e in led.entries() if e["kind"] == "close")
    finally:
        led.close()
