"""MCP knowledge-continuity regression tests.

The fresh-session acceptance test (2026-12-31) found knowledge continuity
failed end to end through the production MCP surface: `knowledge_dirs` was
a silent no-op for the one layout it exists to serve (a new investigation
consulting a sibling prior investigation's export), the investigation's own
knowledge claims were unreachable (no context section, no ref kind), and
markdown context crashed the server. These tests pin all three fixes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# These tests build real LC exports as fixtures, so they need the optional
# dependency. Without it they skip (the plain `test` CI job); the
# lc-integration job installs [lc] and runs this file explicitly so the
# regression evidence always executes somewhere.
pytest.importorskip(
    "learning_contract",
    reason="knowledge-continuity fixtures write LC exports; "
    "runs in the lc-integration job")

REPO = Path(__file__).resolve().parent.parent

from investigate import core as K
from investigate.core import InvestigateError
from investigate.ledger import Ledger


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


def _prior_with_export(campaign: Path) -> Path:
    """A closed prior investigation with one exported knowledge claim,
    laid out the way real workloads are: one directory per investigation
    under a shared campaign root."""
    prior = campaign / "inv_prior"
    prior.mkdir(parents=True, exist_ok=True)
    rec = K.init_investigation(prior, "Does the oracle match the paper?",
                               actor="test")
    K.decide_submit(_DESIGN(rec["question"]), actor="test", root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit({"_review_binding": rendered["review_binding"],
                        "verdict": "upheld", "reasoning": "ok"},
                       actor="t", root=rec["root"])
    K.decide_lock(root=rec["root"], actor="test")
    obs = K.record_observation(
        "parity", 1.2e-16, "two-arm fixture", "probe", root=rec["root"],
        intervention_ref=_execution(rec["root"]))
    claim = K.record_claim(
        "the oracle computes the stagewise game, not the definitional value",
        knowledge_type="scoped_finding",
        source_refs=[f"observation:{obs['entry']}"],
        established_scope="oracle v3.1.0",
        applicability_conditions="any parity-oracle admission decision",
        exclusion_conditions="does not adjudicate the port question",
        root=rec["root"])
    K.close("adopt", "evidence recorded", root=rec["root"])
    from investigate.lc_export import export_to_lc
    export_to_lc(Path(rec["root"]), prior / "learning_contract")
    return {"root": prior, "claim": claim["entry"], "obs": obs["entry"]}


def _execution(root) -> str:
    out = K.record_external_execution(
        ["python3", "probe.py"], actor="test", exit_code=0, root=root,
        rung=1)
    return f"external_execution:{out['entry']}"


def _DESIGN(question="Does the oracle match the paper?"):
    return {
        "question": question,
        "alternatives": [
            {"name": "candidate", "description": "port"},
            {"name": "baseline", "description": "compose"},
        ],
        "adversarial_baseline": {
            "name": "compose", "description": "existing parts",
            "why_strongest": "known-good",
            "rejected_candidates": [
                {"name": "vendor", "why_rejected": "license"},
            ],
        },
        "critical_unknowns": ["parity"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read docs", "est_cost": "0"},
            {"fidelity": 1, "description": "probe", "est_cost": "1"},
        ],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 2},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "port it", "condition": "parity"},
            {"label": "reject", "decision": "compose", "condition": "none"},
            {"label": "inconclusive", "decision": "re-scope",
             "condition": "mixed"},
        ]},
    }


# --- the fresh-session recovery surface -------------------------------------

def test_context_lists_own_knowledge_claims(tmp_path):
    campaign = tmp_path / "campaign"
    fx = _prior_with_export(campaign)
    claim_entry = fx["claim"]
    out = _run_server(fx["root"], lambda srv: srv.call(
        "investigate_context", {"investigation_id": ""}))
    claims = out["knowledge_claims"]
    assert len(claims) == 1
    c = claims[0]
    assert c["ref"] == f"knowledge_claim:{claim_entry}"
    assert "stagewise game" in c["statement"]
    assert "parity-oracle admission" in (c["applicability_conditions"] or "")
    assert "port question" in (c["exclusion_conditions"] or "")
    assert c["sources"] == [f"observation:{fx['obs']}"]
    assert out["read_first"].count(f"knowledge_claim:{claim_entry}") == 1
    assert out["counts"]["knowledge_claims"] == 1


def test_ref_resolves_claim_and_observation_citation_graph(tmp_path):
    campaign = tmp_path / "campaign"
    fx = _prior_with_export(campaign)

    async def scenario(srv):
        claim = await srv.call("investigate_context", {
            "investigation_id": "", "ref": f"knowledge_claim:{fx['claim']}"})
        obs = await srv.call("investigate_context", {
            "investigation_id": "", "ref": f"observation:{fx['obs']}"})
        ext = await srv.call("investigate_context", {
            "investigation_id": "", "ref": "external_execution:1"})
        return claim, obs, ext

    claim, obs, ext = _run_server(fx["root"], scenario)
    assert claim["record"]["statement"].startswith("the oracle computes")
    assert claim["record"]["sources"] == [f"observation:{fx['obs']}"]
    assert obs["record"]["measured_property"] == "parity"
    assert obs["record"]["state"] == "active"
    # execution refs stay refused: command lines are outside the
    # metadata-only context contract
    assert ext["omitted"] is True


# --- the consultation path (registered LC store) -----------------------------

def _register(root: Path, *stores: Path) -> None:
    """Explicitly register knowledge stores for an investigation —
    authorization is registration, not directory markers."""
    allow = Path(root) / "authorized_stores.txt"
    allow.write_text(
        "\n".join(str(s) for s in stores) + "\n", encoding="utf-8")


def test_knowledge_dirs_serves_the_documented_sibling_reuse_path(tmp_path):
    campaign = tmp_path / "campaign"
    fx = _prior_with_export(campaign)
    scratch = campaign / "inv_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    rec = K.init_investigation(scratch,
                               "Does the new oracle admission need the "
                               "stagewise-game finding?", actor="test")
    _register(rec["root"], fx["root"])

    out = _run_server(scratch, lambda srv: srv.call(
        "investigate_context",
        {"investigation_id": rec["investigation_id"],
         "knowledge_dirs": [str(fx["root"])]}))
    scan = out["knowledge_scan"]
    assert scan["stores"] >= 1
    assert scan["claims_indexed"] >= 1
    assert scan["claims_returned"] >= 1  # relevant to the scratch question
    assert "ignored" not in scan or scan["ignored"] == []
    assert any(c["statement"].startswith("the oracle computes")
               for c in out["prior_knowledge"])


def test_knowledge_dirs_ignores_and_reports_foreign_paths(tmp_path):
    campaign = tmp_path / "campaign"
    fx = _prior_with_export(campaign)
    scratch = campaign / "inv_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    rec = K.init_investigation(scratch, "unrelated question?", actor="test")
    foreign = tmp_path / "elsewhere" / "not-a-sibling"
    foreign.mkdir(parents=True)
    _register(rec["root"], fx["root"])

    out = _run_server(scratch, lambda srv: srv.call(
        "investigate_context",
        {"investigation_id": rec["investigation_id"],
         "knowledge_dirs": [str(foreign), str(fx["root"])]}))
    scan = out["knowledge_scan"]
    ignored = scan.get("ignored", [])
    assert len(ignored) == 1
    assert "authorized_stores.txt" in ignored[0]["reason"]
    # the registered store still worked
    assert scan["claims_indexed"] >= 1


def test_knowledge_dirs_never_noops_silently(tmp_path):
    """A scan that finds nothing must say so: absent stores and empty
    results are reported, not indistinguishable from a skipped scan."""
    campaign = tmp_path / "campaign"
    empty = campaign / "inv_empty"
    empty.mkdir(parents=True, exist_ok=True)
    K.init_investigation(empty, "question", actor="test")
    scratch = campaign / "inv_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    rec = K.init_investigation(scratch, "other question", actor="test")
    _register(rec["root"], empty)

    out = _run_server(scratch, lambda srv: srv.call(
        "investigate_context",
        {"investigation_id": "", "knowledge_dirs": [str(empty)]}))
    scan = out["knowledge_scan"]
    assert scan["stores"] == 0
    assert scan["claims_indexed"] == 0
    assert scan["claims_returned"] == 0


def test_markdown_context_no_longer_crashes_the_server(tmp_path):
    campaign = tmp_path / "campaign"
    fx = _prior_with_export(campaign)

    import asyncio

    async def runner():
        async with Server(_server_params(fx["root"])) as srv:
            result = await srv.session.call_tool(
                "investigate_context",
                {"investigation_id": "", "format": "markdown"})
            return result

    result = asyncio.run(runner())
    assert not result.isError
    text = result.content[0].text
    assert "Does the oracle match the paper?" in text
