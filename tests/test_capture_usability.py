"""Regression tests for/(capture usability).

`apply --decision` resolves decision references at capture —
canonical id, unique label, or LC identity; ambiguous/unknown refused with
alternatives. The ledger stores the stable decision id.

`receipt --instrument` must be an existing file path (digest
computed by the tool — caller-supplied file@sha refused) and `--scope`
must be a JSON object; both fail with actionable usage errors, not
library tracebacks.

Repros are drawn from the capture run .
"""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, run  # noqa: E402

from investigate.ledger import Ledger


def ready(tmp_path):
    init_with_prereg(tmp_path, lock=True)
    return Ledger(tmp_path / ".investigate")


def claim_and_decision(tmp_path, label="which backend to ship"):
    """Evidence-backed claim + one decision; returns (claim_entry, did)."""
    assert run("record-external", "--command", "echo x", "--actor",
               "developer", "--exit", "0", cwd=tmp_path).returncode == 0
    assert run("observe", "--property", "p", "--conditions", "c",
               "--instrument", "i", "--provenance", "tool_attested",
               "--intervention-ref", "external_execution:1", "1.0",
               cwd=tmp_path).returncode == 0
    assert run("claim", "--type", "scoped_finding", "finding statement",
               "--sources", "observation:2",
               "--applicability", "when the finding holds",
               "--exclusions", "when it does not",
               cwd=tmp_path).returncode == 0
    led = Ledger(tmp_path / ".investigate")
    claim_entry = led.db.execute(
        "SELECT id FROM entries WHERE kind='knowledge_claim' "
        "ORDER BY id DESC LIMIT 1").fetchone()["id"]
    out = run("decide-apply", label, cwd=tmp_path)
    assert out.returncode == 0, out.stderr
    did = json.loads(out.stdout)["id"]
    return claim_entry, did


APPLY_ARGS = ("--applicability", "applicable", "--rationale", "r",
              "--influenced", "i", "--revalidation", "reval")


def claim_and_decision_partial(tmp_path):
    """Evidence-backed claim, NO decision — returns the claim entry id."""
    assert run("record-external", "--command", "echo x", "--actor",
               "developer", "--exit", "0", cwd=tmp_path).returncode == 0
    assert run("observe", "--property", "p", "--conditions", "c",
               "--instrument", "i", "--provenance", "tool_attested",
               "--intervention-ref", "external_execution:1", "1.0",
               cwd=tmp_path).returncode == 0
    assert run("claim", "--type", "scoped_finding", "s",
               "--sources", "observation:2",
               "--applicability", "when it holds",
               "--exclusions", "when it does not",
               cwd=tmp_path).returncode == 0
    led = Ledger(tmp_path / ".investigate")
    return led.db.execute(
        "SELECT id FROM entries WHERE kind='knowledge_claim' "
        "ORDER BY id DESC LIMIT 1").fetchone()["id"]


