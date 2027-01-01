"""MCP knowledge-authorization boundary tests (REMYX-420 / REMYX-424).

Review requirement: a recognizable directory structure is not, by itself,
an authorization boundary. These tests pin that knowledge_dirs access is
granted by explicit registration (.investigate/authorized_stores.txt) or
workspace containment — never by markers, never by symlink placement —
and that lifecycle eligibility (superseded, voided-backed, future-dated
invalidations), malformed-content handling, and provenance survival hold
on the recovery path.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Boundary fixtures write LC stores directly; the compile path under test
# needs the package present. Runs in the lc-integration job; skips in the
# plain test job.
pytest.importorskip(
    "learning_contract",
    reason="authorization-boundary fixtures write LC stores; "
    "runs in the lc-integration job")

from investigate import core as K


def _server_params(cwd: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "investigate_mcp.server"],
        cwd=str(cwd),
    )


class Server:
    def __init__(self, params: StdioServerParameters):
        self.params = params

    async def __aenter__(self):
        from contextlib import AsyncExitStack
        self._stack = AsyncExitStack()
        self._read, self._write = await self._stack.enter_async_context(
            stdio_client(self.params))
        self.session = await self._stack.enter_async_context(
            ClientSession(self._read, self._write))
        await self.session.initialize()
        return self

    async def __aexit__(self, *exc):
        return await self._stack.aclose()

    async def call(self, tool: str, args: dict):
        result = await self.session.call_tool(tool, args)
        return json.loads(result.content[0].text)


def _run_server(cwd: Path, coro_fn):
    import asyncio

    async def runner():
        async with Server(_server_params(cwd)) as srv:
            return await coro_fn(srv)

    return asyncio.run(runner())


QUESTION = ("Does the new oracle admission decision need the "
            "stagewise-game parity finding?")


def _scratch(campaign: Path) -> dict:
    scratch = campaign / "inv_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    return K.init_investigation(scratch, QUESTION, actor="test")


def _register(root, *stores) -> None:
    (Path(root) / "authorized_stores.txt").write_text(
        "\n".join(str(s) for s in stores) + "\n", encoding="utf-8")


def _hand_store(store_dir: Path, extra_claims: str = "") -> Path:
    """A hand-authored LC store with one claim per lifecycle state.

    - active:   no invalidation                      -> eligible
    - superseded: superseded_by set                  -> ineligible
    - voided:   sole source carries an effective
                invalidation (past known_since)      -> ineligible
    - future:   sole source's invalidation is dated
                in the future                        -> STILL eligible
    """
    store_dir.mkdir(parents=True, exist_ok=True)
    claims = [
        {"id": "lc_kc_inv_auth01_c_active", "version": "1",
         "investigation_id": "inv_auth01",
         "statement": "the oracle computes the stagewise game for parity",
         "knowledge_type": "scoped_finding", "category": "empirical",
         "source_evidence_refs": ["lc_ev_inv_auth01_e1"],
         "applicability_conditions": "any parity-oracle admission decision",
         "exclusion_conditions": "does not adjudicate the port question",
         "established_scope": "oracle v3.1.0"},
        {"id": "lc_kc_inv_auth01_c_super", "version": "1",
         "investigation_id": "inv_auth01",
         "statement": "the oracle computes the definitional value for parity",
         "knowledge_type": "scoped_finding",
         "source_evidence_refs": ["lc_ev_inv_auth01_e1"],
         "superseded_by": "lc_kc_inv_auth01_c_active"},
        {"id": "lc_kc_inv_auth01_c_voided", "version": "1",
         "investigation_id": "inv_auth01",
         "statement": "voided-backing parity oracle claim",
         "knowledge_type": "scoped_finding",
         "source_evidence_refs": ["lc_ev_inv_auth01_e2"]},
        {"id": "lc_kc_inv_auth01_c_future", "version": "1",
         "investigation_id": "inv_auth01",
         "statement": "the oracle parity claim whose invalidation is "
                      "scheduled for a future date",
         "knowledge_type": "scoped_finding",
         "source_evidence_refs": ["lc_ev_inv_auth01_e3"]},
    ]
    validities = [
        {"id": "lc_evv_inv_auth01_v1", "investigation_id": "inv_auth01", "evidence_ref": "lc_ev_inv_auth01_e1",
         "conditions": "ok", "known_since": "2020-01-01T00:00:00+00:00",
         "invalidation_reason": None},
        {"id": "lc_evv_inv_auth01_v2", "investigation_id": "inv_auth01", "evidence_ref": "lc_ev_inv_auth01_e2",
         "conditions": "voided: corrupted capture",
         "known_since": "2020-01-01T00:00:00+00:00",
         "invalidation_reason": "voided: corrupted capture"},
        {"id": "lc_evv_inv_auth01_v3", "investigation_id": "inv_auth01", "evidence_ref": "lc_ev_inv_auth01_e3",
         "conditions": "planned invalidation",
         "known_since": "2099-01-01T00:00:00+00:00",
         "invalidation_reason": "scheduled deprecation"},
    ]
    (store_dir / "knowledge_claims.jsonl").write_text(
        "\n".join(json.dumps(c) for c in claims) + "\n" + extra_claims,
        encoding="utf-8")
    (store_dir / "evidence_validitys.jsonl").write_text(
        "\n".join(json.dumps(v) for v in validities) + "\n",
        encoding="utf-8")
    return store_dir


def _consult(scratch_dir: Path, iid: str, dirs: list):
    return _run_server(scratch_dir, lambda srv: srv.call(
        "investigate_context",
        {"investigation_id": iid, "knowledge_dirs":
         [str(d) for d in dirs]}))


def test_unregistered_private_sibling_is_refused_despite_markers(tmp_path):
    """An investigation next door with real markers (.investigate/ +
    learning_contract/) is PRIVATE until the operator registers it."""
    campaign = tmp_path / "campaign"
    private = campaign / "inv_private"
    private.mkdir(parents=True)
    K.init_investigation(private, "Does the oracle match the paper?",
                         actor="test")
    (private / "learning_contract").mkdir()
    (private / "learning_contract" / "knowledge_claims.jsonl").write_text(
        json.dumps({"id": "lc_kc_inv_priv_x", "version": "1", "investigation_id": "inv_priv",
                    "statement": "the oracle computes the stagewise game",
                    "knowledge_type": "scoped_finding"}) + "\n",
        encoding="utf-8")
    rec = _scratch(campaign)

    out = _consult(campaign / "inv_scratch", rec["investigation_id"],
                   [private])
    scan = out["knowledge_scan"]
    assert scan["stores"] == 0
    assert scan["claims_indexed"] == 0
    assert scan["claims_returned"] == 0
    ignored = scan.get("ignored", [])
    assert len(ignored) == 1
    assert "authorized_stores.txt" in ignored[0]["reason"]
    assert "prior_knowledge" not in out


def test_registered_store_serves_recovery_with_provenance_and_type(tmp_path):
    campaign = tmp_path / "campaign"
    store = _hand_store(campaign / "shared_store")
    rec = _scratch(campaign)
    _register(rec["root"], store)

    out = _consult(campaign / "inv_scratch", rec["investigation_id"], [store])
    scan = out["knowledge_scan"]
    assert scan["stores"] == 1
    assert scan["claims_returned"] >= 1
    by_id = {c["claim_id"]: c for c in out["prior_knowledge"]}
    active = by_id["lc_kc_inv_auth01_c_active"]
    # provenance and epistemic metadata survive the full recovery path
    assert active["knowledge_type"] == "scoped_finding"
    assert "parity-oracle admission" in (
        active["applicability_conditions"] or "")
    assert "port question" in (active["exclusion_conditions"] or "")
    assert active["established_scope"] == "oracle v3.1.0"
    assert active["source_evidence_refs"] == ["lc_ev_inv_auth01_e1"]
    assert active["investigation_id"]
    assert active["source"] == "registry"


def test_lifecycle_eligibility_superseded_voided_future(tmp_path):
    campaign = tmp_path / "campaign"
    store = _hand_store(campaign / "shared_store")
    rec = _scratch(campaign)
    _register(rec["root"], store)

    out = _consult(campaign / "inv_scratch", rec["investigation_id"], [store])
    ids = {c["claim_id"] for c in out["prior_knowledge"]}
    assert "lc_kc_inv_auth01_c_active" in ids          # active: eligible
    assert "lc_kc_inv_auth01_c_super" not in ids       # superseded: excluded
    assert "lc_kc_inv_auth01_c_voided" not in ids      # all sources voided: out
    # future-dated invalidation is not yet in force: still eligible
    assert "lc_kc_inv_auth01_c_future" in ids


def test_symlinked_marker_cannot_authorize_outside_stores(tmp_path):
    campaign = tmp_path / "campaign"
    # a real store OUTSIDE any permitted root
    outside = tmp_path / "private_elsewhere"
    _hand_store(outside)
    # a sibling-shaped dir whose only marker is a symlink at the store
    fake = campaign / "inv_lookalike"
    fake.mkdir(parents=True)
    (fake / "learning_contract").symlink_to(outside, target_is_directory=True)
    rec = _scratch(campaign)
    # NOT registered: markers (even real ones, even symlinks) grant nothing

    out = _consult(campaign / "inv_scratch", rec["investigation_id"],
                   [fake, outside])
    scan = out["knowledge_scan"]
    assert scan["stores"] == 0
    assert all("authorized_stores.txt" in i["reason"]
               for i in scan.get("ignored", []))
    # and a registered SYMLINK authorizes exactly its target, nothing wider
    link = campaign / "registered_link"
    link.symlink_to(outside, target_is_directory=True)
    _register(rec["root"], link)
    out2 = _consult(campaign / "inv_scratch", rec["investigation_id"],
                    [link, tmp_path / "private_elsewhere_neighbor"])
    assert out2["knowledge_scan"]["stores"] == 1
    ignored2 = out2["knowledge_scan"].get("ignored", [])
    assert len(ignored2) == 1  # the unregistered neighbor stayed out


def test_malformed_store_content_is_dropped_and_reported(tmp_path):
    campaign = tmp_path / "campaign"
    corrupt_lines = ("{this is not json}\n" "{\"id\": \"lc_kc_inv_auth01_z\",\n")
    store = _hand_store(campaign / "shared_store", extra_claims=corrupt_lines)
    rec = _scratch(campaign)
    _register(rec["root"], store)

    out = _consult(campaign / "inv_scratch", rec["investigation_id"], [store])
    scan = out["knowledge_scan"]
    assert scan["records_dropped"] >= 2
    ids = {c["claim_id"] for c in out["prior_knowledge"]}
    assert "lc_kc_inv_auth01_c_active" in ids  # good records still served
    assert "lc_kc_inv_auth01_z" not in ids     # corrupt content never enters
