"""Tests for the decision-oriented context compiler."""
import json
import sys
from pathlib import Path

import pytest

from investigate.compiler import compile_knowledge, render_compiled_markdown
from investigate.registry import scan, index_store


def _make_registry_with_garak_claims(tmp_path):
    """Create a registry with claims mimicking the garak investigation."""
    store = tmp_path / "garak_lc"
    store.mkdir(parents=True)
    # Two COMPLEMENTARY findings (not superseding):
    # v1: statistical equivalence — what it establishes about distributions
    # v2: seeded reproducibility — what it establishes about determinism
    # Both should remain available; the compiler selects based on the decision.
    claims = [
        {"record_type": "knowledge_claim",
         "id": "lc_kc_inv_garak_11", "version": "1",
         "investigation_id": "inv_garak",
         "statement": "Vectorized binomial sampling gives the same bootstrap distribution, 282-14483x speedup",
         "knowledge_type": "scoped_finding",
         "category": "empirical",
         "authority_class": "encoded_behavior",
         "established_scope": "Linux x86_64, Python 3.10, NumPy 1.26.4, synthetic binary 20% hits",
         "claim_scope": "vectorized binomial perf and distributional equivalence on binary outcomes",
         "applicability_conditions": "binary {0,1} outcomes with the Se/Sp correction formula unchanged",
         "exclusion_conditions": "non-binary outcomes; other hardware/NumPy versions",
         "source_evidence_refs": ["lc_obs_inv_garak_10"],
         "derivation_method": "investigation",
         "adjudication_status": "unadjudicated"},
        {"record_type": "knowledge_claim",
         "id": "lc_kc_inv_garak_12", "version": "1",
         "investigation_id": "inv_garak",
         "statement": "Vectorized binomial is bit-identical across re-seeded calls; existing impl is LESS reproducible",
         "knowledge_type": "scoped_finding",
         "category": "empirical",
         "authority_class": "encoded_behavior",
         "established_scope": "Linux x86_64, Python 3.10, NumPy 1.26.4, seed=42",
         "claim_scope": "seeded reproducibility of vectorized binomial vs existing",
         "applicability_conditions": "fixed seed, same Python/NumPy version",
         "exclusion_conditions": "cross-version bit-identity unverified; re-baselining policy is a team decision",
         "source_evidence_refs": ["lc_obs_inv_garak_10"],
         "derivation_method": "investigation",
         "adjudication_status": "unadjudicated"},
    ]
    (store / "knowledge_claims.jsonl").write_text(
        "\n".join(json.dumps(c) for c in claims) + "\n")
    (store / "evidences.jsonl").write_text(json.dumps({
        "record_type": "evidence", "id": "ev_inv_garak",
        "investigation_id": "inv_garak", "kind": "design_document",
        "ref": "sha256:test", "description": "garak bootstrap CI design",
        "registered_by": "test", "registered_at": "2026-01-01T00:00:00Z"
    }) + "\n")
    (store / "evidence_validitys.jsonl").write_text(json.dumps({
        "record_type": "evidence_validity", "id": "evv_1",
        "evidence_ref": "lc_obs_inv_garak_10",
        "applicable_versions": "preregistration:1",
        "applicable_environments": "Linux, Python 3.10, NumPy 1.26.4",
        "conditions": "applies at n=10000, k/n=0.2; KS power may differ at smaller n",
        "known_since": "2026-12-24T00:00:00Z",
        "invalidation_reason": "on different hardware/versions or non-synthetic data"
    }) + "\n")
    (store / "outcomes.jsonl").write_text(json.dumps({
        "record_type": "outcome", "id": "out_garak",
        "investigation_id": "inv_garak",
        "empirical_result": "adopt vectorized binomial",
        "epistemic_status": "established_within_conditions",
        "engineering_disposition": "adopt",
        "downstream_outcome": {"status": "not_yet"}, "basis": "measured"
    }) + "\n")
    return store


