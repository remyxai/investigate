"""Tests for the local knowledge registry."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, prereg, run  # noqa: E402

from investigate.registry import scan, find_relevant, index_store, _is_lc_store


def _make_lc_store(path, claims=None, investigation_id="inv_test"):
    """Create a minimal LC store for testing."""
    path.mkdir(parents=True, exist_ok=True)
    # Write evidence
    ev = {"record_type": "evidence", "id": f"ev_{investigation_id}",
          "investigation_id": investigation_id,
          "kind": "design_document", "ref": "sha256:test",
          "description": "test design", "registered_by": "test",
          "registered_at": "2026-01-01T00:00:00Z", "event": "committed"}
    (path / "evidences.jsonl").write_text(json.dumps(ev) + "\n")
    # Write claims
    if claims:
        lines = []
        for i, (stmt, cond) in enumerate(claims):
            kc = {"record_type": "knowledge_claim",
                  "id": f"kc_{investigation_id}_{i}",
                  "version": "1", "statement": stmt,
                  "knowledge_type": "scoped_finding",
                  "source_evidence_refs": [f"ev_{investigation_id}"],
                  "derivation_method": "investigation",
                  "applicability_conditions": cond,
                  "exclusion_conditions": "none stated",
                  "adjudication_status": "unadjudicated"}
            lines.append(json.dumps(kc))
        (path / "knowledge_claims.jsonl").write_text("\n".join(lines) + "\n")
    # Write an outcome
    out = {"record_type": "outcome", "id": f"out_{investigation_id}",
           "investigation_id": investigation_id,
           "empirical_result": "test result",
           "epistemic_status": "established_within_conditions",
           "engineering_disposition": "adopt",
           "downstream_outcome": {"status": "not_yet"},
           "basis": "measured"}
    (path / "outcomes.jsonl").write_text(json.dumps(out) + "\n")


class TestRegistry:
    def test_scan_discovers_lc_stores(self, tmp_path):
        _make_lc_store(tmp_path / "inv_a" / "learning_contract",
                       investigation_id="inv_a")
        _make_lc_store(tmp_path / "inv_b" / "learning_contract",
                       investigation_id="inv_b")
        reg = scan([tmp_path])
        assert len(reg) == 2
        ids = {e["investigation_id"] for e in reg}
        assert ids == {"inv_a", "inv_b"}

    def test_find_relevant_returns_matches(self, tmp_path):
        _make_lc_store(tmp_path / "bootstrap",
                       claims=[("Bootstrap CI is 282x faster with vectorized binomial",
                                "binary outcomes, numpy 1.26")],
                       investigation_id="inv_bootstrap")
        _make_lc_store(tmp_path / "unrelated",
                       claims=[("Image classification accuracy is 95%",
                                "ImageNet validation set")],
                       investigation_id="inv_unrelated")
        reg = scan([tmp_path])
        results = find_relevant("bootstrap confidence interval optimization", reg)
        assert len(results) >= 1
        assert results[0]["investigation_id"] == "inv_bootstrap"

    def test_find_relevant_omits_irrelevant(self, tmp_path):
        _make_lc_store(tmp_path / "images",
                       claims=[("ResNet achieves 76% top-1 accuracy",
                                "ImageNet val")],
                       investigation_id="inv_images")
        reg = scan([tmp_path])
        results = find_relevant("bootstrap confidence interval binary", reg)
        assert len(results) == 0

    def test_index_store_extracts_claims(self, tmp_path):
        _make_lc_store(tmp_path / "lc",
                       claims=[("Finding A", "cond A"), ("Finding B", "cond B")],
                       investigation_id="inv_test")
        entry = index_store(tmp_path / "lc")
        assert len(entry["claims"]) == 2
        assert entry["lifecycle"] == "closed"
        assert entry["investigation_id"] == "inv_test"

    def test_registry_cli_scan(self, tmp_path):
        _make_lc_store(tmp_path / "inv_a" / "learning_contract",
                       investigation_id="inv_a")
        r = run("registry", "--scan-dir", str(tmp_path), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["total"] >= 1

    def test_registry_cli_query(self, tmp_path):
        _make_lc_store(tmp_path / "bootstrap",
                       claims=[("Bootstrap CI vectorized binomial",
                                "binary outcomes")],
                       investigation_id="inv_b")
        r = run("registry", "--scan-dir", str(tmp_path),
                "--query", "bootstrap binary confidence", cwd=tmp_path)
        assert r.returncode == 0
        out = json.loads(r.stdout)
        assert len(out["results"]) >= 1
