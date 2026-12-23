"""Regression tests for Investigate → Learning Contract export."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, prereg, run  # noqa: E402


def ready_and_close(tmp_path):
    """Build a minimal complete investigation: init → gather → decide →
    lock → run → receipt → close. Returns the investigation root."""
    init_with_prereg(tmp_path, lock=True)
    # run a direct execution with rung binding
    r = run("run", "--rung", "0", "--timeout", "5", "echo", "probe",
            cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    exec_out = json.loads(r.stdout)
    # ingest evidence
    ev = tmp_path / "results.json"
    ev.write_text(json.dumps({"observations": [{"coverage": 0.87}]}))
    r = run("ingest", str(ev), cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    # receipt with validity conditions
    r = run("receipt", str(ev), "--claim", "coverage measured",
            "--scope", "{}", "--rung", "0", "--design", "preregistration:1",
            "--validity", "holds at head 9571aa9",
            "--revalidate", "on any new commit",
            "--execution-ref", f"direct_execution:{exec_out['entry']}",
            cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    # close
    r = run("close", "--outcome", "adopt", "--rationale", "all checks green",
            "--limitations", "single seed only", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return tmp_path


class TestLCExport:
    def test_export_produces_valid_lc_store(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        r = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        summary = json.loads(r.stdout)
        assert summary["validation_problems"] == [], summary["validation_problems"]
        assert summary["total_records"] > 0

    def test_committed_design_evidence_present(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        from learning_contract.contract import Contract
        store = Contract(dest)
        design_evs = [e for e in store.all("evidence")
                      if e.get("event") == "committed"]
        assert len(design_evs) >= 1
        assert design_evs[0]["kind"] == "design_document"

    def test_outcome_present_for_closed_investigation(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        from learning_contract.contract import Contract
        store = Contract(dest)
        outcomes = store.all("outcome")
        assert len(outcomes) >= 1

    def test_evidence_validity_from_receipts(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        from learning_contract.contract import Contract
        store = Contract(dest)
        evvs = store.all("evidence_validity")
        assert len(evvs) >= 1
        assert any("holds at head" in ev.get("conditions", "") for ev in evvs)

    def test_interventions_have_execution_provenance(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        from learning_contract.contract import Contract
        store = Contract(dest)
        for iv in store.all("intervention"):
            assert iv.get("execution_provenance") in (
                "directly_observed", "tool_attested", "actor_reported"), \
                f"intervention {iv['id']} has no provenance"

    def test_referential_integrity_passes(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        from learning_contract.contract import Contract
        store = Contract(dest)
        problems = store.validate()
        assert problems == [], problems

    def test_unavailable_records_reported(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        r = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        summary = json.loads(r.stdout)
        # observations are deferred to v2
        assert any("observation" in u for u in summary["unavailable"])
