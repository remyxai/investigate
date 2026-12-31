"""Continuation context: deterministic, safe, and bound to current state."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import yaml

from investigate.ledger import Ledger, utc_now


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


def submit_challenge(tmp_path, name, doc):
    """Submit a challenge bound to the design the challenger reviewed."""
    rendered = run("challenge", "--render-prompt", cwd=tmp_path)
    assert rendered.returncode == 0, rendered.stderr
    binding = json.loads(rendered.stdout)["review_binding"]
    doc = {**doc, "_review_binding": binding}
    (tmp_path / name).write_text(json.dumps(doc))
    assert run("challenge", "--submit", name, cwd=tmp_path).returncode == 0


def init_with_prereg(tmp_path, *, lock=False):
    assert run("init", "Should we ship X?", cwd=tmp_path).returncode == 0
    (tmp_path / "prereg.json").write_text(json.dumps(prereg()))
    assert run("decide", "--submit", "prereg.json", cwd=tmp_path).returncode == 0
    if lock:
        submit_challenge(tmp_path, "challenge.json", {
            "verdict": "upheld", "reasoning": "no stronger composition",
        })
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

        submit_challenge(tmp_path, "c.json", {
            "verdict": "overturned", "reasoning": "a stronger composition exists",
        })
        assert context(tmp_path)["lifecycle"]["state"] == "redesign_required"

        submit_challenge(tmp_path, "c.json", {
            "verdict": "upheld", "reasoning": "the composition was added",
        })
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

    def test_close_after_close_refuses_and_identical_retry_is_idempotent(self, tmp_path):
        """REMYX-424: a closed conclusion is not silently replaceable. A
        different outcome refuses at the CLI; an identical retry returns the
        original close identity without adding ledger rows."""
        init_with_prereg(tmp_path, lock=True)
        first = json.loads(run("close", "--outcome", "reject",
                               cwd=tmp_path).stdout)
        refused = run("close", "--outcome", "inconclusive", cwd=tmp_path)
        assert refused.returncode == 3
        assert "already closed" in refused.stderr
        assert context(tmp_path)["current_decision"]["outcome"] == "reject"
        again = json.loads(run("close", "--outcome", "reject",
                               cwd=tmp_path).stdout)
        assert again["id"] == first["id"]
        assert again["idempotent_retry"] is True
        ledger = Ledger(tmp_path / ".investigate")
        closes = [e for e in ledger.entries() if e["kind"] == "close"]
        assert len(closes) == 1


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


class TestDigestIdempotence:
    def test_recompute_digest_is_idempotent(self, tmp_path):
        """Recomputing the digest of an unchanged context produces the
        same value — the reset-before-hash ensures this."""
        init_with_prereg(tmp_path, lock=True)
        ctx1 = json.loads(run("context", cwd=tmp_path).stdout)
        digest1 = ctx1["source"]["digest"]
        # Recompute via the shared function
        from investigate.context import recompute_digest
        recompute_digest(ctx1)
        assert ctx1["source"]["digest"] == digest1, \
            "recomputed digest differs from original"
        # And again
        recompute_digest(ctx1)
        assert ctx1["source"]["digest"] == digest1, \
            "third computation differs"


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


class TestIntegrityBindings:
    """Regression tests for the PR-2 review findings."""

    def test_challenge_submission_requires_binding_to_the_reviewed_design(self,
                                                                         tmp_path):
        init_with_prereg(tmp_path)
        doc = {"verdict": "upheld", "reasoning": "r"}
        (tmp_path / "c.json").write_text(json.dumps(doc))
        refused = run("challenge", "--submit", "c.json", cwd=tmp_path)
        assert refused.returncode == 3
        assert "binding mismatch" in refused.stderr
        assert context(tmp_path)["investigation"]["active_challenge"] is None

        # A binding minted against design v1 must not certify a review of v2.
        stale_binding = json.loads(
            run("challenge", "--render-prompt", cwd=tmp_path).stdout
        )["review_binding"]
        (tmp_path / "p2.json").write_text(json.dumps(prereg("Revised question?")))
        assert run("decide", "--submit", "p2.json", cwd=tmp_path).returncode == 0
        (tmp_path / "stale.json").write_text(json.dumps(
            {**doc, "_review_binding": stale_binding}))
        stale = run("challenge", "--submit", "stale.json", cwd=tmp_path)
        assert stale.returncode == 3 and "binding mismatch" in stale.stderr

        submit_challenge(tmp_path, "fresh.json", doc)
        projected = context(tmp_path)
        assert projected["investigation"]["active_challenge"] == "challenge:1"
        assert projected["investigation"]["challenge_binding"] == "explicit"

    def test_citations_are_classified_and_partial_grounding_is_flagged(self,
                                                                      tmp_path):
        from investigate import context as C
        init_with_prereg(tmp_path, lock=True)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 1}))
        first = json.loads(run("ingest", "probe.json", cwd=tmp_path).stdout)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 2}))
        second = json.loads(run("ingest", "probe.json", cwd=tmp_path).stdout)

        presentation = {
            "discoveries": [
                {"title": "Canonical", "finding": "filename cited",
                 "kind": "factual_finding",
                 "sources": ["evidence:probe.json", "preregistration:1"]},
                {"title": "Partial", "finding": "one valid one missing",
                 "kind": "factual_finding",
                 "sources": [f"evidence:{second['entry']}",
                             "evidence:ghost.json"]},
            ],
        }
        (tmp_path / "presentation.json").write_text(json.dumps(presentation))
        assert run("present", "--file", "presentation.json",
                   cwd=tmp_path).returncode == 0
        projected = context(tmp_path)
        findings = {f["title"]: f for f in projected["reusable_findings"]}
        assert findings["Canonical"]["sources"][0] == f"evidence:{second['entry']}"
        partial = findings["Partial"]
        assert partial["flagged"] == "partial_citations"
        assert partial["invalid_sources"] == ["evidence:ghost.json"]
        assert f"evidence:{first['entry']}" not in partial["sources"]
        assert any(gap["kind"] == "ungrounded_presentation_item"
                   and "ghost" in gap["summary"]
                   for gap in projected["validation_gaps"])
        markdown = run("context", "--format", "markdown", cwd=tmp_path).stdout
        assert "partial citations" in markdown

        historical = json.loads(run("context", "--ref",
                                    f"evidence:{first['entry']}",
                                    cwd=tmp_path).stdout)["record"]
        assert historical["superseded"] is True

        led = Ledger(tmp_path / ".investigate")
        led.entry_add("evidence", 0.0, decision="", arm="A",
                      notes=json.dumps({"file": "probe.json", "sha": "a"}))
        led.db.commit()
        assert C.classify_source(led, "evidence:probe.json")["status"] == "ambiguous"

    def test_presentation_goes_stale_after_a_revised_close(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        assert run("close", "--outcome", "reject", cwd=tmp_path).returncode == 0
        presentation = {
            "discoveries": [{"title": "Probe", "finding": "X lost",
                             "kind": "factual_finding",
                             "sources": ["preregistration:1"]}],
            "decision_summary": {"headline": "H"},
        }
        (tmp_path / "presentation.json").write_text(json.dumps(presentation))
        assert run("present", "--file", "presentation.json",
                   cwd=tmp_path).returncode == 0
        stored = json.loads(
            Ledger(tmp_path / ".investigate").meta("presentation"))
        assert stored["_close_ref"] == "close:1"
        assert context(tmp_path)["investigation"]["presentation_binding"] == "explicit"

        # revised closes now go through the explicit revise workflow, which
        # rebinds the presentation atomically — staleness can no longer be
        # CREATED by a re-close. The projection must still DETECT it in
        # legacy ledgers (chained closes predating that rule), so construct
        # that historical shape directly:
        led = Ledger(tmp_path / ".investigate")
        led.db.execute(
            "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
            " VALUES(?,?,?,?,?,?)",
            ("", "", "close", 0.0, json.dumps(
                {"outcome": "inconclusive", "decision": "park it",
                 "prereg_ref": "preregistration:1"}), utc_now()))
        new_id = led.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        prior = json.loads(led.entry_get(1)["notes"])
        prior["superseded_by"] = f"close:{new_id}"
        led.db.execute("UPDATE entries SET notes=? WHERE id=1",
                       (json.dumps(prior),))
        led.db.commit()
        projected = context(tmp_path)
        assert projected["investigation"]["presentation_binding"] == "stale_close"
        assert projected["presentation_summary"] is None
        assert any(gap["kind"] == "stale_close_presentation"
                   for gap in projected["validation_gaps"])

    def test_presentation_goes_stale_after_corrected_evidence(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 1}))
        ingested = json.loads(run("ingest", "probe.json", cwd=tmp_path).stdout)
        presentation = {
            "discoveries": [{"title": "Probe", "finding": "X lost",
                             "kind": "factual_finding",
                             "sources": ["evidence:probe.json"]}],
        }
        (tmp_path / "presentation.json").write_text(json.dumps(presentation))
        assert run("present", "--file", "presentation.json",
                   cwd=tmp_path).returncode == 0
        stored = json.loads(
            Ledger(tmp_path / ".investigate").meta("presentation"))
        assert stored["_evidence_binding"] == {
            f"evidence:{ingested['entry']}": ingested["sha"]}

        (tmp_path / "probe.json").write_text(json.dumps({"v": 2}))
        run("ingest", "probe.json", cwd=tmp_path)
        projected = context(tmp_path)
        assert projected["investigation"]["presentation_binding"] == "stale_evidence"
        assert projected["reusable_findings"] == []
        assert any(gap["kind"] == "stale_evidence_presentation"
                   for gap in projected["validation_gaps"])

    def test_missing_evidence_file_is_recorded_but_marked_unavailable(self,
                                                                      tmp_path):
        init_with_prereg(tmp_path, lock=True)
        (tmp_path / "results.json").write_text(json.dumps({"v": 1}))
        ingested = json.loads(run("ingest", "results.json", cwd=tmp_path).stdout)
        assert context(tmp_path)["active_evidence"][0]["available"] is True

        (tmp_path / "results.json").unlink()
        after = context(tmp_path)["active_evidence"]
        assert [e["ref"] for e in after] == [f"evidence:{ingested['entry']}"]
        assert after[0]["available"] is False
        markdown = run("context", "--format", "markdown", cwd=tmp_path).stdout
        assert "file not present" in markdown


def brief_sha(tmp_path) -> str:
    """The expected_revision sha from the most recent evidence entry."""
    led = Ledger(tmp_path / ".investigate")
    for entry in reversed(led.entries()):
        if entry["kind"] == "evidence":
            meta = json.loads(entry["notes"])
            if not meta.get("superseded_by"):
                return json.dumps(meta["sha"])
    raise AssertionError("no active evidence")


class TestCompactRevision:
    """`investigate revise`: bookkeeping automated, scientific gates preserved."""

    def _established(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 1}))
        ingested = json.loads(run("ingest", "probe.json", cwd=tmp_path).stdout)
        (tmp_path / "presentation.json").write_text(json.dumps({
            "discoveries": [{
                "title": "Probe finding", "kind": "factual_finding",
                "finding": "X measured", "sources": ["evidence:probe.json"],
            }],
            "decision_summary": {"headline": "H"},
        }))
        assert run("present", "--file", "presentation.json", cwd=tmp_path).returncode == 0
        assert run("close", "--outcome", "reject", cwd=tmp_path).returncode == 0
        return ingested

    def test_revision_brief_names_affected_claims(self, tmp_path):
        self._established(tmp_path)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 2}))
        brief = run("revise", "--evidence", "probe.json", cwd=tmp_path)
        assert brief.returncode == 0, brief.stderr
        payload = json.loads(brief.stdout)
        assert payload["record_type"] == "revision_brief"
        assert payload["re_ingested"]["superseded_entries"]
        affected = payload["affected_presentation_items"]
        assert affected and affected[0]["title"] == "Probe finding"
        assert any("evidence:" in ref
                   for ref in affected[0]["superseded_citations"])
        assert payload["current_state"]["presentation_binding"] == "stale_evidence"
        assert "--apply" in payload["apply_usage"]

    def test_apply_validates_before_mutating(self, tmp_path):
        self._established(tmp_path)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 2}))
        run("revise", "--evidence", "probe.json", cwd=tmp_path)
        before = context(tmp_path)
        # unregistered outcome: refused, nothing changes
        bad = run("revise", "--apply", "--outcome", "nope",
                  "--presentation", "p2.json", cwd=tmp_path)
        assert bad.returncode == 3 and "not a pre-committed row" in bad.stderr
        # missing revision binding: refused
        unbound = run("revise", "--apply", "--outcome", "reject",
                      "--presentation", "p2.json", cwd=tmp_path)
        assert unbound.returncode == 3 and "revision-sha" in unbound.stderr
        # missing presentation: refused BEFORE any mutation
        sha = json.loads(brief_sha(tmp_path))
        missing = run("revise", "--apply", "--outcome", "reject",
                      "--revision-sha", sha, cwd=tmp_path)
        assert missing.returncode == 3 and "presentation" in missing.stderr
        assert context(tmp_path)["current_decision"]["ref"] == \
            before["current_decision"]["ref"]
        # malformed presentation (fails shared structural validation): refused
        (tmp_path / "p_bad.json").write_text(json.dumps({
            "discoveries": [{"title": "No sources or kind", "finding": "x"}],
        }))
        bad = run("revise", "--apply", "--outcome", "reject",
                  "--revision-sha", sha, "--presentation", "p_bad.json",
                  cwd=tmp_path)
        assert bad.returncode == 3 and "presentation invalid" in bad.stderr
        assert context(tmp_path)["current_decision"]["ref"] == \
            before["current_decision"]["ref"]

        # a second correction arriving after the brief: the stale sha refuses
        (tmp_path / "probe.json").write_text(json.dumps({"v": 3}))
        run("revise", "--evidence", "probe.json", cwd=tmp_path)
        stale = run("revise", "--apply", "--outcome", "reject",
                    "--revision-sha", sha, "--presentation", "p2.json",
                    cwd=tmp_path)
        assert stale.returncode == 3 and "binding mismatch" in stale.stderr
        assert context(tmp_path)["current_decision"]["ref"] == \
            before["current_decision"]["ref"]

    def test_apply_closes_and_rebinds_in_one_command(self, tmp_path):
        self._established(tmp_path)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 2}))
        run("revise", "--evidence", "probe.json", cwd=tmp_path)
        (tmp_path / "p2.json").write_text(json.dumps({
            "discoveries": [{
                "title": "Corrected", "kind": "factual_finding",
                "finding": "X corrected", "sources": ["evidence:probe.json"],
            }],
        }))
        sha = json.loads(brief_sha(tmp_path))
        applied = run("revise", "--apply", "--outcome", "reject",
                      "--rationale", "corrected numbers",
                      "--presentation", "p2.json",
                      "--revision-sha", sha, cwd=tmp_path)
        assert applied.returncode == 0, applied.stderr
        projected = context(tmp_path)
        assert projected["investigation"]["presentation_binding"] == "explicit"
        assert projected["current_decision"]["rationale"] == "corrected numbers"
        stored = json.loads(
            Ledger(tmp_path / ".investigate").meta("presentation"))
        assert stored["_close_ref"] == projected["current_decision"]["ref"]
        assert list(stored["_evidence_binding"])
        # supersession history preserved
        assert json.loads(run("context", "--ref", "close:3",
                              cwd=tmp_path).stdout)["record"]["outcome"] == "reject"

    def test_two_corrections_chain_still_matches_brief(self, tmp_path):
        """Two successive corrections before reconciliation: the brief's
        affected-item matching must traverse the whole supersession chain."""
        self._established(tmp_path)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 2}))
        run("revise", "--evidence", "probe.json", cwd=tmp_path)
        (tmp_path / "probe.json").write_text(json.dumps({"v": 3}))
        second = run("revise", "--evidence", "probe.json", cwd=tmp_path)
        payload = json.loads(second.stdout)
        assert payload["re_ingested"]["superseded_entries"] == 1
        affected = payload["affected_presentation_items"]
        assert affected and affected[0]["title"] == "Probe finding"

    def test_revise_apply_rolls_back_atomically(self, tmp_path):
        """A failure after the close insert leaves NO partial revision."""
        from investigate.ledger import Ledger, utc_now
        self._established(tmp_path)
        led = Ledger(tmp_path / ".investigate")
        closes_before = [e for e in led.entries() if e["kind"] == "close"]
        meta_before = led.meta("presentation")
        presentations_before = [e for e in led.entries()
                                if e["kind"] == "presentation"]
        # unserializable presentation content fails mid-transaction, after
        # the close row insert
        try:
            led.revise_apply(
                {"outcome": "reject", "decision": "x",
                 "prereg_ref": "preregistration:1"},
                {"discoveries": [], "bad": object()},
                "notes")
            raise AssertionError("expected failure")
        except TypeError:
            pass
        led2 = Ledger(tmp_path / ".investigate")
        assert [e for e in led2.entries() if e["kind"] == "close"] == closes_before
        assert led2.meta("presentation") == meta_before
        assert [e for e in led2.entries()
                if e["kind"] == "presentation"] == presentations_before


class TestShareBoundary:
    """The self-contained viewer embedding must contain hostile payloads."""

    def test_share_embeds_hostile_payload_safely_and_locally(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        (tmp_path / "evil.json").write_text(json.dumps({
            "note": "</script><script>alert(1)</script>"}))
        assert run("ingest", "evil.json", "--type", "probe",
                   cwd=tmp_path).returncode == 0
        assert run("close", "--outcome", "reject", cwd=tmp_path).returncode == 0
        shared = run("share", cwd=tmp_path)
        assert shared.returncode == 0, shared.stderr
        mode = json.loads(shared.stdout)
        # local by default: no upload is attempted at all
        assert mode["mode"] == "local"
        html = (tmp_path / "investigation.html").read_text()
        hostile = "</script><script>alert(1)"
        assert hostile not in html, "payload broke out of the script element"
        start = html.index("JSON.parse(") + len("JSON.parse(")
        end = html.index(");</script>", start)
        embedded = json.loads(json.loads(html[start:end]))
        bundle = json.loads(
            (tmp_path / "investigation_bundle.json").read_text())
        assert embedded == bundle
        assert hostile.replace("<", "\\u003c") in html[start:end]


class TestImportVerificationDisclosure:
    """Manifest-absent bundles are accepted, with the gap never silent."""

    def test_manifest_absent_import_warns_and_succeeds(self, tmp_path):
        init_with_prereg(tmp_path, lock=True)
        assert run("close", "--outcome", "reject", cwd=tmp_path).returncode == 0
        source = tmp_path / "source"
        source.mkdir()
        run("export", "--out", str(source / "b.json"), cwd=tmp_path)
        bundle = json.loads((source / "b.json").read_text())
        bundle.pop("manifest", None)
        (source / "unsigned.json").write_text(json.dumps(bundle))
        dest = tmp_path / "dest"
        dest.mkdir()
        imported = run("import", str(source / "unsigned.json"), cwd=dest)
        assert imported.returncode == 0
        assert "not verified" in imported.stderr
        assert context(dest)["lifecycle"]["state"] == "closed"


class TestRedactionEdges:
    """clean_text covers assignment, token, path, and control shapes."""

    def test_redaction_shapes(self):
        from investigate.context import clean_text
        assert "SECRET_CANARY" not in clean_text(
            "api_key=SECRET_CANARY_0123456789 rest")
        assert "[REDACTED]" in clean_text("token: ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ12")
        assert "[REDACTED]" in clean_text("key sk_ABCDEFGHIJKLMNOPQRSTUVWX")
        assert "[PATH]" in clean_text("see /Users/alice/private/thing")
        assert "[PATH]" in clean_text("see /var/log/x and /etc/passwd")
        assert "\x00" not in clean_text("ctrl\x00chars\x01")
        assert clean_text(None) == ""
        assert clean_text(0) == "0"
        assert clean_text(False) == "False"


class TestViewerPublication:
    """The generic viewer served by GitHub Pages must stay in sync with the
    packaged copy (share links point at docs/viewer/view.html)."""

    def test_published_viewer_matches_packaged_copy(self):
        import investigate
        from pathlib import Path as _P
        pkg = _P(investigate.__file__).parent / "viewer" / "view.html"
        published = _P(__file__).resolve().parent.parent / "docs" / "viewer" / "view.html"
        assert pkg.is_file() and published.is_file()
        assert pkg.read_bytes() == published.read_bytes(), (
            "docs/viewer/view.html differs from src/investigate/viewer/view.html; "
            "publish them together (Pages serves docs/)")
        html = published.read_text()
        assert "investigate import" in html and "Made with" in html
        assert "continue from" not in html  # digest-only pointer removed