class Test437DecisionReferenceResolution:
    def test_unique_label_resolves_to_canonical_id(self, tmp_path):
        ready(tmp_path)
        claim_entry, did = claim_and_decision(tmp_path)
        r = run("apply", "--claim", str(claim_entry),
                "--decision", "which backend to ship", *APPLY_ARGS,
                cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        meta = json.loads(r.stdout)
        assert meta["target_decision"] == did
        assert meta["target_decision_label"] == "which backend to ship"

    def test_decision_id_accepted_without_label_field(self, tmp_path):
        ready(tmp_path)
        claim_entry, did = claim_and_decision(tmp_path)
        r = run("apply", "--claim", str(claim_entry),
                "--decision", did, *APPLY_ARGS, cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        meta = json.loads(r.stdout)
        assert meta["target_decision"] == did
        assert "target_decision_label" not in meta

    def test_duplicate_label_refused_as_ambiguous(self, tmp_path):
        ready(tmp_path)
        claim_entry, _ = claim_and_decision(tmp_path, label="same label")
        assert run("decide-apply", "same label",
                   cwd=tmp_path).returncode == 0
        r = run("apply", "--claim", str(claim_entry),
                "--decision", "same label", *APPLY_ARGS, cwd=tmp_path)
        assert r.returncode == 3
        assert "ambiguous" in r.stderr
        assert "d_" in r.stderr  # lists the candidate ids

    def test_unknown_refusion_lists_alternatives(self, tmp_path):
        ready(tmp_path)
        claim_and_decision(tmp_path, label="recorded decision")
        led = Ledger(tmp_path / ".investigate")
        claim_entry = led.db.execute(
            "SELECT id FROM entries WHERE kind='knowledge_claim' "
            "ORDER BY id DESC LIMIT 1").fetchone()["id"]
        r = run("apply", "--claim", str(claim_entry),
                "--decision", "no such decision", *APPLY_ARGS, cwd=tmp_path)
        assert r.returncode == 3
        assert "no decision id or label" in r.stderr
        assert "recorded decision" in r.stderr  # alternative is named
        assert "decide-apply" in r.stderr

    def test_unknown_with_no_decisions_names_the_cause(self, tmp_path):
        ready(tmp_path)
        claim_entry = claim_and_decision_partial(tmp_path)
        r = run("apply", "--claim", str(claim_entry), "--decision", "ghost",
                *APPLY_ARGS, cwd=tmp_path)
        assert r.returncode == 3
        assert "none recorded yet" in r.stderr

    def test_lc_identity_accepted_verbatim_as_external(self, tmp_path):
        """Cross-investigation LC decision identities pass through WITHOUT
        local validation — they are external references, pending
        resolution at export time (against include-bundles), not unknown
        local refs. The record marks them as external so consumers can
        distinguish resolved from pending."""
        ready(tmp_path)
        claim_and_decision_partial(tmp_path)
        r = run("apply", "--claim", "lc_kc_inv_other_7",
                "--decision", "lc_dp_inv_other_3", *APPLY_ARGS,
                cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        meta = json.loads(r.stdout)
        assert meta["target_decision"] == "lc_dp_inv_other_3"
        assert meta.get("external_decision") is True

    def test_application_binds_for_export(self, tmp_path):
        """End-to-end: a label-captured application exports resolved (no
        unresolved_applications) — the Case C entry-13 failure mode."""
        pytest.importorskip(
            "learning_contract",
            reason="export-lc needs learning-contract; runs for real in "
                   "the lc-integration CI matrix")
        ready(tmp_path)
        claim_entry, _ = claim_and_decision(tmp_path)
        assert run("apply", "--claim", str(claim_entry),
                   "--decision", "which backend to ship", *APPLY_ARGS,
                   cwd=tmp_path).returncode == 0
        r = run("export-lc", "--dest", "lc_out", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        summary = json.loads(r.stdout)
        assert summary.get("unresolved_applications", []) == []


class Test439ReceiptArgumentContracts:
    def evidence(self, tmp_path):
        (tmp_path / "ev.json").write_text(json.dumps(
            {"runner": "test", "observations": []}))
        return "ev.json"

    def test_missing_instrument_file_is_usage_error(self, tmp_path):
        ready(tmp_path)
        ev = self.evidence(tmp_path)
        r = run("receipt", ev, "--claim", "c",
                "--scope", '{"store": "s"}',
                "--instrument", "measure.py@0ed2980f98f3efa0", cwd=tmp_path)
        assert r.returncode == 2
        assert "--instrument must be an existing file path" in r.stderr
        # caller-supplied digests are explicitly named as refused
        assert "Caller-supplied digests are not accepted" in r.stderr

    def test_missing_instrument_plain_name_is_usage_error(self, tmp_path):
        ready(tmp_path)
        ev = self.evidence(tmp_path)
        r = run("receipt", ev, "--claim", "c",
                "--scope", '{"store": "s"}',
                "--instrument", "no_such_file.py", cwd=tmp_path)
        assert r.returncode == 2
        assert "must be an existing file path" in r.stderr
        assert "Traceback" not in r.stderr

    def test_valid_instrument_hashes_to_name_at_sha16(self, tmp_path):
        ready(tmp_path)
        ev = self.evidence(tmp_path)
        (tmp_path / "query_set.json").write_text("{}")
        r = run("receipt", ev, "--claim", "c",
                "--scope", '{"store": "s"}',
                "--instrument", "query_set.json", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        want = hashlib.sha256(b"{}").hexdigest()[:16]
        assert f"query_set.json@{want}" in (tmp_path / "ev.receipt.yaml").read_text()

    def test_non_json_scope_is_usage_error(self, tmp_path):
        ready(tmp_path)
        ev = self.evidence(tmp_path)
        r = run("receipt", ev, "--claim", "c",
                "--scope", "store: campaign_knowledge, queries: 40",
                cwd=tmp_path)
        assert r.returncode == 2
        assert "--scope must be a JSON object" in r.stderr
        assert "Traceback" not in r.stderr

    def test_non_object_json_scope_is_usage_error(self, tmp_path):
        ready(tmp_path)
        ev = self.evidence(tmp_path)
        r = run("receipt", ev, "--claim", "c", "--scope", '[1, 2]',
                cwd=tmp_path)
        assert r.returncode == 2
        assert "got list" in r.stderr
