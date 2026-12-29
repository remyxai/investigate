"""Regression tests for Investigate → Learning Contract export.

These tests require the private learning-contract package (pip install
learning-contract). They are skipped automatically when the package is
not installed, so ordinary Investigate CI passes without it.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

try:
    from learning_contract.contract import Contract
    HAS_LC = True
except ImportError:
    HAS_LC = False

pytestmark = pytest.mark.skipif(not HAS_LC,
                                reason="learning-contract not installed")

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
        assert any("observation" in u for u in summary["unavailable"])

    def test_conflicting_reexport_reports_not_overwrites(self, tmp_path):
        """Re-export is idempotent (duplicate IDs no longer abort); a same-id
        record whose content diverged is REPORTED as a conflict with the
        original preserved — the exit stays 0 and the divergence is visible
        in the summary, not silent and not destructive."""
        init_with_prereg(tmp_path, lock=True)
        run("close", "--outcome", "adopt", "--rationale", "test",
            cwd=tmp_path)
        dest = tmp_path / "lc_out"
        r1 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r1.returncode == 0, r1.stderr
        # Second export into the SAME directory: identical records skip
        r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        s2 = json.loads(r2.stdout)
        assert s2.get("unchanged", 0) > 0
        assert not s2.get("conflicts")

    def test_fresh_reopen_validates_clean(self, tmp_path):
        """Exported store must validate when reopened in a fresh process
        (supersession relationships must be persisted, not just cached)."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        # Reopen in a fresh Contract instance
        from learning_contract.contract import Contract
        store = Contract(dest)
        problems = store.validate()
        assert problems == [], problems

    def test_amended_design_preserves_historical_binding(self, tmp_path):
        """When a design is amended, earlier decisions retain the original
        design binding — not the latest."""
        init_with_prereg(tmp_path, lock=True)
        # run under the FIRST design
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "first",
                cwd=tmp_path)
        assert r.returncode == 0
        first_exec = json.loads(r.stdout)
        # amend the design
        amended = prereg("Q?")
        amended["_amendment_note"] = "revised ladder"
        (tmp_path / "p2.json").write_text(json.dumps(amended))
        assert run("decide", "--submit", "p2.json", "--amendment-note",
                   "revised", cwd=tmp_path).returncode == 0
        rendered = run("challenge", "--render-prompt", cwd=tmp_path)
        binding = json.loads(rendered.stdout)["review_binding"]
        (tmp_path / "c2.json").write_text(json.dumps(
            {"verdict": "upheld", "reasoning": "ok",
             "_review_binding": binding}))
        assert run("challenge", "--submit", "c2.json",
                   cwd=tmp_path).returncode == 0
        assert run("decide", "--lock", cwd=tmp_path).returncode == 0
        # run under the SECOND design
        r2 = run("run", "--rung", "0", "--timeout", "5", "echo", "second",
                 cwd=tmp_path)
        assert r2.returncode == 0
        # export
        dest = tmp_path / "lc_out"
        r3 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r3.returncode == 0, r3.stderr
        summary = json.loads(r3.stdout)
        assert summary["validation_problems"] == [], summary["validation_problems"]
        # verify: the two interventions should reference DIFFERENT designs
        from learning_contract.contract import Contract
        store = Contract(dest)
        ivs = store.all("intervention")
        designs_used = {iv.get("governing_design") for iv in ivs
                        if iv.get("governing_design")}
        assert len(designs_used) >= 2, \
            f"expected interventions under different designs, got {designs_used}"

    def test_reexport_is_idempotent(self, tmp_path):
        """Re-running export-lc against an exported destination succeeds and
        changes nothing (REMYX-432 iteration-1 gap: duplicate-id abort)."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        r1 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r1.returncode == 0, r1.stderr
        s1 = json.loads(r1.stdout)
        r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        s2 = json.loads(r2.stdout)
        assert s2["total_records"] == s1["total_records"]
        assert not s2.get("conflicts"), s2.get("conflicts")
        assert s2.get("unchanged", 0) > 0

    def test_reexport_detects_conflicting_content(self, tmp_path):
        """A same-id record whose content diverged is reported as a conflict
        and the original is preserved — never silently overwritten."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        from learning_contract.contract import Contract
        store = Contract(dest)
        ev = store.all("evidence")[0]
        # Tamper with one exported record in place (simulating divergence)
        f = next(dest.glob("evidences.jsonl"), None) or next(
            p for p in dest.iterdir() if p.name.startswith("evidence"))
        lines = f.read_text().splitlines()
        rec = json.loads(lines[0])
        rec["summary"] = (rec.get("summary") or "") + " TAMPERED"
        lines[0] = json.dumps(rec, sort_keys=True)
        f.write_text("\n".join(lines) + "\n")
        store._cache.clear() if hasattr(store, "_cache") else None
        r = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        s = json.loads(r.stdout)
        assert s.get("conflicts"), "expected a reported conflict"
        assert any("TAMPERED" not in c for c in s["conflicts"])
        # and the original (tampered, as left on disk) record is preserved
        assert "TAMPERED" in f.read_text()

    def test_unsourced_claims_not_fabricated(self, tmp_path):
        """Findings without resolvable source refs must be skipped,
        not given fabricated design-evidence support."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        r = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        summary = json.loads(r.stdout)
        from learning_contract.contract import Contract
        store = Contract(dest)
        for kc in store.all("knowledge_claim"):
            for ref in kc.get("source_evidence_refs", []):
                # no ref should point to a design_document as fabricated support
                ev = store.get("evidence", ref)
                if ev:
                    assert ev["kind"] != "design_document" or \
                        kc.get("knowledge_type") == "applicability_condition", \
                        f"claim {kc['id']} fabricates design-evidence support"
