"""Tests for the local knowledge registry."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, prereg, run  # noqa: E402

from investigate.registry import (scan, find_relevant, index_store,
                                  _is_lc_store, _safe_path)


def _make_lc_store(path, claims=None, investigation_id="inv_test",
                   outcome=True):
    """Create a minimal LC store for testing."""
    path.mkdir(parents=True, exist_ok=True)
    ev = {"record_type": "evidence", "id": f"ev_{investigation_id}",
          "investigation_id": investigation_id,
          "kind": "design_document", "ref": "sha256:test",
          "description": "test design", "registered_by": "test",
          "registered_at": "2026-01-01T00:00:00Z", "event": "committed"}
    (path / "evidences.jsonl").write_text(json.dumps(ev) + "\n")
    if claims:
        lines = []
        for i, c in enumerate(claims):
            stmt = c["statement"] if isinstance(c, dict) else c[0]
            cond = c.get("applicability", "not stated") if isinstance(c, dict) else c[1]
            kc = {"record_type": "knowledge_claim",
                  "id": c.get("id", f"kc_{investigation_id}_{i}") if isinstance(c, dict) else f"kc_{investigation_id}_{i}",
                  "investigation_id": investigation_id,
                  "version": str(c.get("version", "1")) if isinstance(c, dict) else "1",
                  "statement": stmt,
                  "knowledge_type": "scoped_finding",
                  "source_evidence_refs": [f"ev_{investigation_id}"],
                  "derivation_method": "investigation",
                  "applicability_conditions": cond,
                  "exclusion_conditions": c.get("exclusions", "none") if isinstance(c, dict) else "none",
                  "adjudication_status": c.get("status", "unadjudicated") if isinstance(c, dict) else "unadjudicated"}
            if isinstance(c, dict):
                for k in ("category", "authority_class", "established_scope",
                          "claim_scope", "supersedes", "superseded_by"):
                    if c.get(k):
                        kc[k] = c[k]
            lines.append(json.dumps(kc))
        (path / "knowledge_claims.jsonl").write_text("\n".join(lines) + "\n")
    if outcome:
        out = {"record_type": "outcome", "id": f"out_{investigation_id}",
               "investigation_id": investigation_id,
               "empirical_result": "test finding",
               "epistemic_status": "established_within_conditions",
               "engineering_disposition": "adopt",
               "downstream_outcome": {"status": "not_yet"}, "basis": "measured"}
        (path / "outcomes.jsonl").write_text(json.dumps(out) + "\n")


class TestRegistryBasics:
    def test_scan_discovers_lc_stores(self, tmp_path):
        _make_lc_store(tmp_path / "inv_a" / "learning_contract",
                       investigation_id="inv_a")
        _make_lc_store(tmp_path / "inv_b" / "learning_contract",
                       investigation_id="inv_b")
        reg = scan([tmp_path])
        ids = {e["investigation_id"] for e in reg}
        assert ids == {"inv_a", "inv_b"}

    def test_find_relevant_returns_matches(self, tmp_path):
        _make_lc_store(tmp_path / "bootstrap",
                       claims=[("Bootstrap CI is 282x faster with vectorized binomial",
                                "binary outcomes, numpy 1.26")],
                       investigation_id="inv_bootstrap")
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


class TestCombinedStores:
    def test_combined_store_indexed_per_investigation(self, tmp_path):
        """A store with records from two investigations produces two entries."""
        store = tmp_path / "combined"
        store.mkdir()
        lines = []
        for iid in ("inv_alpha", "inv_beta"):
            lines.append(json.dumps({
                "record_type": "evidence", "id": f"ev_{iid}",
                "investigation_id": iid, "kind": "design_document",
                "ref": "sha256:x", "description": f"design for {iid}",
                "registered_by": "test", "registered_at": "2026-01-01T00:00:00Z",
                "event": "committed"}))
        (store / "evidences.jsonl").write_text("\n".join(lines) + "\n")
        lines_kc = []
        lines_kc.append(json.dumps({
            "record_type": "knowledge_claim", "id": "kc_alpha_1",
            "investigation_id": "inv_alpha", "version": "1",
            "statement": "Alpha finding",
            "knowledge_type": "scoped_finding",
            "source_evidence_refs": ["ev_inv_alpha"],
            "derivation_method": "investigation",
            "applicability_conditions": "alpha conditions",
            "exclusion_conditions": "none",
            "adjudication_status": "unadjudicated"}))
        lines_kc.append(json.dumps({
            "record_type": "knowledge_claim", "id": "kc_beta_1",
            "investigation_id": "inv_beta", "version": "1",
            "statement": "Beta finding",
            "knowledge_type": "scoped_finding",
            "source_evidence_refs": ["ev_inv_beta"],
            "derivation_method": "investigation",
            "applicability_conditions": "beta conditions",
            "exclusion_conditions": "none",
            "adjudication_status": "unadjudicated"}))
        (store / "knowledge_claims.jsonl").write_text("\n".join(lines_kc) + "\n")
        reg = scan([tmp_path])
        ids = {e["investigation_id"] for e in reg}
        assert ids == {"inv_alpha", "inv_beta"}
        alpha = next(e for e in reg if e["investigation_id"] == "inv_alpha")
        assert len(alpha["claims"]) == 1
        assert alpha["claims"][0]["statement"] == "Alpha finding"

    def test_duplicate_claims_deduped(self, tmp_path):
        """Same claim ID+version from an import is not counted twice."""
        store = tmp_path / "dedup"
        store.mkdir()
        kc = {"record_type": "knowledge_claim", "id": "kc_1",
              "investigation_id": "inv_x", "version": "1",
              "statement": "Same finding", "knowledge_type": "scoped_finding",
              "source_evidence_refs": ["ev_x"],
              "derivation_method": "investigation",
              "applicability_conditions": "c",
              "exclusion_conditions": "e",
              "adjudication_status": "unadjudicated"}
        # Write the same claim twice (simulates import + local)
        (store / "knowledge_claims.jsonl").write_text(
            json.dumps(kc) + "\n" + json.dumps(kc) + "\n")
        (store / "evidences.jsonl").write_text(json.dumps({
            "record_type": "evidence", "id": "ev_x",
            "investigation_id": "inv_x", "kind": "dataset",
            "ref": "sha256:y", "description": "d",
            "registered_by": "t", "registered_at": "2026-01-01T00:00:00Z"
        }) + "\n")
        entries = index_store(store)
        inv = next(e for e in entries if e["investigation_id"] == "inv_x")
        assert len(inv["claims"]) == 1  # deduped

    def test_conflicting_claims_excluded_and_reported(self, tmp_path):
        """Same claim ID+version with different content = conflict;
        excluded from selection, reported in diagnostics."""
        store_a = tmp_path / "a"
        store_a.mkdir()
        kc = {"record_type": "knowledge_claim", "id": "kc_shared",
              "investigation_id": "inv_x", "version": "1",
              "statement": "Finding version A", "knowledge_type": "scoped_finding",
              "source_evidence_refs": ["ev_x"],
              "derivation_method": "investigation",
              "applicability_conditions": "condition A",
              "exclusion_conditions": "e",
              "adjudication_status": "unadjudicated"}
        (store_a / "knowledge_claims.jsonl").write_text(json.dumps(kc) + "\n")
        (store_a / "evidences.jsonl").write_text(json.dumps({
            "record_type": "evidence", "id": "ev_x",
            "investigation_id": "inv_x", "kind": "dataset",
            "ref": "sha256:a", "description": "d",
            "registered_by": "t", "registered_at": "2026-01-01T00:00:00Z"
        }) + "\n")
        store_b = tmp_path / "b"
        store_b.mkdir()
        kc_b = dict(kc)
        kc_b["applicability_conditions"] = "condition B — DIFFERENT"
        (store_b / "knowledge_claims.jsonl").write_text(json.dumps(kc_b) + "\n")
        (store_b / "evidences.jsonl").write_text(json.dumps({
            "record_type": "evidence", "id": "ev_x",
            "investigation_id": "inv_x", "kind": "dataset",
            "ref": "sha256:a", "description": "d",
            "registered_by": "t", "registered_at": "2026-01-01T00:00:00Z"
        }) + "\n")
        reg = scan([tmp_path])
        # The conflicting claim should be excluded from claims
        for entry in reg:
            assert all(c["id"] != "kc_shared" for c in entry.get("claims", [])), \
                "conflicting claim should be excluded from selection"
        # But the conflict should be reported
        all_conflicts = []
        for entry in reg:
            all_conflicts.extend(entry.get("conflicts", []))
        assert len(all_conflicts) >= 1
        assert all_conflicts[0]["claim_id"] == "kc_shared"


class TestEpistemicPreservation:
    def test_claims_preserve_all_qualifications(self, tmp_path):
        _make_lc_store(tmp_path / "lc", claims=[{
            "statement": "Coverage is 87.3%",
            "applicability": "binary outcomes, seed=42",
            "exclusions": "other seeds may differ",
            "category": "empirical",
            "authority_class": "encoded_behavior",
            "established_scope": "single seed, 150 points",
            "claim_scope": "SPCI coverage under this config",
        }], investigation_id="inv_qual")
        entries = index_store(tmp_path / "lc")
        c = entries[0]["claims"][0]
        assert c["exclusion_conditions"] == "other seeds may differ"
        assert c["established_scope"] == "single seed, 150 points"
        assert c["claim_scope"] == "SPCI coverage under this config"
        assert c["authority_class"] == "encoded_behavior"
        assert c["category"] == "empirical"

    def test_superseded_claims_marked(self, tmp_path):
        _make_lc_store(tmp_path / "lc", claims=[
            {"id": "kc_1", "statement": "v1 finding", "version": "1",
             "applicability": "a", "superseded_by": "kc_2"},
            {"id": "kc_2", "statement": "v2 revised", "version": "2",
             "applicability": "a", "supersedes": "kc_1"},
        ], investigation_id="inv_rev")
        entries = index_store(tmp_path / "lc")
        claims = entries[0]["claims"]
        v1 = next(c for c in claims if c["id"] == "kc_1")
        v2 = next(c for c in claims if c["id"] == "kc_2")
        assert v1["superseded_by"] == "kc_2"
        assert v2["supersedes"] == "kc_1"


class TestAccessControl:
    def test_symlink_outside_root_rejected(self, tmp_path):
        """Symlinks escaping the authorized root are not scanned."""
        outside = tmp_path / "outside"
        _make_lc_store(outside / "lc", investigation_id="inv_outside")
        inside = tmp_path / "inside"
        inside.mkdir()
        (inside / "escape").symlink_to(outside)
        # Scan only authorizes 'inside'
        reg = scan([inside], authorized_roots=[inside])
        ids = {e["investigation_id"] for e in reg}
        assert "inv_outside" not in ids

    def test_authorized_root_scanned(self, tmp_path):
        inside = tmp_path / "workspace"
        _make_lc_store(inside / "inv" / "learning_contract",
                       investigation_id="inv_ok")
        reg = scan([inside], authorized_roots=[inside])
        assert len(reg) == 1
        assert reg[0]["investigation_id"] == "inv_ok"


class TestCLI:
    def test_registry_scan(self, tmp_path):
        _make_lc_store(tmp_path / "inv" / "learning_contract",
                       investigation_id="inv_cli")
        r = run("registry", "--scan-dir", str(tmp_path), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["total"] >= 1

    def test_registry_query(self, tmp_path):
        _make_lc_store(tmp_path / "bootstrap",
                       claims=[("Bootstrap CI vectorized binomial",
                                "binary outcomes")],
                       investigation_id="inv_b")
        r = run("registry", "--scan-dir", str(tmp_path),
                "--query", "bootstrap binary confidence", cwd=tmp_path)
        assert r.returncode == 0
        out = json.loads(r.stdout)
        assert len(out["results"]) >= 1


try:
    from learning_contract.contract import Contract as _LC
    HAS_LC = True
except ImportError:
    HAS_LC = False


@pytest.mark.skipif(not HAS_LC,
                    reason="learning-contract not installed")
class TestActualExport:
    """Test against stores produced by investigate export-lc, not hand-
    authored fixtures. This is the interoperability acceptance test."""

    def test_actual_export_discoverable(self, tmp_path):
        """An investigation exported via export-lc must be discoverable
        by the registry with its claims and qualifications intact."""
        # Create and export a real investigation
        inv = tmp_path / "inv"
        inv.mkdir()
        init_with_prereg(inv, lock=True)
        r = run("run", "--rung", "0", "--timeout", "5", "echo", "test",
                cwd=inv)
        assert r.returncode == 0
        exec_out = json.loads(r.stdout)
        run("observe", "0.87", "--property", "coverage",
            "--conditions", "seed=42", "--instrument", "pytest",
            "--scope", "single seed, 150 points",
            "--intervention-ref", f"direct_execution:{exec_out['entry']}",
            cwd=inv)
        obs = json.loads(run("observe", "0.87", "--property", "coverage2",
            "--conditions", "seed=42", "--instrument", "pytest",
            "--scope", "single seed",
            "--intervention-ref", f"direct_execution:{exec_out['entry']}",
            cwd=inv).stdout)
        run("claim", "Coverage is 87% on seed 42",
            "--type", "scoped_finding", "--category", "empirical",
            "--sources", f"observation:{obs['entry']}",
            "--scope", "single seed, 150 points",
            "--claim-scope", "coverage under this config",
            "--applicability", "binary outcomes, Se=0.95",
            "--exclusions", "other seeds; other hardware",
            cwd=inv)
        run("close", "--outcome", "adopt", "--rationale", "finding established",
            cwd=inv)
        dest = tmp_path / "lc"
        r = run("export-lc", "--dest", str(dest), "--no-auto-discover", cwd=inv)
        assert r.returncode == 0, r.stderr
        # Now scan the export with the registry
        from investigate.registry import scan, find_relevant, index_store
        entries = index_store(dest)
        assert len(entries) >= 1, f"no entries found in actual export: {dest}"
        # The investigation_id should be derived correctly
        inv_entry = entries[0]
        assert inv_entry["investigation_id"] != "unknown", \
            f"investigation_id not derived: {inv_entry}"
        # Claims should be present with qualifications
        assert len(inv_entry["claims"]) >= 1
        c = inv_entry["claims"][0]
        assert "Coverage" in c["statement"]
        assert c.get("established_scope") == "single seed, 150 points"
        assert c.get("claim_scope") == "coverage under this config"
        assert c.get("exclusion_conditions") == "other seeds; other hardware"
        # Relevance search should find it
        results = find_relevant("coverage bootstrap binary", [inv_entry])
        assert len(results) >= 1
