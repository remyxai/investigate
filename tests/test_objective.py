"""Objective slice tests — the five distinctions the module exists to
preserve:

1. the objective is one workspace-scope artifact shared by investigations;
2. objective revision is distinct from advancement of the preferred
   baseline (the objective stays put while the baseline walks A→B→C);
3. availability, consultation, application and demonstrated impact of
   prior evidence are separate events;
4. opportunity selection is a recorded decision, distinct from dispatch;
5. missing or incomparable evidence is explicitly unknown, never negative.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from investigate import objective as OBJ


SPEC = {
    "objective_id": "obj-test",
    "system_scope": "the investigate package under test",
    "metrics": [
        {"id": "time_to_verified", "unit": "minutes", "direction": "decrease"},
        {"id": "reuse_rate", "unit": "ratio", "direction": "increase",
         "guardrail": "must not regress evidence integrity"},
    ],
    "hard_guardrails": ["evidence integrity must not regress"],
    "baseline": {"config": "config-A", "evidence_refs": ["seed"]},
    "owner": "test",
    "validity_conditions": "workspace under test",
    "constraints": ["local execution only"],
}


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "objective.json").unlink(missing_ok=True)
    return tmp_path


def _decide_doc(question="objective-bound question?"):
    return {
        "question": question,
        "alternatives": [{"name": "a", "description": "d"},
                         {"name": "b", "description": "i"}],
        "adversarial_baseline": {
            "name": "b", "description": "i", "why_strongest": "tuned",
            "rejected_candidates": [{"name": "w", "why_rejected": "weak"}]},
        "critical_unknowns": ["u"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read", "est_cost": "5m"},
            {"fidelity": 1, "description": "probe", "est_cost": "15m"}],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 1},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "a"},
            {"label": "reject", "decision": "b"},
            {"label": "inconclusive", "decision": "route"}]},
    }


def _run_investigation(workspace, inv_name, objective_ref=None):
    inv = workspace / inv_name
    inv.mkdir()
    r = subprocess.run([sys.executable, "-m", "investigate.cli", "init",
                        "question?"], cwd=inv, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    doc_path = inv / "p.json"
    doc_path.write_text(json.dumps(_decide_doc()))
    argv = [sys.executable, "-m", "investigate.cli", "decide", "--submit",
            str(doc_path)]
    if objective_ref:
        argv += ["--objective", objective_ref]
    r = subprocess.run(argv, cwd=inv, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ── distinction 1: workspace scope ────────────────────────────────────────


def test_objective_found_from_nested_investigation(workspace):
    OBJ.create_objective(workspace, SPEC)
    inv = workspace / "deep" / "nested" / "inv"
    inv.mkdir(parents=True)
    found = OBJ.find_objective(inv)
    assert found == workspace / "objective.json"
    # and the binding resolves from inside the investigation
    binding = OBJ.binding_for(inv, "obj-test@1")
    assert binding["version"] == 1
    assert binding["digest"] == OBJ.digest_of(
        json.loads(found.read_text()))


def test_binding_refuses_without_objective(tmp_path):
    with pytest.raises(OBJ.ObjectiveError, match="must exist before"):
        OBJ.binding_for(tmp_path, "obj-test@1")


# ── distinction 2: revision != baseline advancement ───────────────────────


def test_baseline_advances_without_touching_the_objective(workspace):
    obj = OBJ.create_objective(workspace, SPEC)
    d1 = OBJ.digest_of(obj)
    OBJ.advance_baseline(workspace, "config-B", ["obs:1"], "inv-1",
                         "first advancement")
    OBJ.advance_baseline(workspace, "config-C", ["obs:2"], "inv-2",
                         "second advancement")
    on_disk = json.loads((workspace / "objective.json").read_text())
    assert OBJ.digest_of(on_disk) == d1, "baseline advancement mutated the objective"
    assert on_disk["version"] == 1
    history = OBJ.baseline_history(workspace)
    assert [h["config"] for h in history] == ["config-B", "config-C"]
    assert OBJ.current_baseline(workspace)["config"] == "config-C"


def test_revision_supersedes_and_flags_reassessment(workspace):
    OBJ.create_objective(workspace, SPEC)
    revised = OBJ.revise_objective(
        workspace, {"metrics": [
            {"id": "time_to_verified", "unit": "minutes",
             "direction": "decrease"},
            {"id": "reuse_rate", "unit": "ratio", "direction": "increase"},
        ]}, "drop the guardrail annotation")
    assert revised["version"] == 2
    assert revised["supersedes"]["version"] == 1
    assert revised["triggers_reassessment"] is True
    # editorial-only revision does not demand reassessment
    editorial = OBJ.revise_objective(
        workspace, {"owner": "someone-else"}, "ownership handoff")
    assert editorial["triggers_reassessment"] is False
    assert editorial["version"] == 3


def test_stale_version_binding_refuses(workspace):
    OBJ.create_objective(workspace, SPEC)
    OBJ.revise_objective(workspace, {"owner": "new"}, "handoff")
    with pytest.raises(OBJ.ObjectiveError, match="re-bind deliberately"):
        OBJ.binding_for(workspace, "obj-test@1")


def test_tampered_objective_refuses_everywhere(workspace):
    OBJ.create_objective(workspace, SPEC)
    p = workspace / "objective.json"
    doc = json.loads(p.read_text())
    doc["hard_guardrails"] = ["nothing matters"]  # edit outside the workflow
    p.write_text(json.dumps(doc))
    with pytest.raises(OBJ.ObjectiveError, match="edited outside"):
        OBJ.load_objective(p)
    with pytest.raises(OBJ.ObjectiveError, match="edited outside"):
        OBJ.binding_for(workspace, "obj-test@1")
    with pytest.raises(OBJ.ObjectiveError, match="edited outside"):
        OBJ.advance_baseline(workspace, "config-B", [], "inv-1")


# ── distinction 3: availability / consultation / application / impact ─────


def test_report_separates_availability_consultation_application(workspace):
    OBJ.create_objective(workspace, SPEC)
    inv1 = _run_investigation(workspace, "inv-1", "obj-test@1")
    inv2 = _run_investigation(workspace, "inv-2", "obj-test@1")
    report = OBJ.objective_report(workspace)
    assert len(report["decisions"]) == 2
    # nothing applied yet: availability is not application
    assert report["knowledge_reuse"]["available_prior_findings"] == []
    assert report["knowledge_reuse"]["applied"] == []
    assert report["knowledge_reuse"]["consulted"] == []

    # a claim becomes AVAILABLE in inv-1's ledger
    db = inv1 and (workspace / "inv-1" / ".investigate" / "ledger.db")
    import sqlite3
    conn = sqlite3.connect(db)
    conn.execute(
        "insert into entries (decision, arm, kind, value, notes, created_at) "
        "values (0, '', 'knowledge_claim', 0, ?, '2026-01-01T00:00:00Z')",
        (json.dumps({"version": "1",
                     "statement": "config-A degrades under load",
                     "knowledge_type": "scoped_finding",
                     "source_refs": ["observation:1"]}),))
    conn.commit()
    conn.close()

    # inv-2 CONSULTS it by naming the ref in an amended prereg
    doc = _decide_doc("uses knowledge_claim:1 explicitly")
    doc["critical_unknowns"] = ["knowledge_claim:1"]
    (workspace / "inv-2" / "p2.json").write_text(json.dumps(doc))
    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "decide", "--submit",
         "p2.json", "--objective", "obj-test@1"],
        cwd=workspace / "inv-2", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

    # inv-2 APPLIES it with an explicit application record
    conn = sqlite3.connect(workspace / "inv-2" / ".investigate" / "ledger.db")
    conn.execute(
        "insert into entries (decision, arm, kind, value, notes, created_at) "
        "values (0, '', 'knowledge_application', 0, ?, '2026-01-02T00:00:00Z')",
        (json.dumps({"claim_ref": "knowledge_claim:1",
                     "claim_version": "1",
                     "target_decision": "adopt-b",
                     "applicability_assessment": "applicable",
                     "action_influenced": "chose to test under load",
                     "revalidation_required": False}),))
    conn.commit()
    conn.close()

    report = OBJ.objective_report(workspace)
    kr = report["knowledge_reuse"]
    assert len(kr["available_prior_findings"]) == 1
    assert kr["consulted"] and kr["consulted"][0]["claim_ref"] == "knowledge_claim:1"
    assert kr["applied"] and kr["applied"][0]["claim_ref"] == "knowledge_claim:1"
    assert kr["impact"][0]["action_influenced"] == "chose to test under load"
    # four lists, four distinct events — counts need not agree
    assert len({len(kr["available_prior_findings"]), len(kr["consulted"]),
                len(kr["applied"]), len(kr["impact"])}) >= 2


# ── distinction 4: selection != dispatch ─────────────────────────────────


def test_opportunity_selection_is_recorded_not_dispatched(workspace):
    OBJ.create_objective(workspace, SPEC)
    o = OBJ.add_opportunity(workspace, "faster probe via caching",
                            "probe latency unchanged with cache disabled",
                            "30m")
    assert o["status"] == "proposed"
    assert o["expected_benefit"] == "unknown"
    sel = OBJ.set_opportunity_status(workspace, "opp-1", "selected",
                                     "cheapest discriminator first")
    assert sel["status"] == "selected"
    # selecting changed the register only: no dispatch, execution or
    # agent run is implied or recorded by selection
    report = OBJ.objective_report(workspace)
    assert report["opportunities"][0]["status"] == "selected"
    # unselected opportunities surface as unknown, not as negatives
    assert report["unknowns"]["statement"].startswith("unknown is not negative")


# ── distinction 5: missing evidence is unknown, never negative ───────────


def test_unadopted_and_unobserved_decisions_report_unknown(workspace):
    OBJ.create_objective(workspace, SPEC)
    _run_investigation(workspace, "inv-1", "obj-test@1")
    report = OBJ.objective_report(workspace)
    d = report["decisions"][0]
    assert d["verdict"] == "open"
    assert d["actual_adoption"] is None
    assert d["observed_outcome"]["status"] == "unknown"
    assert "not negative" in d["observed_outcome"]["note"]


def test_report_distinguishes_recommended_from_adopted_from_observed(
        workspace):
    OBJ.create_objective(workspace, SPEC)
    _run_investigation(workspace, "inv-1", "obj-test@1")
    import sqlite3
    conn = sqlite3.connect(workspace / "inv-1" / ".investigate" / "ledger.db")
    conn.execute(
        "insert into entries (decision, arm, kind, value, notes, created_at) "
        "values (0, '', 'close', 0, ?, '2026-01-01T00:00:00Z')",
        (json.dumps({"outcome": "adopt",
                     "decision": "a",
                     "investigation_id": "inv-1",
                     "rationale": "probe favored a"}),))
    conn.commit()
    conn.close()
    OBJ.advance_baseline(workspace, "config-B", ["close:1"], "inv-1")
    # an observation AFTER adoption is outcome evidence; its absence
    # would have been reported as unknown
    conn = sqlite3.connect(workspace / "inv-1" / ".investigate" / "ledger.db")
    conn.execute(
        "insert into entries (decision, arm, kind, value, notes, created_at) "
        "values (0, '', 'observation', 0, ?, '2027-06-01T00:00:00Z')",
        (json.dumps({"note": "post-adoption check"}),))
    conn.commit()
    conn.close()
    report = OBJ.objective_report(workspace)
    d = report["decisions"][0]
    assert d["recommended"]["decision"] == "a"
    assert d["actual_adoption"]["config"] == "config-B"
    assert d["observed_outcome"]["status"] == "observed"
    assert d["observed_outcome"]["observations"] == ["observation:2"]
    # no ranking keys anywhere in the report — incomparables are listed
    def _keys(node):
        if isinstance(node, dict):
            for k, v in node.items():
                yield k
                yield from _keys(v)
        elif isinstance(node, list):
            for v in node:
                yield from _keys(v)
    assert not [k for k in _keys(report) if "rank" in k or "score" in k]
    assert report["comparability"].startswith(
        "incomparable measurements are listed")


# ── end-to-end through the CLI ───────────────────────────────────────────


def test_cli_round_trip(workspace):
    spec = dict(SPEC)
    (workspace / "spec.json").write_text(json.dumps(spec))
    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "objective", "create",
         "--spec", "spec.json"], cwd=workspace, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    obj = json.loads(r.stdout)
    assert obj["version"] == 1 and obj["digest"]

    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "objective", "report"],
        cwd=workspace, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    report = json.loads(r.stdout)
    assert report["objective"]["objective_id"] == "obj-test"

    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "objective",
         "advance-baseline", "--config", "config-B",
         "--decision", "inv-1", "--evidence", "obs:1"],
        cwd=workspace, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "objective", "opportunity",
         "--hypothesis", "h", "--discriminator", "d", "--est-cost", "5m"],
        cwd=workspace, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "objective", "opportunity",
         "--set-status", "selected", "--opportunity-id", "opp-1",
         "--rationale", "cheap"],
        cwd=workspace, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["status"] == "selected"


def test_binding_rides_the_prereg_and_is_digested(workspace):
    OBJ.create_objective(workspace, SPEC)
    out = _run_investigation(workspace, "inv-1", "obj-test@1")
    assert out["objective_binding"]["objective_id"] == "obj-test"
    import sqlite3
    conn = sqlite3.connect(workspace / "inv-1" / ".investigate" / "ledger.db")
    conn.row_factory = sqlite3.Row
    doc = json.loads(conn.execute("select doc from prereg").fetchone()["doc"])
    conn.close()
    assert doc["_objective_binding"]["version"] == 1
    assert doc["_objective_binding"]["digest"] == OBJ.digest_of(
        json.loads((workspace / "objective.json").read_text()))


def test_stale_binding_is_a_clean_refusal_not_a_traceback(workspace):
    """Objective refusals must surface as CLI errors with exit codes —
    an uncaught exception escaping main() is a defect of its own."""
    OBJ.create_objective(workspace, SPEC)
    inv = workspace / "inv-1"
    inv.mkdir()
    subprocess.run([sys.executable, "-m", "investigate.cli", "init", "q?"],
                   cwd=inv, capture_output=True, text=True, check=True)
    p = inv / "p.json"
    p.write_text(json.dumps(_decide_doc()))
    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", "decide", "--submit",
         "p.json", "--objective", "obj-test@7"],
        cwd=inv, capture_output=True, text=True)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "re-bind deliberately" in r.stderr
    assert "Traceback" not in r.stderr
