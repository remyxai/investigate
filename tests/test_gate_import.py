"""Gate + import tests: execution conditions are authoritative investigation
state (dispatch refuses while open) and bundles reconstruct into working
investigations."""
from __future__ import annotations

import hashlib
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
    binding = json.loads(
        run("challenge", "--render-prompt", cwd=tmp_path).stdout
    )["review_binding"]
    chal["_review_binding"] = binding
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

    def test_import_refuses_tampered_bundle_without_partial_state(
            self, investigation, tmp_path):
        assert run("export", cwd=investigation).returncode == 0
        bundle = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        bundle["question"] = "tampered"
        path = tmp_path / "tampered.json"
        path.write_text(json.dumps(bundle))
        dst = tmp_path / "tampered-import"
        dst.mkdir()

        imported = run("import", str(path), cwd=dst)
        assert imported.returncode == 3
        assert "manifest digest mismatch" in imported.stderr
        assert not (dst / ".investigate").exists()

    def test_import_refuses_unsafe_evidence_path_without_partial_state(
            self, investigation, tmp_path):
        payload = investigation / "results.json"
        payload.write_text(json.dumps({"value": 1}))
        assert run("ingest", "results.json", cwd=investigation).returncode == 0
        assert run("export", cwd=investigation).returncode == 0
        bundle = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        bundle["evidence"][0]["file"] = "../escape.json"
        unsigned = dict(bundle)
        unsigned.pop("manifest")
        bundle["manifest"]["digest"] = hashlib.sha256(
            json.dumps(unsigned, sort_keys=True).encode()).hexdigest()
        path = tmp_path / "unsafe.json"
        path.write_text(json.dumps(bundle))
        dst = tmp_path / "unsafe-import"
        dst.mkdir()

        imported = run("import", str(path), cwd=dst)
        assert imported.returncode == 3
        assert "unsafe evidence path" in imported.stderr
        assert not (dst / ".investigate").exists()
        assert not (tmp_path / "escape.json").exists()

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

    def test_import_preserves_close_and_execution_entry_ids(
            self, investigation, tmp_path):
        executed = run("run", "--", sys.executable, "-c", "print('ok')",
                       cwd=investigation)
        assert executed.returncode == 0
        closed = run("close", "--outcome", "reject", "--rationale",
                     "probe rejected the addition", cwd=investigation)
        assert closed.returncode == 0
        assert run("export", cwd=investigation).returncode == 0
        original = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        execution_id = next(e["id"] for e in original["entries"]
                            if e["kind"] == "direct_execution")

        dst = tmp_path / "closed"
        dst.mkdir()
        assert run("import", str(investigation / "investigation_bundle.json"),
                   cwd=dst).returncode == 0
        assert run("export", cwd=dst).returncode == 0
        continued = json.loads((dst / "investigation_bundle.json").read_text())
        assert continued["close"] == original["close"]
        assert any(e["id"] == execution_id and e["kind"] == "direct_execution"
                   for e in continued["entries"])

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

    def test_export_refuses_changed_evidence_until_reingested(self,
                                                              investigation):
        path = investigation / "results.json"
        path.write_text(json.dumps({"version": 1}))
        assert run("ingest", "results.json", cwd=investigation).returncode == 0
        path.write_text(json.dumps({"version": 2}))

        exported = run("export", cwd=investigation)
        assert exported.returncode == 3
        assert "evidence digest mismatch" in exported.stderr
        assert "re-ingest" in exported.stderr

    def test_import_materializes_embedded_evidence_for_reexport(
            self, investigation, tmp_path):
        payload = {"observations": [{"seed": 0, "value": 1.5}]}
        (investigation / "results.json").write_text(json.dumps(payload))
        assert run("ingest", "results.json", cwd=investigation).returncode == 0
        assert run("export", cwd=investigation).returncode == 0

        dst = tmp_path / "materialized"
        dst.mkdir()
        bundle_path = investigation / "investigation_bundle.json"
        assert run("import", str(bundle_path), cwd=dst).returncode == 0
        assert json.loads((dst / "results.json").read_text()) == payload

        assert run("export", cwd=dst).returncode == 0
        continued = json.loads((dst / "investigation_bundle.json").read_text())
        evidence = [e for e in continued["evidence"]
                    if e.get("file") == "results.json"]
        assert len(evidence) == 1
        assert evidence[0]["embedded"] is True
        assert evidence[0]["data"] == payload
        assert evidence[0]["sha"]

    def test_same_basename_in_different_arms_stays_distinct(
            self, investigation, tmp_path):
        assert run("export", cwd=investigation).returncode == 0
        bundle = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        bundle["arms"] = [
            {"name": "a", "path": "/old/a", "kind": "dir", "pinned": "",
             "created_at": "2026-01-01T00:00:00+00:00"},
            {"name": "b", "path": "/old/b", "kind": "dir", "pinned": "",
             "created_at": "2026-01-01T00:00:00+00:00"},
        ]
        bundle["evidence"] = [
            {"decision": "d", "arm": "a", "file": "results.json",
             "sha": "source-a", "type": "experimental_results",
             "embedded": True, "data": {"arm": "a"}},
            {"decision": "d", "arm": "b", "file": "results.json",
             "sha": "source-b", "type": "experimental_results",
             "embedded": True, "data": {"arm": "b"}},
        ]
        bundle["entries"] = [
            {"id": 1, "decision": "d", "arm": "a", "kind": "evidence",
             "value": 0.0,
             "notes": json.dumps({"file": "results.json", "sha": "source-a",
                                   "type": "experimental_results"}),
             "created_at": "2026-01-01T00:00:00+00:00"},
            {"id": 2, "decision": "d", "arm": "b", "kind": "evidence",
             "value": 0.0,
             "notes": json.dumps({"file": "results.json", "sha": "source-b",
                                   "type": "experimental_results"}),
             "created_at": "2026-01-01T00:00:00+00:00"},
        ]
        unsigned = dict(bundle)
        unsigned.pop("manifest")
        bundle["manifest"]["digest"] = hashlib.sha256(
            json.dumps(unsigned, sort_keys=True).encode()).hexdigest()
        source = tmp_path / "two-arms.json"
        source.write_text(json.dumps(bundle))

        dst = tmp_path / "two-arms"
        dst.mkdir()
        assert run("import", str(source), cwd=dst).returncode == 0
        assert json.loads((dst / "arms" / "a" / "results.json").read_text()) == {
            "arm": "a"}
        assert json.loads((dst / "arms" / "b" / "results.json").read_text()) == {
            "arm": "b"}
        assert run("export", cwd=dst).returncode == 0
        continued = json.loads((dst / "investigation_bundle.json").read_text())
        evidence = {(e["arm"], e["file"]): e["data"]
                    for e in continued["evidence"]}
        assert evidence == {("a", "results.json"): {"arm": "a"},
                            ("b", "results.json"): {"arm": "b"}}

    def test_reingest_supersedes_old_payload(self, investigation):
        path = investigation / "results.json"
        path.write_text(json.dumps({"version": 1}))
        first = json.loads(run("ingest", "results.json",
                               cwd=investigation).stdout)
        path.write_text(json.dumps({"version": 2}))
        second = json.loads(run("ingest", "results.json",
                                cwd=investigation).stdout)
        assert second["superseded_entries"] == 1
        assert second["superseded_entry_ids"] == [1]

        assert run("export", cwd=investigation).returncode == 0
        bundle = json.loads(
            (investigation / "investigation_bundle.json").read_text())
        evidence = [e for e in bundle["evidence"]
                    if e.get("file") == "results.json"]
        assert len(evidence) == 1
        assert evidence[0]["data"] == {"version": 2}
        old = next(e for e in bundle["entries"] if e["id"] == first["entry"])
        assert json.loads(old["notes"])["superseded_by"] == second["entry"]
