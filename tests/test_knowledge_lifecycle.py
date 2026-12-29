"""Cross-investigation knowledge lifecycle test.

Investigation A captures a finding. Investigation B consumes A's portable
knowledge, records an application, captures a complementary finding, and
exports. The resulting store includes both investigations' contributions
with traceable relationships.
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


class TestCrossInvestigation:
    """Two investigations: A produces knowledge, B consumes and extends it."""

    def test_cross_investigation_lifecycle(self, tmp_path):
        # === Investigation A: establish a finding ===
        inv_a = tmp_path / "inv_a"
        inv_a.mkdir()
        init_with_prereg(inv_a, lock=True)
        # Execute and observe
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "measured",
                cwd=inv_a)
        assert r.returncode == 0, r.stderr
        exec_out = json.loads(r.stdout)
        r = run("observe", "0.873",
                "--property", "coverage",
                "--conditions", "seed=42, n=150",
                "--instrument", "bootstrap_ci benchmark",
                "--scope", "single seed, 150 points",
                "--intervention-ref", f"direct_execution:{exec_out['entry']}",
                cwd=inv_a)
        assert r.returncode == 0, r.stderr
        obs_out = json.loads(r.stdout)
        # Capture a claim
        r = run("claim", "Coverage is 87.3% on seed 42",
                "--type", "scoped_finding",
                "--category", "empirical",
                "--sources", f"observation:{obs_out['entry']}",
                "--scope", "single seed, 150 points",
                "--claim-scope", "coverage under this config",
                "--applicability", "binary outcomes, Se=0.95 Sp=0.90",
                "--exclusions", "other seeds; other hardware",
                cwd=inv_a)
        assert r.returncode == 0, r.stderr
        claim_a = json.loads(r.stdout)
        # Close and export
        run("close", "--outcome", "adopt", "--rationale", "finding established",
            cwd=inv_a)
        dest_a = tmp_path / "lc_a"
        r = run("export-lc", "--dest", str(dest_a), cwd=inv_a)
        assert r.returncode == 0, r.stderr
        summary_a = json.loads(r.stdout)
        assert summary_a["validation_problems"] == [], summary_a
        # Identify the LC claim ID for cross-reference
        store_a = Contract(dest_a)
        claims_a = store_a.all("knowledge_claim")
        assert len(claims_a) >= 1
        lc_claim_id = claims_a[0]["id"]
        lc_claim_ver = claims_a[0]["version"]

        # === Investigation B: consume A's knowledge ===
        inv_b = tmp_path / "inv_b"
        inv_b.mkdir()
        init_with_prereg(inv_b, lock=True)
        # B executes its own work (creates a decision entry)
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "reproducibility",
                cwd=inv_b)
        assert r.returncode == 0
        exec_b = json.loads(r.stdout)
        # B captures an observation from its execution
        r = run("observe", "true",
                "--property", "seeded_reproducibility",
                "--conditions", "seed=42, 3 runs, 2 processes",
                "--instrument", "reproducibility_check.py",
                "--scope", "Linux Python 3.10 NumPy 1.26",
                "--intervention-ref", f"direct_execution:{exec_b['entry']}",
                cwd=inv_b)
        assert r.returncode == 0
        obs_b = json.loads(r.stdout)
        # B captures a complementary (not superseding) claim
        r = run("claim", "Vectorized binomial is bit-identical across re-seeded calls",
                "--type", "scoped_finding",
                "--category", "empirical",
                "--sources", f"observation:{obs_b['entry']}",
                "--scope", "Linux Python 3.10 NumPy 1.26, seed=42",
                "--claim-scope", "seeded reproducibility of vectorized approach",
                "--applicability", "fixed seed, same Python/NumPy version",
                "--exclusions", "cross-version identity unverified",
                cwd=inv_b)
        assert r.returncode == 0
        # Apply A's claim to B's investigation using a recorded decision
        r_dec = run("decide-apply", "Assess whether A's coverage finding applies here",
                     cwd=inv_b)
        assert r_dec.returncode == 0, r_dec.stderr
        b_decision_id = json.loads(r_dec.stdout)["id"]
        r = run("apply",
                "--claim", f"{lc_claim_id}:{lc_claim_ver}",
                "--decision", b_decision_id,
                "--applicability", "applicable",
                "--rationale", "same estimator config; validity conditions hold",
                "--influenced", "reused coverage measurement without re-running",
                "--revalidation", "on estimator config change",
                cwd=inv_b)
        assert r.returncode == 0, r.stderr
        app_out = json.loads(r.stdout)
        assert app_out["cross_investigation"] is True
        # Close and export B, INCLUDING A's portable store to resolve
        # cross-investigation claim refs (no suppression — actual resolution)
        run("close", "--outcome", "adopt", "--rationale", "reproducibility confirmed",
            cwd=inv_b)
        dest_b = tmp_path / "lc_b"
        r = run("export-lc", "--dest", str(dest_b),
                "--include-bundle", str(dest_a), cwd=inv_b)
        assert r.returncode == 0, r.stderr
        summary_b = json.loads(r.stdout)
        assert summary_b["validation_problems"] == [], summary_b
        assert summary_b.get("imported_external_records", 0) > 0
        # Reopen the combined store in a fresh process and validate
        store_b = Contract(dest_b)
        problems = store_b.validate()
        assert problems == [], f"combined store has integrity issues: {problems}"
        # B's store includes A's claim (resolved, not suppressed)
        claims = store_b.all("knowledge_claim")
        claim_ids = {c["id"] for c in claims}
        assert lc_claim_id in claim_ids, \
            f"A's claim {lc_claim_id} not found in combined store"
        # B's application references A's claim and validates
        apps = store_b.all("knowledge_application")
        assert len(apps) >= 1
        assert apps[0]["knowledge_claim_id"] == lc_claim_id
        # Both investigations' observations are present
        assert len(store_b.all("observation")) >= 2  # A's + B's
        # Both investigations' claims are present
        assert len(claims) >= 2  # A's + B's

    def test_capture_validates_intervention_ref(self, tmp_path):
        """observe with an invalid intervention_ref is refused."""
        init_with_prereg(tmp_path, lock=True)
        r = run("observe", "42",
                "--property", "x", "--conditions", "c",
                "--instrument", "i",
                "--intervention-ref", "direct_execution:99999",
                cwd=tmp_path)
        assert r.returncode != 0

    def test_observe_requires_intervention_ref(self, tmp_path):
        """observe without --intervention-ref is refused."""
        init_with_prereg(tmp_path, lock=True)
        r = run("observe", "42",
                "--property", "x", "--conditions", "c",
                "--instrument", "i",
                cwd=tmp_path)
        assert r.returncode != 0
        assert "intervention_ref" in r.stderr

    def test_cross_ref_without_bundle_reports_unresolved(self, tmp_path):
        """Exporting B without A's bundle should report the unresolved
        claim application (not silently succeed). Uses a valid recorded
        decision so the test isolates the MISSING CLAIM, not the decision."""
        inv_a = tmp_path / "a"; inv_a.mkdir()
        init_with_prereg(inv_a, lock=True)
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "x", cwd=inv_a)
        exec_a = json.loads(r.stdout)
        run("observe", "1", "--property", "x", "--conditions", "c",
            "--instrument", "i", "--scope", "s",
            "--intervention-ref", f"direct_execution:{exec_a['entry']}",
            cwd=inv_a)
        run("claim", "finding A", "--type", "scoped_finding",
            "--sources", "observation:2", "--applicability", "a",
            "--exclusions", "e", cwd=inv_a)
        run("close", "--outcome", "adopt", "--rationale", "done", cwd=inv_a)
        dest_a = tmp_path / "lc_a"
        run("export-lc", "--dest", str(dest_a), cwd=inv_a)
        store_a = Contract(dest_a)
        lc_id = store_a.all("knowledge_claim")[0]["id"]
        # B references A's claim with a VALID recorded decision
        inv_b = tmp_path / "b"; inv_b.mkdir()
        init_with_prereg(inv_b, lock=True)
        r_dec = run("decide-apply", "assess A's finding", cwd=inv_b)
        assert r_dec.returncode == 0
        b_decision = json.loads(r_dec.stdout)["id"]
        run("apply", "--claim", f"{lc_id}:1", "--decision", b_decision,
            "--applicability", "applicable", "--rationale", "test",
            "--influenced", "reused", "--revalidation", "on change", cwd=inv_b)
        run("close", "--outcome", "adopt", "--rationale", "done", cwd=inv_b)
        # Export WITHOUT including A's bundle
        dest_b = tmp_path / "lc_b"
        r = run("export-lc", "--dest", str(dest_b), cwd=inv_b)
        # Export must fail (nonzero): the unresolved application prevents
        # a complete export
        assert r.returncode != 0, \
            "export without the referenced bundle should fail"

    def test_incorrect_claim_version_fails(self, tmp_path):
        """Referencing a claim with the wrong version should produce a
        validation problem in the combined store."""
        inv_a = tmp_path / "a"; inv_a.mkdir()
        init_with_prereg(inv_a, lock=True)
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "x", cwd=inv_a)
        exec_a = json.loads(r.stdout)
        run("observe", "1", "--property", "x", "--conditions", "c",
            "--instrument", "i",
            "--intervention-ref", f"direct_execution:{exec_a['entry']}",
            cwd=inv_a)
        run("claim", "finding A v1", "--type", "scoped_finding",
            "--sources", "observation:2", "--applicability", "a",
            "--exclusions", "e", cwd=inv_a)
        run("close", "--outcome", "adopt", "--rationale", "done", cwd=inv_a)
        dest_a = tmp_path / "lc_a"
        run("export-lc", "--dest", str(dest_a), cwd=inv_a)
        store_a = Contract(dest_a)
        lc_id = store_a.all("knowledge_claim")[0]["id"]
        # B references A's claim with WRONG version (99 instead of 1)
        inv_b = tmp_path / "b"; inv_b.mkdir()
        init_with_prereg(inv_b, lock=True)
        r_dec = run("decide-apply", "assess A's finding", cwd=inv_b)
        b_decision = json.loads(r_dec.stdout)["id"]
        run("apply", "--claim", f"{lc_id}:99", "--decision", b_decision,
            "--applicability", "applicable", "--rationale", "test",
            "--influenced", "reused", "--revalidation", "on change", cwd=inv_b)
        run("close", "--outcome", "adopt", "--rationale", "done", cwd=inv_b)
        # Export WITH A's bundle (the claim resolves, but version is wrong)
        dest_b = tmp_path / "lc_b"
        r = run("export-lc", "--dest", str(dest_b),
                "--include-bundle", str(dest_a), cwd=inv_b)
        summary = json.loads(r.stdout)
        # The claim-version mismatch should appear in validation
        version_problem = any("version" in p and "does not match" in p
                              for p in summary.get("validation_problems", []))
        assert r.returncode == 3 or version_problem, \
            f"wrong claim version should be detected: {summary}"

    def test_claim_requires_sources(self, tmp_path):
        """claim without --sources is refused."""
        init_with_prereg(tmp_path, lock=True)
        r = run("claim", "finding without evidence",
                "--type", "scoped_finding",
                "--applicability", "a", "--exclusions", "e",
                cwd=tmp_path)
        assert r.returncode != 0

    def test_claim_supersession_validates_target(self, tmp_path):
        """--supersedes pointing to a nonexistent entry is refused."""
        init_with_prereg(tmp_path, lock=True)
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "x", cwd=tmp_path)
        exec_out = json.loads(r.stdout)
        r = run("observe", "1", "--property", "x", "--conditions", "c",
                "--instrument", "i",
                "--intervention-ref", f"direct_execution:{exec_out['entry']}",
                cwd=tmp_path)
        obs = json.loads(r.stdout)
        r = run("claim", "finding",
                "--type", "scoped_finding",
                "--sources", f"observation:{obs['entry']}",
                "--applicability", "a", "--exclusions", "e",
                "--supersedes", "99999",
                cwd=tmp_path)
        assert r.returncode != 0
        assert "does not exist" in r.stderr


def test_malformed_source_refs_are_refused_at_capture(tmp_path):
    """`receipt:` (empty id) is a malformed record that never met capture
    requirements — refused here, not dangling in the store forever
    (supersession repairs history, not structure)."""
    init_with_prereg(tmp_path, lock=True)
    r = run("run", "--rung", "0", "--timeout", "5", "echo", "probe",
            cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    for bad in ("receipt:", "receipt:abc", "receipt:0", "receipt:-1", ":4",
                "typo:4", "evidence"):  # unsupported kind can never resolve
        res = run("claim", "--type", "scoped_finding", "--sources", bad,
                  "--applicability", "a", "--exclusions", "e",
                  "statement", cwd=tmp_path)
        assert res.returncode != 0, bad
        assert ("malformed source ref" in res.stderr
                or "unsupported source ref kind" in res.stderr), (bad, res.stderr)
    # a well-formed ref is accepted even when the entry does not exist
    # yet (unresolved state is the projection's job to report)
    ok = run("claim", "--type", "scoped_finding", "--sources", "receipt:99",
             "--applicability", "a", "--exclusions", "e",
             "future-ref claim", cwd=tmp_path)
    assert ok.returncode == 0, ok.stderr
    # and an unresolved future ref must NOT publish cleanly: export is
    # nonzero (dangling) until the referenced evidence exists
    r = run("close", "--outcome", "adopt", "--rationale", "r", cwd=tmp_path)
    exp = run("export-lc", "--dest", str(tmp_path / "lc_out"), cwd=tmp_path)
    assert exp.returncode != 0, \
        "a claim citing unavailable evidence must not export as clean"
    assert any("99" in p or "dangling" in p
               for p in json.loads(exp.stdout).get("validation_problems", []))