class TestCompilerSelection:
    def test_complementary_claims_both_selected(self, tmp_path):
        """Complementary findings (distribution + reproducibility) should
        BOTH be selected when the query spans both topics."""
        store = _make_registry_with_garak_claims(tmp_path)
        reg = scan([tmp_path])
        compiled = compile_knowledge(
            "bootstrap confidence interval binary outcomes reproducibility",
            "vectorized binomial optimization seeded determinism", reg)
        ids = {c["claim_id"] for c in compiled}
        assert "lc_kc_inv_garak_11" in ids, "distribution claim should be selected"
        assert "lc_kc_inv_garak_12" in ids, "reproducibility claim should be selected"

    def test_genuine_supersession_filters(self, tmp_path):
        """When a claim IS genuinely superseded (v2 corrects v1), only v2
        should appear."""
        store = tmp_path / "lc_sup"
        store.mkdir()
        claims = [
            {"record_type": "knowledge_claim",
             "id": "kc_v1", "version": "1", "investigation_id": "inv_s",
             "statement": "Coverage deficit is 2.4pp",
             "knowledge_type": "scoped_finding",
             "source_evidence_refs": ["ev_s"],
             "derivation_method": "measured",
             "applicability_conditions": "seed 42",
             "exclusion_conditions": "none",
             "adjudication_status": "unadjudicated",
             "superseded_by": "kc_v2"},
            {"record_type": "knowledge_claim",
             "id": "kc_v2", "version": "2", "investigation_id": "inv_s",
             "statement": "Coverage deficit is 2.67pp (corrected arithmetic)",
             "knowledge_type": "scoped_finding",
             "source_evidence_refs": ["ev_s"],
             "derivation_method": "measured",
             "applicability_conditions": "seed 42",
             "exclusion_conditions": "none",
             "adjudication_status": "unadjudicated",
             "supersedes": "kc_v1"},
        ]
        (store / "knowledge_claims.jsonl").write_text(
            "\n".join(json.dumps(c) for c in claims) + "\n")
        (store / "evidences.jsonl").write_text(json.dumps({
            "record_type": "evidence", "id": "ev_s",
            "investigation_id": "inv_s", "kind": "dataset",
            "ref": "sha256:x", "description": "d",
            "registered_by": "t", "registered_at": "2026-01-01T00:00:00Z"
        }) + "\n")
        reg = scan([tmp_path])
        compiled = compile_knowledge("coverage deficit measurement", "", reg)
        ids = {c["claim_id"] for c in compiled}
        assert "kc_v2" in ids, "v2 (corrected) should be selected"
        assert "kc_v1" not in ids, "v1 (superseded) should be filtered"

    def test_compiled_preserves_qualifications(self, tmp_path):
        store = _make_registry_with_garak_claims(tmp_path)
        reg = scan([tmp_path])
        compiled = compile_knowledge(
            "bootstrap binary outcomes reproducibility",
            "", reg)
        v2 = next(c for c in compiled if c["claim_id"] == "lc_kc_inv_garak_12")
        assert v2["applicability_conditions"] == "fixed seed, same Python/NumPy version"
        assert "cross-version" in v2["exclusion_conditions"]
        assert v2["established_scope"] is not None
        assert v2["claim_scope"] is not None
        assert v2["investigation_id"] == "inv_garak"

    def test_evidence_validity_propagated(self, tmp_path):
        store = _make_registry_with_garak_claims(tmp_path)
        reg = scan([tmp_path])
        compiled = compile_knowledge(
            "bootstrap binary outcomes vectorized binomial reproducibility",
            "", reg)
        v2 = next(c for c in compiled if c["claim_id"] == "lc_kc_inv_garak_12")
        assert len(v2.get("evidence_validity", [])) >= 1
        ev = v2["evidence_validity"][0]
        assert "n=10000" in ev["conditions"]
        assert ev.get("invalidation_reason") is not None

    def test_irrelevant_query_returns_empty(self, tmp_path):
        store = _make_registry_with_garak_claims(tmp_path)
        reg = scan([tmp_path])
        compiled = compile_knowledge(
            "image classification neural network training",
            "", reg)
        assert compiled == []

    def test_unadjudicated_downranked(self, tmp_path):
        """Unadjudicated claims score lower than adjudicated."""
        store = tmp_path / "lc"
        store.mkdir()
        claims = [
            {"record_type": "knowledge_claim", "id": "kc_adj",
             "investigation_id": "inv_x", "version": "1",
             "statement": "Bootstrap CI speedup confirmed by review",
             "knowledge_type": "scoped_finding",
             "source_evidence_refs": ["ev_x"],
             "derivation_method": "investigation",
             "applicability_conditions": "binary outcomes",
             "exclusion_conditions": "none",
             "adjudication_status": "adjudicated"},
            {"record_type": "knowledge_claim", "id": "kc_unadj",
             "investigation_id": "inv_x", "version": "1",
             "statement": "Bootstrap CI speedup observed but unreviewed",
             "knowledge_type": "scoped_finding",
             "source_evidence_refs": ["ev_x"],
             "derivation_method": "investigation",
             "applicability_conditions": "binary outcomes",
             "exclusion_conditions": "none",
             "adjudication_status": "unadjudicated"},
        ]
        (store / "knowledge_claims.jsonl").write_text(
            "\n".join(json.dumps(c) for c in claims) + "\n")
        (store / "evidences.jsonl").write_text(json.dumps({
            "record_type": "evidence", "id": "ev_x",
            "investigation_id": "inv_x", "kind": "dataset",
            "ref": "sha256:x", "description": "d",
            "registered_by": "t", "registered_at": "2026-01-01T00:00:00Z"
        }) + "\n")
        reg = scan([tmp_path])
        compiled = compile_knowledge("bootstrap CI speedup binary", "", reg)
        assert len(compiled) == 2
        assert compiled[0]["claim_id"] == "kc_adj"  # adjudicated first


