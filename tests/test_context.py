"""Continuation context: deterministic, safe, and bound to current state."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import yaml

from investigate.ledger import Ledger


def run(*argv, cwd):
    return subprocess.run(
        [sys.executable, "-m", "investigate.cli", *argv],
        cwd=str(cwd), capture_output=True, text=True,
    )


def prereg(question="Should we ship X?"):
    return {
        "question": question,
        "alternatives": [
            {"name": "ship", "description": "proposed change"},
            {"name": "hold", "description": "configured incumbent"},
        ],
        "adversarial_baseline": {
            "name": "configured incumbent",
            "description": "the incumbent, properly tuned",
            "why_strongest": "already tuned",
            "rejected_candidates": [
                {"name": "naive", "why_rejected": "strictly weaker"}
            ],
        },
        "critical_unknowns": ["paired effect under contamination"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read code", "est_cost": "5m"},
            {"fidelity": 1, "description": "mechanism probe", "est_cost": "15m"},
            {"fidelity": 2, "description": "training comparison", "est_cost": "45m"},
        ],
        "budget": {"max_acquisition_minutes": 60, "max_wall_hours": 2},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "ship X"},
            {"label": "reject", "decision": "keep incumbent"},
            {"label": "inconclusive", "decision": "route to owner"},
        ]},
    }


def init_with_prereg(tmp_path, *, lock=False):
    assert run("init", "Should we ship X?", cwd=tmp_path).returncode == 0
    (tmp_path / "prereg.json").write_text(json.dumps(prereg()))
    assert run("decide", "--submit", "prereg.json", cwd=tmp_path).returncode == 0
    if lock:
        (tmp_path / "challenge.json").write_text(json.dumps({
            "verdict": "upheld", "reasoning": "no stronger composition",
        }))
        assert run("challenge", "--submit", "challenge.json",
                   cwd=tmp_path).returncode == 0
        assert run("decide", "--lock", cwd=tmp_path).returncode == 0
    return tmp_path


def context(cwd):
    result = run("context", cwd=cwd)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


class TestLifecycleAndBinding:
    def test_lifecycle_uses_current_bound_records(self, tmp_path):
        assert run("init", "Q?", cwd=tmp_path).returncode == 0
        assert context(tmp_path)["lifecycle"]["state"] == "gathering"

        (tmp_path / "p.json").write_text(json.dumps(prereg("Q?")))
        assert run("decide", "--submit", "p.json", cwd=tmp_path).returncode == 0
        assert context(tmp_path)["lifecycle"]["state"] == "designing"

        (tmp_path / "c.json").write_text(json.dumps({
            "verdict": "overturned", "reasoning": "a stronger composition exists",
        }))
        assert run("challenge", "--submit", "c.json", cwd=tmp_path).returncode == 0
        assert context(tmp_path)["lifecycle"]["state"] == "redesign_required"

        (tmp_path / "c.json").write_text(json.dumps({
            "verdict": "upheld", "reasoning": "the composition was added",
        }))
        assert run("challenge", "--submit", "c.json", cwd=tmp_path).returncode == 0
        assert run("decide", "--lock", cwd=tmp_path).returncode == 0
        ready = context(tmp_path)
        assert ready["lifecycle"] == {
            "blocker": None, "cleared_to_dispatch": True,
            "state": "ready_to_execute",
        }
        assert ready["investigation"]["challenge_binding"] == "explicit"

        assert run("gate", "--add", "apply erratum", cwd=tmp_path).returncode == 0
        gated = context(tmp_path)
        assert gated["lifecycle"]["state"] == "locked_gated"
        assert "open gate" in gated["lifecycle"]["blocker"]
        assert run("gate", "--resolve", "1", cwd=tmp_path).returncode == 0

        assert run("run", "--", sys.executable, "-c", "print('ok')",
                   cwd=tmp_path).returncode == 0
        assert context(tmp_path)["lifecycle"]["state"] == "investigating"

        assert run("close", "--outcome", "reject", "--rationale",
                   "probe rejected the addition", "--limitations",
                   "probe fidelity only", cwd=tmp_path).returncode == 0
        closed = context(tmp_path)
        assert closed["lifecycle"]["state"] == "closed"
        assert closed["current_decision"]["decision"] == "keep incumbent"
        assert closed["current_decision"]["binding"] == "explicit"
        dispatch = run("dispatch", "--arm", "none", "--dry-run", cwd=tmp_path)
        assert dispatch.returncode == 3
        assert "closed under 'reject'" in dispatch.stderr

    def test_old_challenge_cannot_authorize_revised_prereg(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        revised = prereg("Should we ship revised X?")
        revised["_amendment_note"] = "new mechanism"
        (tmp_path / "revised.json").write_text(json.dumps(revised))
        assert run("decide", "--submit", "revised.json",
                   "--amendment-note", "new mechanism", cwd=tmp_path).returncode == 0

        projected = context(tmp_path)
        assert projected["investigation"]["active_challenge"] is None
        assert projected["lifecycle"]["state"] == "designing"
        lock = run("decide", "--lock", cwd=tmp_path)
        assert lock.returncode == 3
        assert "not challenged" in lock.stderr

    def test_legacy_records_are_used_with_explicit_warning(self, tmp_path):
        init_with_prereg(tmp_path)
        ledger = Ledger(tmp_path / ".investigate")
        ledger.challenge_submit({"verdict": "upheld", "reasoning": "legacy"})
        ledger.prereg_lock(1)
        ledger.entry_add("close", 0.0, notes=json.dumps({
            "outcome": "reject", "decision": "keep incumbent",
        }))
        projected = context(tmp_path)
        assert projected["current_decision"]["binding"] == "legacy_inferred"
        kinds = [gap["kind"] for gap in projected["validation_gaps"]]
        assert kinds.count("legacy_binding") >= 2

    def test_close_supersession_uses_stable_reference(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        first = json.loads(run("close", "--outcome", "reject",
                               cwd=tmp_path).stdout)
        second = json.loads(run("close", "--outcome", "inconclusive",
                                cwd=tmp_path).stdout)
        ledger = Ledger(tmp_path / ".investigate")
        old = json.loads(ledger.entry_get(first["id"])["notes"])
        assert old["superseded_by"] == f"close:{second['id']}"
        assert context(tmp_path)["current_decision"]["outcome"] == "inconclusive"


class TestFormatsAndFiles:
    def test_json_yaml_and_markdown_share_one_projection(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        json_run = run("context", cwd=tmp_path)
        yaml_run = run("context", "--format", "yaml", cwd=tmp_path)
        markdown_run = run("context", "--format", "markdown", cwd=tmp_path)
        assert json_run.returncode == yaml_run.returncode == markdown_run.returncode == 0
        model = json.loads(json_run.stdout)
        assert yaml.safe_load(yaml_run.stdout) == model
        assert model["source"]["digest"] in markdown_run.stdout.splitlines()[0]
        assert model["investigation"]["question"] in markdown_run.stdout
        assert "arms=0" in markdown_run.stdout
        assert "exhausted=False" in markdown_run.stdout

    def test_repeated_reads_are_byte_stable_and_do_not_mutate_ledger(self,
                                                                     tmp_path):
        init_with_prereg(tmp_path, lock=True)
        first = run("context", cwd=tmp_path)
        db = tmp_path / ".investigate" / "ledger.db"
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        second = run("context", cwd=tmp_path)
        after = hashlib.sha256(db.read_bytes()).hexdigest()
        assert first.stdout == second.stdout
        assert before == after

    def test_static_export_is_atomic_and_refuses_overwrite(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        written = run("context", "--format", "markdown", "--out", "HANDOFF.md",
                      cwd=tmp_path)
        assert written.returncode == 0
        assert json.loads(written.stdout)["path"] == "HANDOFF.md"
        handoff = (tmp_path / "HANDOFF.md").read_text()
        assert handoff.startswith("<!-- investigate-context/v1")
        assert not list(tmp_path.glob(".HANDOFF.md.*"))

        refused = run("context", "--format", "markdown", "--out", "HANDOFF.md",
                      cwd=tmp_path)
        assert refused.returncode == 3
        assert (tmp_path / "HANDOFF.md").read_text() == handoff
        forced = run("context", "--format", "markdown", "--out", "HANDOFF.md",
                     "--force", cwd=tmp_path)
        assert forced.returncode == 0

    def test_nested_invocation_finds_root(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        nested = tmp_path / "a" / "b"
        nested.mkdir(parents=True)
        assert context(nested)["investigation"]["active_preregistration"] == \
            "preregistration:1"


class TestProjectionContent:
    def test_active_evidence_supersession_and_missing_body(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        evidence = tmp_path / "results.json"
        evidence.write_text(json.dumps({"version": 1, "secret_body": "BODY_CANARY"}))
        first = json.loads(run("ingest", "results.json", cwd=tmp_path).stdout)
        evidence.write_text(json.dumps({"version": 2, "secret_body": "BODY_CANARY"}))
        second = json.loads(run("ingest", "results.json", cwd=tmp_path).stdout)
        evidence.unlink()

        result = run("context", cwd=tmp_path)
        assert result.returncode == 0
        assert "BODY_CANARY" not in result.stdout
        projected = json.loads(result.stdout)
        assert [e["ref"] for e in projected["active_evidence"]] == [
            f"evidence:{second['entry']}"
        ]
        assert f"evidence:{first['entry']}" not in projected["read_first"]

    def test_presentation_drives_grounded_findings_and_not_executed(self,
                                                                    tmp_path):
        init_with_prereg(tmp_path, lock=True)
        presentation = {
            "discoveries": [{
                "title": "Probe result",
                "finding": "X lost by -0.0320 in the sparse cell",
                "implication": "Do not repeat the training ladder",
                "kind": "factual_finding",
                "sources": ["evidence:results.json", "preregistration:1"],
            }],
            "reused_knowledge": [{
                "learned": "Short-run rankings invert",
                "applied": "Tune at the evaluation horizon",
                "source": "historical sweep",
                "refs": ["gathered:1"],
            }],
            "ladder_status": [
                {"fidelity": 0, "state": "done"},
                {"fidelity": 1, "state": "done"},
                {"fidelity": 2, "state": "not-required",
                 "note": "R3 resolved at probe cost"},
            ],
            "decision_summary": {
                "headline": "No advantage at probe fidelity",
                "one_liner": "Simpler defenses won",
                "recommendation": "Do not claim complementarity",
            },
        }
        (tmp_path / "presentation.json").write_text(json.dumps(presentation))
        assert run("present", "--file", "presentation.json",
                   cwd=tmp_path).returncode == 0
        projected = context(tmp_path)
        assert projected["reusable_findings"][0]["finding"].startswith("X lost")
        assert projected["not_executed"] == [{
            "description": "training comparison",
            "est_cost": "45m",
            "fidelity": 2,
            "note": "R3 resolved at probe cost",
            "state": "not-required",
        }]
        assert projected["presentation_summary"]["headline"] == \
            "No advantage at probe fidelity"
        markdown = run("context", "--format", "markdown", cwd=tmp_path).stdout
        assert "R3 resolved at probe cost" in markdown

    def test_close_limitations_are_validation_gaps(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        run("close", "--outcome", "reject", "--limitations",
            "Tuned ROOT remains unmeasured", cwd=tmp_path)
        projected = context(tmp_path)
        assert any(gap["kind"] == "close_limitation" and
                   "Tuned ROOT" in gap["summary"]
                   for gap in projected["validation_gaps"])

    def test_stable_ref_is_allowlisted(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        allowed = run("context", "--ref", "challenge:1", cwd=tmp_path)
        assert allowed.returncode == 0
        record = json.loads(allowed.stdout)["record"]
        assert record["verdict"] == "upheld"
        assert record["_prereg_ref"] == "preregistration:1"

        omitted = json.loads(run("context", "--ref", "direct_execution:1",
                                 cwd=tmp_path).stdout)
        assert omitted["omitted"] is True
        assert "high-risk" in omitted["reason"]

    def test_security_boundary_redacts_and_escapes(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        ledger = Ledger(tmp_path / ".investigate")
        ledger.hand_record("d", "arm", "PROMPT_CANARY", "RAW_CANARY",
                           {"parsed": "PARSED_CANARY"}, 1.0)
        ledger.entry_add("direct_execution", 0.1, notes=json.dumps({
            "argv": ["ARGV_CANARY"], "stdout_tail": "STDOUT_CANARY",
        }))
        ledger.entry_add("receipt", 0.0, notes=json.dumps({
            "path": "/home/alice/private/RECEIPT_CANARY",
        }))
        evidence = tmp_path / "safe.json"
        evidence.write_text(json.dumps({"body": "EVIDENCE_BODY_CANARY"}))
        run("ingest", "safe.json", "--provenance",
            "api_key=SECRET_CANARY <script>alert(1)</script> # injected",
            cwd=tmp_path)

        projected = run("context", cwd=tmp_path).stdout
        for canary in ("PROMPT_CANARY", "RAW_CANARY", "PARSED_CANARY",
                       "ARGV_CANARY", "STDOUT_CANARY", "RECEIPT_CANARY",
                       "EVIDENCE_BODY_CANARY", "SECRET_CANARY"):
            assert canary not in projected
        assert "[REDACTED]" in projected

        markdown = run("context", "--format", "markdown", cwd=tmp_path).stdout
        assert "<script>" not in markdown
        assert "\n# injected" not in markdown
        assert "&lt;script&gt;" in markdown


class TestImportPortability:
    def test_context_digest_survives_export_import(self, tmp_path):
        source = tmp_path / "source"
        source.mkdir()
        init_with_prereg(source, lock=True)
        payload = source / "results.json"
        payload.write_text(json.dumps({"observations": [{"seed": 0, "value": 1.5}]}))
        assert run("ingest", "results.json", cwd=source).returncode == 0
        assert run("close", "--outcome", "reject", "--rationale", "probe loss",
                   cwd=source).returncode == 0
        original = context(source)
        assert run("export", cwd=source).returncode == 0

        destination = tmp_path / "destination"
        destination.mkdir()
        imported = run("import", str(source / "investigation_bundle.json"),
                       cwd=destination)
        assert imported.returncode == 0, imported.stderr
        continued = context(destination)
        assert continued["source"]["digest"] == original["source"]["digest"]
        assert continued["current_decision"] == original["current_decision"]
        assert continued["active_evidence"] == original["active_evidence"]
        assert "/home/" not in json.dumps(continued)

    def test_authoritative_change_updates_digest(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        before = context(tmp_path)["source"]["digest"]
        assert run("gate", "--add", "new precondition", cwd=tmp_path).returncode == 0
        after = context(tmp_path)["source"]["digest"]
        assert before != after
