"""Gate + import tests: execution conditions are authoritative investigation
state (dispatch refuses while open) and bundles reconstruct into working
investigations."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


def run(*argv, cwd):
    return subprocess.run([sys.executable, "-m", "investigate.cli", *argv],
                          cwd=str(cwd), capture_output=True, text=True)


@pytest.fixture()
def investigation(tmp_path):
    """A locked, challenge-upheld investigation ready to execute."""
    run("init", "Should we ship X?", cwd=tmp_path)
    prereg = {
        "question": "Should we ship X?",
        "alternatives": [{"name": "ship", "description": "d"},
                         {"name": "hold", "description": "d"}],
        "adversarial_baseline": {
            "name": "configured incumbent",
            "description": "the incumbent, properly tuned",
            "why_strongest": "already tuned",
            "rejected_candidates": [{"name": "naive", "why_rejected": "weaker"}]},
        "critical_unknowns": ["u"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read the code", "est_cost": "5m"},
            {"fidelity": 1, "description": "probe", "est_cost": "10m"}],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 1},
        "stopping_rule": {
            "outcomes": [
                {"label": "adopt", "decision": "ship it"},
                {"label": "reject", "decision": "hold"},
                {"label": "inconclusive", "decision": "route to owner"}]},
    }
    (tmp_path / "prereg.json").write_text(json.dumps(prereg))
    assert run("decide", "--submit", "prereg.json", cwd=tmp_path).returncode == 0
    chal = {"composition_question": "q?", "strongest_alternative": "same",
            "reasoning": "nothing simpler wins", "verdict": "upheld"}
    (tmp_path / "chal.json").write_text(json.dumps(chal))
    assert run("challenge", "--submit", "chal.json", cwd=tmp_path).returncode == 0
    assert run("decide", "--lock", cwd=tmp_path).returncode == 0
    return tmp_path


class TestGate:
    def test_open_condition_refuses_dispatch(self, investigation):
        r = run("gate", "--add", "apply erratum E2 before execution",
                "--source", "challenge:1", cwd=investigation)
        assert r.returncode == 0
        # dry-run dispatch is the cheapest refused path
        d = run("dispatch", "--arm", "none", "--dry-run", cwd=investigation)
        assert d.returncode == 3
        assert "open gate condition" in d.stderr

    def test_resolved_condition_allows_dispatch(self, investigation):
        run("gate", "--add", "apply erratum E2", cwd=investigation)
        r = run("gate", "--resolve", "1", "--note", "applied to design",
                cwd=investigation)
        assert r.returncode == 0
        d = run("dispatch", "--arm", "none", "--dry-run", cwd=investigation)
        # gate passes; refusal (if any) must not mention the gate
        assert "open gate condition" not in d.stderr

    def test_gate_roundtrips_through_export_and_import(self, investigation,
                                                       tmp_path):
        run("gate", "--add", "condition A", "--source", "challenge:1",
            cwd=investigation)
        run("gate", "--add", "condition B", cwd=investigation)
        run("gate", "--resolve", "1", "--note", "done", cwd=investigation)
        assert run("export", cwd=investigation).returncode == 0
        bundle = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        open_ = [g for g in bundle["execution_gate"] if not g["resolved"]]
        assert len(open_) == 1 and open_[0]["text"] == "condition B"

        dst = tmp_path / "imported"
        dst.mkdir()
        bundle_path = investigation / "investigation_bundle.json"
        i = run("import", str(bundle_path), cwd=dst)
        assert i.returncode == 0
        assert json.loads(i.stdout)["gate_open"] == 1
        # the imported gate still refuses dispatch
        d = run("dispatch", "--arm", "none", "--dry-run", cwd=dst)
        assert d.returncode == 3 and "open gate condition" in d.stderr

    def test_import_refuses_existing_investigation(self, investigation,
                                                   tmp_path):
        assert run("export", cwd=investigation).returncode == 0
        i = run("import", "investigation_bundle.json", cwd=investigation)
        assert i.returncode == 3

    def test_import_carries_prereg_lock_and_challenges(self, investigation,
                                                       tmp_path):
        assert run("export", cwd=investigation).returncode == 0
        dst = tmp_path / "fresh"
        dst.mkdir()
        assert run("import", str(investigation / "investigation_bundle.json"),
                   cwd=dst).returncode == 0
        out = run("ledger", cwd=dst)
        # prereg status survives the round-trip: still locked
        assert json.loads(out.stdout)["prereg_status"] == "locked"

    def test_ingest_records_evidence_with_digest(self, investigation):
        f = investigation / "results.json"
        f.write_text(json.dumps({"observations": [{"seed": 0, "value": 1.5}]}))
        r = run("ingest", "results.json", "--provenance", "probe run",
                cwd=investigation)
        assert r.returncode == 0
        assert "results.json" in r.stdout and '"sha"' in r.stdout
        assert run("export", cwd=investigation).returncode == 0
        bundle = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        ev = [e for e in bundle["evidence"] if e.get("file") == "results.json"]
        assert ev and ev[0].get("embedded") and ev[0]["data"]["observations"]
