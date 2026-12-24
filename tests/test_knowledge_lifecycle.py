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
        # Apply A's claim to B's first decision (using stable LC identity)
        r = run("apply",
                "--claim", f"{lc_claim_id}:{lc_claim_ver}",
                "--decision", "d_design_lock",
                "--applicability", "applicable",
                "--rationale", "same estimator config; validity conditions hold",
                "--influenced", "reused coverage measurement without re-running",
                "--revalidation", "on estimator config change",
                cwd=inv_b)
        assert r.returncode == 0, r.stderr
        app_out = json.loads(r.stdout)
        assert app_out["cross_investigation"] is True
        # B captures its own complementary observation
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "reproducibility",
                cwd=inv_b)
        assert r.returncode == 0
        exec_b = json.loads(r.stdout)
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
        # Close and export B
        run("close", "--outcome", "adopt", "--rationale", "reproducibility confirmed",
            cwd=inv_b)
        dest_b = tmp_path / "lc_b"
        r = run("export-lc", "--dest", str(dest_b), cwd=inv_b)
        assert r.returncode == 0, r.stderr
        summary_b = json.loads(r.stdout)
        assert summary_b["validation_problems"] == [], summary_b
        # B's store should have knowledge_application referencing A's claim
        store_b = Contract(dest_b)
        apps = store_b.all("knowledge_application")
        assert len(apps) >= 1
        assert apps[0]["knowledge_claim_id"] == lc_claim_id
        # B's observations and claims are present
        assert len(store_b.all("observation")) >= 1
        assert len(store_b.all("knowledge_claim")) >= 1

    def test_capture_validates_intervention_ref(self, tmp_path):
        """observe with an invalid intervention_ref is refused."""
        init_with_prereg(tmp_path, lock=True)
        r = run("observe", "42",
                "--property", "x", "--conditions", "c",
                "--instrument", "i",
                "--intervention-ref", "direct_execution:99999",
                cwd=tmp_path)
        assert r.returncode != 0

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
        r = run("observe", "1", "--property", "x", "--conditions", "c",
                "--instrument", "i", cwd=tmp_path)
        obs = json.loads(r.stdout)
        r = run("claim", "finding",
                "--type", "scoped_finding",
                "--sources", f"observation:{obs['entry']}",
                "--applicability", "a", "--exclusions", "e",
                "--supersedes", "99999",
                cwd=tmp_path)
        assert r.returncode != 0
        assert "does not exist" in r.stderr
