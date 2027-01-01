"""Capability manifest for the integrated target branch.

Why this exists: on 2026-12-31 a stacked-PR merge ladder dropped a
verified capability — PR #34's budget-amendment authorization fix merged
into its base branch instead of main, and main's full suite stayed green
(389 passing) because the authorization regression tests lived only in
the dropped commit. A verified capability can be lost when transforming
several successful branches into an integrated release, exactly the way
correctness is lost transforming a paper into an implementation brief:
verification must follow the transformation, not just precede it.

Each entry below names a capability merged to main and the source-level
markers that MUST be present in the tree this test runs against. The test
is deliberately branch-agnostic: it runs in CI on every branch including
main, so an integration that drops any capability fails here regardless
of how the branches were stacked or retargeted. One cheap behavioral
check (budget proposal semantics) complements the source markers.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from investigate import core as K

REPO = Path(__file__).resolve().parent.parent

# capability -> [(relative path, regex that must match), ...]
CAPABILITIES = {
    "claim-capture idempotency (deterministic identity, duplicates cannot inflate active knowledge)": [
        ("src/investigate/core.py", r"def claim_capture_identity"),
        ("src/investigate/core.py", r"duplicate_returned"),
        ("src/investigate/core.py", r"def reconcile_claim_duplicates"),
        ("src/investigate/cli.py", r'"reconcile-claims"'),
        ("tests/test_claim_idempotency.py",
         r"test_identical_retry_returns_original_with_duplicate_of"),
    ],
    "re-close integrity (idempotent retry / refuse correction)": [
        ("src/investigate/core.py", r"idempotent_retry"),
        ("src/investigate/core.py", r"already closed"),
    ],
    "budget enforcement (sequential ceilings, charges refuse)": [
        ("src/investigate/core.py", r"def budget_charge"),
        ("src/investigate/core.py", r"would exceed the pre-registered ceiling"),
        ("src/investigate/cli.py", r'"budget"'),
    ],
    "budget amendment authorization (reason is intent, not authority)": [
        ("src/investigate/core.py",
         r"def budget_amend[\s\S]{0,400}?authorized_by"),
        ("src/investigate/core.py", r'"proposals"'),
        ("src/investigate/cli.py", r"--authorized-by"),
        ("tests/test_budget.py",
         r"test_amendment_without_authority_is_a_proposal_not_a_ceiling"),
    ],
    "MCP knowledge continuity (claims surface, never-silent scan)": [
        ("src/investigate/context.py", r"knowledge_claims"),
        ("src/investigate/core.py", r"knowledge_scan"),
        ("tests/test_mcp_continuity.py", r"test_context_lists_own_knowledge_claims"),
    ],
    "MCP authorization boundaries (registration, not markers)": [
        ("src/investigate_mcp/server.py", r"AUTHORIZED_STORES_FILENAME"),
        ("src/investigate_mcp/server.py", r"not authorization"),
        ("tests/test_mcp_authorization.py",
         r"test_unregistered_private_sibling_is_refused_despite_markers"),
    ],
    "reuse lifecycle eligibility (superseded/voided/future)": [
        ("src/investigate/compiler.py", r"_claim_active_for_reuse"),
        ("src/investigate/compiler.py", r"_is_void_marker"),
    ],
    "semantic brief verification (sources before freeze)": [
        ("src/investigate/brief_verify.py", r"def verify_upstream_absence"),
        # the word-tokenized +-joined query form (the 422 fix)
        ("src/investigate/brief_verify.py", r'"\+"\s*\.\s*join\(tokens\)'),
    ],
    "design digest (published, verifiable binding)": [
        ("src/investigate/ledger.py", r"DESIGN_DIGEST_RECIPE"),
        ("src/investigate/ledger.py", r"def canonical_design_json"),
        ("src/investigate/core.py", r"def verify_binding"),
        ("src/investigate/cli.py", r"verify-binding"),
    ],
}


@pytest.mark.parametrize("capability", sorted(CAPABILITIES))
def test_capability_present_on_this_branch(capability):
    markers = CAPABILITIES[capability]
    assert markers, f"{capability}: manifest entry is empty"
    for rel, pattern in markers:
        path = REPO / rel
        assert path.is_file(), (
            f"{capability}: expected file missing from this tree: {rel}")
        text = path.read_text(encoding="utf-8")
        assert re.search(pattern, text), (
            f"{capability}: marker not found in {rel}: /{pattern}/ — a "
            "verified capability is missing from this integration; "
            "merges do not compose by PR status alone")


def test_budget_proposal_semantics_behavioral(tmp_path):
    """The one regression the 2026-12-31 dropped merge would have caught:
    an un-authorized amendment must not move the enforced ceiling."""
    from investigate.core import InvestigateError
    rec = K.init_investigation(tmp_path, "capability check", actor="t")
    K.budget_set("subagents", 1, root=rec["root"])
    K.budget_charge("subagents", 1, note="reviewer", root=rec["root"])
    out = K.budget_amend("subagents", 5, reason="agent wants more",
                         root=rec["root"])
    assert out.get("proposed") is True
    assert out["ceiling"] == 1
    with pytest.raises(InvestigateError) as exc:
        K.budget_charge("subagents", 1, note="second", root=rec["root"])
    assert "NOT authorized" in str(exc.value)
    K.budget_amend("subagents", 5, reason="operator approved",
                   authorized_by="operator", root=rec["root"])
    K.budget_charge("subagents", 4, note="panel", root=rec["root"])
