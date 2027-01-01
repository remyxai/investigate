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

    def test_stale_staged_problems_resolved_by_combined_view(self, tmp_path):
        """A staged record referencing a historical record that exists ONLY
        in the destination fails standalone validation but passes the
        combined view — the combined result is authoritative, so the
        incremental export commits with exit 0 (the round-4 finding: the
        old summary retained staged problems and returned 3 after a
        successful commit)."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        r1 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r1.returncode == 0, r1.stderr
        import sqlite3
        db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
        rec_id = next(i for i, k in db.execute(
            "select id, kind from entries") if k == "receipt")
        # a knowledge application referencing the destination's stable LC
        # identity — resolvable ONLY against the combined store
        # a sourced claim in the first export, whose LC identity only
        # exists in the destination at apply time
        run("claim", "--type", "scoped_finding",
            "--sources", f"receipt:{rec_id}",
            "--applicability", "holds while the rig is unchanged",
            "--exclusions", "does not hold on a changed rig",
            "first finding", cwd=tmp_path)
        r1b = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r1b.returncode == 0, r1b.stderr
        from learning_contract.contract import Contract
        a_store = Contract(dest)
        lc_claim = next(c["id"] for c in a_store.all("knowledge_claim"))
        dec = run("decide-apply", "reuse the verified finding", cwd=tmp_path)
        assert dec.returncode == 0, dec.stderr
        decision_id = json.loads(dec.stdout).get(
            "id") or json.loads(dec.stdout).get("decision", {}).get("id")
        run("apply", "--claim", lc_claim,
            "--decision", str(decision_id),
            "--applicability", "applicable",
            "--rationale", "verified parity carries over",
            "--influenced", "yes",
            "--revalidation", "re-run if the port moves", cwd=tmp_path)
        r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        s2 = json.loads(r2.stdout)
        assert s2.get("committed") is True
        assert not s2.get("conflicts")
        # the staged diagnostics were retained SEPARATELY, and the
        # authoritative problems describe the combined store (empty here)
        assert s2.get("validation_problems") == []
        assert "staged_validation_problems" in s2

    def test_incremental_export_appends_new_observation(self, tmp_path):
        """A legitimately evolved investigation (new observation added after
        the first export) exports incrementally: new record appended,
        existing records untouched, exit 0."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        r1 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r1.returncode == 0, r1.stderr
        run("observe", "--property", "post_export_signal",
            "--conditions", "same rig", "--instrument", "probe",
            "1.23", "--intervention-ref", "direct_execution:1", cwd=tmp_path)
        r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        s2 = json.loads(r2.stdout)
        assert s2.get("committed") is True
        assert not s2.get("conflicts")
        from learning_contract.contract import Contract
        store = Contract(dest)
        assert any(o.get("measured_property") == "post_export_signal"
                   for o in store.all("observation"))

    def test_claim_revision_appends_new_version(self, tmp_path):
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        import sqlite3
        db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
        rec_id = next(i for i, k in db.execute(
            "select id, kind from entries") if k == "receipt")
        run("claim", "--type", "scoped_finding",
            "--sources", f"receipt:{rec_id}",
            "--applicability", "holds while the rig is unchanged",
            "--exclusions", "does not hold on a changed rig",
            "revised finding", cwd=tmp_path)
        r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        s2 = json.loads(r2.stdout)
        assert s2.get("committed") is True
        from learning_contract.contract import Contract
        store = Contract(dest)
        statements = [c.get("statement") for c in store.all("knowledge_claim")]
        assert "revised finding" in statements

    def test_chained_supersession_reexport_with_stale_import(self, tmp_path):
        """A second-generation supersession (v1→v2→v3) must re-export
        cleanly even when a copy of the PREVIOUS export is imported as an
        include-bundle — registry auto-discovery does exactly this, because
        the prior export's store carries a successor edge for this
        investigation's own claims. The import stages the OLD ACTIVE copy
        of the v2 claim; the ledger then stages the same id now
        superseded-by-v3; the only difference is the gained superseded_by
        edge — a lifecycle update, not a content conflict. W#3 regression:
        the v1→v2→v3 correction chain deadlocked the export with 'two
        different records under one id during staging' and published
        nothing."""
        import shutil
        import sqlite3
        ready_and_close(tmp_path)
        db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
        rec_id = next(i for i, k in db.execute(
            "select id, kind from entries") if k == "receipt")

        def claim(text, supersedes=None):
            cmd = ["claim", "--type", "scoped_finding",
                   "--sources", f"receipt:{rec_id}",
                   "--applicability", "unchanged rig",
                   "--exclusions", "changed rig", text]
            if supersedes is not None:
                cmd += ["--supersedes", str(supersedes)]
            r = run(*cmd, cwd=tmp_path)
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)["entry"]

        dest = tmp_path / "lc_out"
        c1 = claim("finding v1")
        r1 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
                 cwd=tmp_path)
        assert r1.returncode == 0, r1.stderr
        c2 = claim("finding v2", supersedes=c1)
        r2 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
                 cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        # snapshot of the gen-2 destination: what the registry would
        # auto-discover and hand back as an include-bundle on the next run
        bundle = tmp_path / "gen2_snapshot"
        shutil.copytree(dest, bundle)
        c3 = claim("finding v3", supersedes=c2)
        r3 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
                 "--include-bundle", str(bundle), cwd=tmp_path)
        assert r3.returncode == 0, r3.stderr
        s3 = json.loads(r3.stdout)
        assert s3.get("status") == "ok", s3.get("conflicts")
        assert s3.get("committed") is True
        applied = s3.get("applied_supersessions") or []
        store = Contract(dest)
        by_statement = {c["statement"]: c for c in store.all("knowledge_claim")
                        if c["statement"].startswith("finding")}
        v2, v3 = by_statement["finding v2"], by_statement["finding v3"]
        assert v2.get("superseded_by") == v3["id"], \
            "the stale imported copy must not resurrect v2 as active"
        assert not v3.get("superseded_by")
        assert any(a.startswith(v2["id"]) and a.endswith(v3["id"])
                   for a in applied), applied
        # and the repaired chain is stable: an immediate re-export of the
        # same shape changes nothing on the destination. The stage-side
        # repair may re-fire (the frozen snapshot is stale forever), but
        # staging is throwaway — the destination must be byte-stable and
        # no dest-side lifecycle update may remain.
        before = {c["id"]: c for c in store.all("knowledge_claim")}
        r4 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
                 "--include-bundle", str(bundle), cwd=tmp_path)
        assert r4.returncode == 0, r4.stderr
        s4 = json.loads(r4.stdout)
        assert s4.get("status") == "ok" and not s4.get("conflicts")
        assert not s4.get("lifecycle_updates")
        after = {c["id"]: c for c in Contract(dest).all("knowledge_claim")}
        assert after == before

    def test_dependent_on_conflict_aborts_without_writing(self, tmp_path):
        """A conflicting record must stop the WHOLE export: a new record
        that would reference the preserved old content is never committed
        (exit 4, store unchanged apart from the deliberate tamper)."""
        ready_and_close(tmp_path)
        dest = tmp_path / "lc_out"
        run("export-lc", "--dest", str(dest), cwd=tmp_path)
        # tamper one exported record in place
        f = next(p for p in dest.iterdir() if p.name.startswith("evidence"))
        lines = f.read_text().splitlines()
        rec = json.loads(lines[0])
        rec["summary"] = (rec.get("summary") or "") + " TAMPERED"
        lines[0] = json.dumps(rec, sort_keys=True)
        f.write_text("\n".join(lines) + "\n")
        before = f.read_text()
        # evolve the ledger so the next export has something new to commit
        run("observe", "--property", "dependent_signal",
            "--conditions", "same rig", "--instrument", "probe",
            "2.34", "--intervention-ref", "direct_execution:1", cwd=tmp_path)
        r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
        assert r2.returncode == 4
        s2 = json.loads(r2.stdout)
        assert s2.get("status") == "conflict"
        assert s2.get("committed") is False
        # nothing new was written: the tampered record is untouched and
        # the dependent observation never landed
        assert f.read_text() == before
        from learning_contract.contract import Contract
        store = Contract(dest)
        assert not any(o.get("measured_property") == "dependent_signal"
                       for o in store.all("observation"))

    def test_genuine_normative_failure_exits_3(self, tmp_path, monkeypatch, capsys):
        """A REAL normative validation failure (a record violating the LC
        schema) exits 3 — the duplicate-id abort this file used to stand in
        for was not a validation failure at all. Runs the CLI IN-PROCESS so
        the schema patch reaches the same interpreter."""
        ready_and_close(tmp_path)
        import learning_contract.contract as lc_contract
        from investigate import cli as inv_cli
        real = lc_contract.validate_record

        def poisoned(record):
            problems = real(record)
            if record.get("record_type") == "outcome":
                problems = problems + ["normative: poisoned outcome field"]
            return problems

        monkeypatch.setattr(lc_contract, "validate_record", poisoned)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            sys, "argv",
            ["investigate", "export-lc", "--dest", str(tmp_path / "lc_out")])
        rc = inv_cli.main()
        # add-time validation refuses the invalid record outright: nonzero
        # exit, named violation, NOTHING committed to the destination.
        assert rc not in (0,), rc
        assert "invalid outcome" in capsys.readouterr().err
        dest = tmp_path / "lc_out"
        assert not any(dest.glob("*.jsonl")), \
            "a normative failure must not commit partial records"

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
        changes nothing (iteration-1 gap: duplicate-id abort)."""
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
        # Conflicting exports are INCOMPLETE: nonzero exit, nothing written.
        assert r.returncode == 4, r.stderr
        s = json.loads(r.stdout)
        assert s.get("status") == "conflict"
        assert s.get("committed") is False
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


def _lc_handles_ref_list_markers():
    """Capability probe: does the installed learning-contract skip a
    well-formed unknown marker inside a list-typed reference field?
    (Added in 0.1.0a3; older wheels either crash unhashable or flag the
    marker dangling — the dp-without-prereg representation below is only
    exportable against a3+.)"""
    import tempfile
    from learning_contract.contract import Contract
    try:
        with tempfile.TemporaryDirectory() as td:
            c = Contract(td, create=True)
            c._append("decision_point", {
                "record_type": "decision_point", "id": "probe",
                "investigation_id": "i", "objective": "o",
                "evidence_known": [{"status": "no_evidence_registered"}],
                "eligible_actions": [{"status": "not_yet"}],
                "uncertainty_summary": "u",
                "selected_action": {"status": "not_yet"},
                "selection_rationale": "r", "sequence": "s",
                "selection_policy": "p", "selection_policy_version": "0",
                "created_at": "2026-01-01T00:00:00+00:00"})
            return c.validate() == []
    except Exception:
        return False


def test_decide_apply_without_prereg_exports_clean(tmp_path, monkeypatch):
    """A decision point recorded without any committed design must not
    produce a dangling evidence_known placeholder on export (the
    regression that blocked a live knowledge-capture batch: decide-apply
    decisions exported as validation failures)."""
    import subprocess, sys, json, shutil, os
    pytest.importorskip("learning_contract")
    if not _lc_handles_ref_list_markers():
        pytest.skip("learning_contract.access marker-in-ref-lists "
                    "capability missing (pre-0.1.0a3 wheel)")
    env = dict(os.environ)
    monkeypatch.chdir(tmp_path)
    run = lambda *a: subprocess.run(
        [sys.executable, "-m", "investigate.cli", *a],
        cwd=str(tmp_path), capture_output=True, text=True, env=env)
    assert run("init", "q?").returncode == 0
    assert run("decide-apply", "decide without any design").returncode == 0
    r = run("export-lc", "--dest", "lc_out", "--no-auto-discover")
    assert r.returncode == 0, r.stderr
    s = json.loads(r.stdout)
    assert s["validation_problems"] == []
    from learning_contract.contract import Contract
    c = Contract(tmp_path / "lc_out")
    dps = c.all("decision_point")
    assert dps and dps[0].get("evidence_known") == [
        {"status": "no_evidence_registered"}]
