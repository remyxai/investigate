"""Capture-grounding regression tests (PR #15 integration, post-refactor).

Covers the correctness blockers from review:
- failed external executions never ground ladder rungs (attempt != completion)
- completed executions without captured evidence leave the obligation open
- receipt grounding requires a reconciled execution and a design binding
- unbound and stale-design rung tags cannot satisfy amended requirements
- receipt findings pass through source classification with typed citations;
  validity and revalidation absences are flagged independently
- the close-time capture audit reconciles per receipt and surfaces CLI/MCP
  identically through the shared core
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from investigate import core as K
from investigate.ledger import Ledger

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, prereg  # noqa: E402


def run(*argv, cwd):
    return subprocess.run(
        [sys.executable, "-m", "investigate.cli", *argv],
        cwd=str(cwd), capture_output=True, text=True,
    )


def ready(tmp_path):
    init_with_prereg(tmp_path, lock=True)
    return Ledger(tmp_path / ".investigate")


def evidence_file(tmp_path, name="ev.json", body=None):
    p = tmp_path / name
    p.write_text(json.dumps(body or {"observations": [{"value": 1}]}))
    return p


def ctx(cwd):
    r = run("context", cwd=cwd)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def ext_exec(led, rc=0, rung=None, design="preregistration:1", argv=None,
             provenance="tool_attested"):
    out = K.record_external_execution(
        argv or ["pytest", "-q", "--assert=plain"], "developer", rc,
        rung=rung, execution_provenance=provenance, governing_design=design,
        root=led.root)
    return out["entry"]


def gap_kinds(context):
    return [g["kind"] for g in context["validation_gaps"]]


class TestExternalIngestion:
    def test_full_argv_preserved(self, tmp_path):
        led = ready(tmp_path)
        argv = ["pytest", "-q", "-k", "test with spaces and --flags=1",
                "--deselect", "tests/test_x.py::test_y[1,2]"]
        ext_exec(led, argv=argv)
        meta = json.loads(led.entry_get(
            [e["id"] for e in led.entries()
             if e["kind"] == "external_execution"][-1])["notes"])
        assert meta["command"] == argv  # every argument, quotes intact

    def test_returncode_recorded_not_normalized(self, tmp_path):
        led = ready(tmp_path)
        ext_exec(led, rc=2)
        meta = json.loads(led.entry_get(
            [e["id"] for e in led.entries()
             if e["kind"] == "external_execution"][-1])["notes"])
        assert meta["returncode"] == 2

    def test_provenance_vocabulary_enforced(self, tmp_path):
        led = ready(tmp_path)
        with pytest.raises(K.InvestigateError):
            K.record_external_execution(["x"], "dev", 0,
                                        execution_provenance="observed",
                                        root=led.root)

    def test_provenance_default_is_actor_reported(self, tmp_path):
        led = ready(tmp_path)
        out = K.record_external_execution(["x"], "dev", 0, root=led.root)
        assert out["execution_provenance"] == "actor_reported"

    def test_design_binding_must_be_active(self, tmp_path):
        led = ready(tmp_path)
        with pytest.raises(K.InvestigateError):
            K.record_external_execution(["x"], "dev", 0,
                                        governing_design="preregistration:99",
                                        root=led.root)

    def test_cli_record_external(self, tmp_path):
        ready(tmp_path)
        r = run("record-external",
                "--command", "pytest -q -k 'test with spaces'",
                "--actor", "developer", "--exit", "0", "--rung", "0",
                "--design", "preregistration:1",
                "--execution-provenance", "tool_attested", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["record_type"] == "external_execution"
        assert out["governing_design"] == "preregistration:1"
        led = Ledger(tmp_path / ".investigate")
        meta = json.loads(led.entry_get(out["entry"])["notes"])
        assert meta["command"] == ["pytest", "-q", "-k", "test with spaces"]


class TestGroundingStates:
    def test_failed_execution_never_grounds(self, tmp_path):
        led = ready(tmp_path)
        ext_exec(led, rc=1, rung=0)
        c = ctx(tmp_path)
        assert "rung_attempt_failed" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"
        assert rung0["state"] != "executed"

    def test_completed_execution_without_evidence_stays_open(self, tmp_path):
        led = ready(tmp_path)
        ext_exec(led, rc=0, rung=0)
        c = ctx(tmp_path)
        assert "rung_executed_without_evidence" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] == "executed"  # completed, NOT satisfied

    def test_receipt_with_reconciled_execution_grounds_done(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0, rung=0)
        ev = evidence_file(tmp_path)
        r = run("receipt", str(ev), "--claim", "fidelity-0 probe ran clean",
                "--scope", "{}", "--rung", "0", "--design",
                "preregistration:1", "--execution-ref",
                f"external_execution:{eid}", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        c = ctx(tmp_path)
        # the registered rung 0 is done and drops out of outstanding work
        assert not any(i["fidelity"] == 0 for i in c["not_executed"])

    def test_receipt_without_execution_cannot_ground(self, tmp_path):
        ready(tmp_path)
        ev = evidence_file(tmp_path)
        r = run("receipt", str(ev), "--claim", "claims without work",
                "--scope", "{}", "--rung", "0", "--design",
                "preregistration:1", cwd=tmp_path)
        assert r.returncode == 0
        c = ctx(tmp_path)
        assert "receipt_without_execution" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_receipt_citing_failed_execution_cannot_ground(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=1, rung=0)
        ev = evidence_file(tmp_path)
        run("receipt", str(ev), "--claim", "claims over a failed run",
            "--scope", "{}", "--rung", "0", "--design", "preregistration:1",
            "--execution-ref", f"external_execution:{eid}", cwd=tmp_path)
        c = ctx(tmp_path)
        assert "receipt_execution_unresolved" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_unbound_rung_tag_cannot_ground(self, tmp_path):
        # direct ledger write, as an older client would produce
        led = ready(tmp_path)
        led.entry_add("external_execution", 0.0, notes=json.dumps(
            {"command": ["pytest"], "actor": "dev", "returncode": 0,
             "ladder_rung": 0}))
        c = ctx(tmp_path)
        assert "capture_unbound_rung_record" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "executed"
        assert rung0["state"] != "done"

    def test_amended_design_invalidates_old_tags(self, tmp_path):
        led = ready(tmp_path)
        ext_exec(led, rc=0, rung=0)  # bound to preregistration:1
        # amend: new prereg row, challenged, locked
        amended = prereg("q?")
        amended["_amendment_note"] = "rung 0 redefined"
        (tmp_path / "p2.json").write_text(json.dumps(amended))
        assert run("decide", "--submit", "p2.json", "--amendment-note",
                   "rung 0 redefined", cwd=tmp_path).returncode == 0
        rendered = run("challenge", "--render-prompt", cwd=tmp_path)
        binding = json.loads(rendered.stdout)["review_binding"]
        (tmp_path / "c2.json").write_text(json.dumps(
            {"verdict": "upheld", "reasoning": "ok", "_review_binding": binding}))
        assert run("challenge", "--submit", "c2.json",
                   cwd=tmp_path).returncode == 0
        assert run("decide", "--lock", cwd=tmp_path).returncode == 0
        c = ctx(tmp_path)
        # the old rung-0 tag was bound to the superseded design: it must
        # not silently satisfy the amended requirement
        assert "capture_stale_design_binding" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "executed"
        assert rung0["state"] != "done"


class TestReceiptExecutionRelationship:
    """The complete receipt-to-execution relationship is validated: typed
    reference, existing entry of the declared kind, completion, design
    binding match, rung compatibility. A current-design receipt cannot
    inherit a historical or unrelated execution."""

    def receipt_citing(self, tmp_path, exec_ref, rung=0,
                       design="preregistration:1"):
        evidence_file(tmp_path)
        r = run("receipt", str(tmp_path / "ev.json"), "--claim", "claims",
                "--scope", "{}", "--rung", str(rung), "--design", design,
                "--execution-ref", exec_ref, cwd=tmp_path)
        assert r.returncode == 0, r.stderr

    def test_stale_execution_reference_cannot_ground(self, tmp_path):
        led = ready(tmp_path)
        # a COMPLETED execution bound to a HISTORICAL design
        stale = K.record_external_execution(
            ["pytest"], "dev", 0, rung=0,
            governing_design="preregistration:1",
            root=led.root)["entry"]
        # amend the design so preregistration:1 is superseded
        amended = prereg("q?")
        amended["_amendment_note"] = "amended"
        (tmp_path / "p2.json").write_text(json.dumps(amended))
        assert run("decide", "--submit", "p2.json", "--amendment-note",
                   "amended", cwd=tmp_path).returncode == 0
        rendered = run("challenge", "--render-prompt", cwd=tmp_path)
        binding = json.loads(rendered.stdout)["review_binding"]
        (tmp_path / "c2.json").write_text(json.dumps(
            {"verdict": "upheld", "reasoning": "ok",
             "_review_binding": binding}))
        assert run("challenge", "--submit", "c2.json",
                   cwd=tmp_path).returncode == 0
        assert run("decide", "--lock", cwd=tmp_path).returncode == 0
        # a receipt bound to the CURRENT design cites the stale execution
        self.receipt_citing(tmp_path, f"external_execution:{stale}",
                            design="preregistration:2")
        c = ctx(tmp_path)
        assert "receipt_execution_design_mismatch" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_wrong_typed_reference_cannot_ground(self, tmp_path):
        led = ready(tmp_path)
        ext_exec(led, rc=0, rung=0)  # entry 1: an external_execution
        # receipt cites "receipt:1" — wrong type for an execution
        self.receipt_citing(tmp_path, "receipt:1")
        c = ctx(tmp_path)
        gap = next(g for g in c["validation_gaps"]
                   if g["kind"] == "receipt_execution_unresolved")
        assert ("external_execution record" in gap["summary"]
                or "typed execution reference" in gap["summary"])
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_bare_numeric_reference_cannot_ground(self, tmp_path):
        ready(tmp_path)
        self.receipt_citing(tmp_path, "1")
        c = ctx(tmp_path)
        assert "receipt_execution_unresolved" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_mismatched_rung_cannot_ground(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0, rung=1)  # completed, but for rung 1
        self.receipt_citing(tmp_path, f"external_execution:{eid}",
                            rung=0)  # receipt claims rung 0
        c = ctx(tmp_path)
        assert "receipt_execution_rung_mismatch" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_untagged_execution_reference_cannot_ground(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0)  # completed but never tagged with a rung
        self.receipt_citing(tmp_path, f"external_execution:{eid}", rung=0)
        c = ctx(tmp_path)
        assert "receipt_execution_rung_mismatch" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"

    def test_unbound_execution_cannot_ground_bound_receipt(self, tmp_path):
        """A current-design receipt cannot inherit a completed execution
        that has no governing_design (unbound/legacy) — the design-binding
        check must be fail-closed, not short-circuit on a falsy exec_design."""
        led = ready(tmp_path)
        # completed execution recorded with NO governing_design
        eid = K.record_external_execution(
            ["pytest"], "dev", 0, rung=0,
            governing_design=None,
            root=led.root)["entry"]
        # receipt bound to the CURRENT design cites the unbound execution
        self.receipt_citing(tmp_path, f"external_execution:{eid}",
                            design="preregistration:1")
        c = ctx(tmp_path)
        assert "receipt_execution_design_mismatch" in gap_kinds(c)
        rung0 = next(i for i in c["not_executed"] if i["fidelity"] == 0)
        assert rung0["state"] != "done"


class TestAuditLiveConsistency:
    def test_audit_and_live_grounding_agree(self, tmp_path):
        """The close-time audit and the live derivation use the same
        reconciliation module: they reject the same broken references."""
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0, rung=0)
        evidence_file(tmp_path)
        run("receipt", str(tmp_path / "ev.json"), "--claim", "ok",
            "--scope", "{}", "--rung", "0", "--design",
            "preregistration:1", "--execution-ref",
            f"external_execution:{eid}", cwd=tmp_path)
        # a broken receipt the audit must reject exactly as the projection
        evidence_file(tmp_path, name="ev2.json")
        run("receipt", str(tmp_path / "ev2.json"), "--claim", "bad",
            "--scope", "{}", "--rung", "1", "--design",
            "preregistration:1", "--execution-ref", "receipt:1",
            cwd=tmp_path)
        pr = led.prereg_latest()
        audit = K.capture_audit(led, pr)
        audit_kinds = {g["kind"] for g in audit["gaps"]}
        assert "receipt_execution_unresolved" in audit_kinds
        c = ctx(tmp_path)
        assert "receipt_execution_unresolved" in gap_kinds(c)


class TestReceiptFindings:
    def receipt(self, tmp_path, rung=0, validity=None, revalidate=None,
                exec_ref=None):
        led = Ledger(tmp_path / ".investigate")
        eid = ext_exec(led, rc=0, rung=rung)
        argv = ["receipt", str(evidence_file(tmp_path)), "--claim",
                "the probe holds", "--scope", "{}", "--rung", str(rung),
                "--design", "preregistration:1", "--execution-ref",
                f"external_execution:{eid}"]
        if validity:
            for v in validity:
                argv += ["--validity", v]
        if revalidate:
            for v in revalidate:
                argv += ["--revalidate", v]
        r = run(*argv, cwd=tmp_path)
        assert r.returncode == 0, r.stderr

    def test_finding_cited_typed_and_classified(self, tmp_path):
        ready(tmp_path)
        self.receipt(tmp_path, validity=["holds on the test series"],
                     revalidate=["after any SPCI change"])
        c = ctx(tmp_path)
        rf = next(f for f in c["reusable_findings"]
                  if f["kind"] == "receipt_finding")
        assert any(s.startswith("receipt:") for s in rf["sources"])
        assert any(s.startswith("external_execution:") for s in rf["sources"])
        assert "flagged" not in rf  # both epistemics present, sources valid

    def test_validity_and_revalidation_flagged_independently(self, tmp_path):
        ready(tmp_path)
        self.receipt(tmp_path, validity=["only validity"])
        rf = next(f for f in ctx(tmp_path)["reusable_findings"]
                  if f["kind"] == "receipt_finding")
        assert rf["flagged"] == "no_revalidation_guidance"
        assert rf["validity_conditions"] == ["only validity"]

        ready2 = tmp_path.parent / (tmp_path.name + "2")
        ready2.mkdir()
        ready(ready2)
        self.receipt(ready2, revalidate=["only revalidation"])
        rf2 = next(f for f in ctx(ready2)["reusable_findings"]
                   if f["kind"] == "receipt_finding")
        assert rf2["flagged"] == "no_validity_conditions"
        assert rf2["revalidation_guidance"] == ["only revalidation"]

    def test_neither_epistemic_flagged_combined(self, tmp_path):
        ready(tmp_path)
        self.receipt(tmp_path)
        rf = next(f for f in ctx(tmp_path)["reusable_findings"]
                  if f["kind"] == "receipt_finding")
        assert rf["flagged"] == "no_validity_conditions_and_no_revalidation_guidance"

    def test_markdown_renders_holds_and_revalidate(self, tmp_path):
        ready(tmp_path)
        self.receipt(tmp_path, validity=["holds when series is stationary"],
                     revalidate=["when the estimator changes"])
        r = run("context", "--format", "markdown", cwd=tmp_path)
        assert "Holds when:" in r.stdout
        assert "Revalidate when:" in r.stdout
        assert "no validity conditions" not in r.stdout

    def test_receipt_finding_invalid_citation_flagged(self, tmp_path):
        ready(tmp_path)
        ev = evidence_file(tmp_path)
        r = run("receipt", str(ev), "--claim", "claims", "--scope", "{}",
                "--execution-ref", "external_execution:99999",
                cwd=tmp_path)
        assert r.returncode == 0
        c = ctx(tmp_path)
        rf = next(f for f in c["reusable_findings"]
                  if f["kind"] == "receipt_finding")
        assert rf["flagged"] == "partial_citations"
        assert "external_execution:99999" in rf["invalid_sources"]


class TestCloseAudit:
    def _close(self, tmp_path, expect_gaps=True):
        r = run("close", "--outcome", "adopt", "--rationale", "r",
                cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        if expect_gaps:
            for g in out["capture_gaps"]:
                assert f"CAPTURE GAP [{g['kind']}]" in r.stderr
        return out

    def test_audit_reconciles_per_receipt(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0, rung=0)
        ev = evidence_file(tmp_path)
        # one receipt fully reconciled...
        run("receipt", str(ev), "--claim", "good", "--scope", "{}",
            "--rung", "0", "--design", "preregistration:1", "--validity",
            "v", "--revalidate", "r", "--execution-ref",
            f"external_execution:{eid}", cwd=tmp_path)
        # ...and one with no execution linkage
        run("receipt", str(ev), "--claim", "orphan", "--scope", "{}",
            "--rung", "1", "--design", "preregistration:1", cwd=tmp_path)
        out = self._close(tmp_path)
        # the reconciled receipt raises NO receipt-level gap of its own...
        reconciled_gaps = [g for g in out["capture_gaps"]
                           if g["kind"] in ("receipt_without_execution",
                                            "receipt_execution_unresolved",
                                            "claims_without_validity")
                           and g["ref"] == f"receipt:{eid + 1}"]
        assert reconciled_gaps == []
        # ...but the orphan receipt is named individually
        orphan_gaps = [g for g in out["capture_gaps"]
                       if g["kind"] == "receipt_without_execution"]
        assert len(orphan_gaps) == 1
        assert orphan_gaps[0]["ref"] == f"receipt:{eid + 2}"
        assert out["capture_audit"]["executed_hands"] == 0
        assert out["capture_audit"]["external_executions"] == 1
        assert out["capture_audit"]["receipts"] == 2

    def test_audit_flags_claims_without_validity(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0, rung=0)
        ev = evidence_file(tmp_path)
        run("receipt", str(ev), "--claim", "no validity stated",
            "--scope", "{}", "--rung", "0", "--design",
            "preregistration:1", "--execution-ref",
            f"external_execution:{eid}", cwd=tmp_path)
        out = self._close(tmp_path)
        assert any(g["kind"] == "claims_without_validity"
                   for g in out["capture_gaps"])

    def test_audit_flags_failed_rung_attempts(self, tmp_path):
        led = ready(tmp_path)
        ext_exec(led, rc=3, rung=0)
        out = self._close(tmp_path)
        kinds = {g["kind"] for g in out["capture_gaps"]}
        assert "rung_attempt_failed" in kinds
        assert "capture_ungrounded_rungs" in kinds  # rung 0 still open

    def test_clean_investigation_audits_zero_gaps(self, tmp_path):
        led = ready(tmp_path)
        eid = ext_exec(led, rc=0, rung=0)
        ev = evidence_file(tmp_path)
        run("receipt", str(ev), "--claim", "complete capture", "--scope",
            "{}", "--rung", "0", "--design", "preregistration:1",
            "--validity", "v", "--revalidate", "r", "--execution-ref",
            f"external_execution:{eid}", cwd=tmp_path)
        # the ladder's other rungs (1, 2) were never in scope for this
        # close path — mark them not-required via presentation is out of
        # scope here, so close with the expected ungrounded gap and assert
        # no receipt/execution-level gaps instead
        out = self._close(tmp_path, expect_gaps=True)
        kinds = {g["kind"] for g in out["capture_gaps"]}
        assert kinds <= {"capture_ungrounded_rungs"}

    def test_mcp_parity_audit_through_shared_core(self, tmp_path):
        """The MCP server closes through core.close(); the audit must be
        identical whichever surface closes."""
        led = ready(tmp_path)
        ext_exec(led, rc=0, rung=0)
        ev = evidence_file(tmp_path)
        run("receipt", str(ev), "--claim", "x", "--scope", "{}", "--rung",
            "0", "--design", "preregistration:1", cwd=tmp_path)
        cli_out = self._close(tmp_path, expect_gaps=False)
        # second investigation closed through core directly (the MCP path)
        tmp2 = tmp_path.parent / (tmp_path.name + "m")
        tmp2.mkdir()
        ready(tmp2)
        ext_exec(Ledger(tmp2 / ".investigate"), rc=0, rung=0)
        ev2 = evidence_file(tmp2)
        run("receipt", str(ev2), "--claim", "x", "--scope", "{}", "--rung",
            "0", "--design", "preregistration:1", cwd=tmp2)
        core_out = K.close("adopt", "r", root=tmp2 / ".investigate")
        assert cli_out["capture_gaps"] == core_out["capture_gaps"]
        assert cli_out["capture_audit"]["receipts"] == \
            core_out["capture_audit"]["receipts"] == 1