class TestCompilerRendering:
    def test_markdown_includes_all_qualifications(self, tmp_path):
        store = _make_registry_with_garak_claims(tmp_path)
        reg = scan([tmp_path])
        compiled = compile_knowledge(
            "bootstrap binary outcomes reproducibility vectorized binomial", "", reg)
        md = render_compiled_markdown(compiled)
        assert "Applies when:" in md
        assert "Does NOT apply:" in md
        assert "Evidence validity:" in md
        assert "Revalidate when:" in md
        assert "Supporting evidence:" in md
        assert "compiled from registry" in md.lower()

    def test_empty_compilation_returns_empty(self):
        md = render_compiled_markdown([])
        assert md == ""

    def test_self_exclusion(self, tmp_path):
        """The current investigation's own claims should not appear."""
        store = _make_registry_with_garak_claims(tmp_path)
        reg = scan([tmp_path])
        compiled = compile_knowledge(
            "bootstrap binary outcomes vectorized",
            "", reg, exclude_investigation="inv_garak")
        assert compiled == [], \
            "current investigation's claims should be excluded"


try:
    from learning_contract.contract import Contract as _LC
    HAS_LC = True
except ImportError:
    HAS_LC = False


@pytest.mark.skipif(not HAS_LC,
                    reason="learning-contract not installed")
class TestEndToEnd:
    """Actual export → registry → compiler through the CLI."""

    def test_export_discover_compile_cli(self, tmp_path):
        """Full workflow: investigate → export-lc → registry discovers →
        compiler selects claims → context --with-knowledge includes them."""
        from test_context import init_with_prereg, run
        # Investigation A: produce a finding
        inv_a = tmp_path / "inv_a"
        inv_a.mkdir()
        init_with_prereg(inv_a, lock=True)
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "measured",
                cwd=inv_a)
        assert r.returncode == 0
        exec_out = json.loads(r.stdout)
        run("observe", "0.87", "--property", "coverage",
            "--conditions", "seed=42, n=150", "--instrument", "pytest",
            "--scope", "single seed, 150 points",
            "--intervention-ref", f"direct_execution:{exec_out['entry']}",
            cwd=inv_a)
        obs = json.loads(run("observe", "0.87", "--property", "coverage_check",
            "--conditions", "seed=42", "--instrument", "pytest",
            "--scope", "single seed",
            "--intervention-ref", f"direct_execution:{exec_out['entry']}",
            cwd=inv_a).stdout)
        run("claim", "Coverage is 87% on seed 42, within tolerance",
            "--type", "scoped_finding", "--category", "empirical",
            "--sources", f"observation:{obs['entry']}",
            "--scope", "single seed, 150 points",
            "--claim-scope", "coverage under this config",
            "--applicability", "binary outcomes, Se=0.95 Sp=0.90",
            "--exclusions", "other seeds; other hardware",
            cwd=inv_a)
        run("close", "--outcome", "adopt", "--rationale", "finding established",
            cwd=inv_a)
        dest_a = tmp_path / "inv_a" / "learning_contract"
        r = run("export-lc", "--dest", str(dest_a), "--no-auto-discover",
                cwd=inv_a)
        assert r.returncode == 0, r.stderr

        # Investigation B: query the compiler
        # B's question must overlap with A's claims for the compiler to find them
        inv_b = tmp_path / "inv_b"
        inv_b.mkdir()
        assert run("init", "coverage deficit binary outcomes seed tolerance",
                   cwd=inv_b).returncode == 0
        from test_context import prereg as make_prereg, submit_challenge
        (inv_b / "prereg.json").write_text(json.dumps(make_prereg(
            "coverage deficit binary outcomes seed tolerance")))
        assert run("decide", "--submit", "prereg.json", cwd=inv_b).returncode == 0
        submit_challenge(inv_b, "challenge.json", {
            "verdict": "upheld", "reasoning": "ok"})
        assert run("decide", "--lock", cwd=inv_b).returncode == 0
        # Context with knowledge should find A's claim
        r = run("context", "--with-knowledge", "--scan-dir", str(tmp_path),
                cwd=inv_b)
        assert r.returncode == 0, r.stderr
        ctx = json.loads(r.stdout)
        pk = ctx.get("prior_knowledge", [])
        assert len(pk) >= 1, f"compiler should find A's claim: {ctx.keys()}"
        # The claim should carry its qualifications
        c = pk[0]
        assert "coverage" in c["statement"].lower()
        assert c["applicability_assessed"] is False
        assert c.get("applicability_conditions") is not None
        assert c.get("exclusion_conditions") is not None

        # Markdown should include the compiled section
        r_md = run("context", "--with-knowledge", "--scan-dir", str(tmp_path),
                   "--format", "markdown", cwd=inv_b)
        assert "compiled from registry" in r_md.stdout.lower()
        assert "Applicability has NOT been assessed" in r_md.stdout
