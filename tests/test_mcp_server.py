"""End-to-end tests for the investigate MCP server.

These drive the real server as a subprocess over stdio MCP (the mock's
lesson: headless agents cannot discover scoped servers, so the protocol
itself is what must be tested). The shared-ledger test proves the MCP tools
read the same SQLite ledger the CLI writes.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parent.parent


def _server_params(cwd: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "investigate_mcp.server"],
        cwd=str(cwd),
    )


@pytest.fixture()
def venv_python():
    """Run against the same interpreter that has the mcp extra installed."""
    return sys.executable


class Server:
    """Async context-manager sugar so sync pytest tests can drive the server."""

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

    async def call(self, tool: str, args: dict) -> dict:
        result = await self.session.call_tool(tool, args)
        assert not result.isError, result.content
        return json.loads(result.content[0].text)

    async def list_tools(self) -> dict:
        result = await self.session.list_tools()
        tools = result[0] if isinstance(result, tuple) else result.tools
        return {t.name: t.inputSchema for t in tools}


def _run_server(cwd: Path, coro_fn):
    import asyncio

    async def runner():
        async with Server(_server_params(cwd)) as srv:
            return await coro_fn(srv)

    return asyncio.run(runner())


def _cli(cwd: Path, *argv) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "investigate.cli", *argv],
        cwd=cwd, capture_output=True, text=True)


def _write(path: Path, doc) -> str:
    path.write_text(json.dumps(doc, indent=1))
    return str(path)


MIN_PREREG = {
    "question": "Does caching cut p95 latency?",
    "alternatives": [
        {"name": "candidate", "description": "response cache"},
        {"name": "baseline", "description": "no cache"},
    ],
    "adversarial_baseline": {
        "name": "no cache",
        "description": "current serving path",
        "why_strongest": "simplest known-good configuration",
        "rejected_candidates": [
            {"name": "client cache", "why_rejected": "changes two layers at once"},
        ],
    },
    "critical_unknowns": ["p95 delta under production read mix"],
    "experiment_ladder": [
        {"fidelity": 0, "description": "read p95 from existing dashboards",
         "est_cost": "0"},
        {"fidelity": 1, "description": "load-test candidate vs baseline",
         "est_cost": "20"},
    ],
    "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 2},
    "stopping_rule": {"outcomes": [
        {"label": "adopt", "decision": "enable cache", "condition": "p95 -20%"},
        {"label": "reject", "decision": "keep no cache", "condition": "no delta"},
        {"label": "inconclusive", "decision": "re-scope the question",
         "condition": "mixed evidence"},
    ]},
}


def _verdict(binding, verdict="upheld", reasoning="design is sound: "
             "baseline, budget, ladder and stopping rule all present") -> dict:
    return {"_review_binding": binding, "verdict": verdict,
            "reasoning": reasoning}


def test_lists_all_nine_tools(tmp_path):
    async def go(srv):
        tools = await srv.list_tools()
        return tools

    tools = _run_server(tmp_path, go)
    expected = {"investigate_start", "investigate_predict", "investigate_decide",
                "investigate_challenge", "investigate_evaluate",
                "investigate_close", "investigate_context",
                "investigate_revise", "investigate_share"}
    assert expected <= set(tools)
    # contract shapes from the validated mock
    assert tools["investigate_start"]["required"] == ["question"]
    assert tools["investigate_evaluate"]["required"] == [
        "investigation_id", "fidelity", "evidence"]
    assert tools["investigate_close"]["required"] == [
        "investigation_id", "outcome", "decision"]


def test_start_predict_route_and_refuse_outside_investigation(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": "Should we add response caching?"})
        pred = await srv.call("investigate_predict",
                              {"question": "Are benchmark claims reproducible?"})
        return started, pred

    started, pred = _run_server(tmp_path, go)
    assert started["record_type"] == "investigation"
    assert (tmp_path / ".investigate" / "ledger.db").exists()
    assert started["prediction"]["question_type"] == "performance_optimization"
    assert started["prediction"]["novelty"] == "known"
    assert pred["question_type"] == "claims_audit"
    assert pred["predicted_fidelity"] == 0

    # novel questions route to the methodology, not a fake prediction
    async def go2(srv):
        return await srv.call("investigate_predict",
                              {"question": "Quantum interference in fungal networks"})
    novel = _run_server(tmp_path, go2)
    assert novel["novelty"] == "novel"
    assert novel["predicted_fidelity"] is None


def test_start_refuses_second_investigation(tmp_path):
    async def go(srv):
        return await srv.call("investigate_start", {"question": "x"})

    first = _run_server(tmp_path, go)
    assert first["record_type"] == "investigation"

    import asyncio
    from mcp import ClientSession

    async def go2():
        async with Server(_server_params(tmp_path)) as srv:
            result = await srv.session.call_tool("investigate_start", {"question": "y"})
            return result

    result = asyncio.run(go2())
    assert result.isError or json.loads(result.content[0].text)["record_type"] == "error"


def test_full_lifecycle_over_mcp(tmp_path):
    """start -> decide -> challenge(render+submit) -> lock -> evaluate -> close."""
    async def go(srv):
        steps = {}
        steps["start"] = await srv.call("investigate_start",
                                        {"question": MIN_PREREG["question"]})
        iid = steps["start"]["investigation_id"]
        steps["decide"] = await srv.call(
            "investigate_decide",
            {"investigation_id": iid, "design": MIN_PREREG})
        rendered = await srv.call("investigate_challenge", {"investigation_id": iid})
        steps["rendered"] = rendered
        binding = rendered["review_binding"]
        steps["challenge"] = await srv.call(
            "investigate_challenge",
            {"investigation_id": iid,
             "challenge_doc": _verdict(binding), "actor": "reviewer"})
        steps["lock"] = await srv.call(
            "investigate_decide",
            {"investigation_id": iid, "design": MIN_PREREG, "action": "lock"})
        steps["evaluate"] = await srv.call(
            "investigate_evaluate",
            {"investigation_id": iid, "fidelity": 1,
             "evidence": {"p95_before_ms": 120, "p95_after_ms": 90}})
        steps["close"] = await srv.call(
            "investigate_close",
            {"investigation_id": iid, "outcome": "adopt",
             "decision": "enable cache"})
        steps["context"] = await srv.call(
            "investigate_context", {"investigation_id": iid, "format": "json"})
        return steps

    steps = _run_server(tmp_path, go)
    assert steps["decide"]["record_type"] == "prereg_submitted"
    assert steps["rendered"]["review_binding"]["sha256"]
    assert steps["challenge"]["record_type"] == "challenge_recorded"
    assert steps["challenge"]["verdict"] == "upheld"
    assert steps["evaluate"]["record_type"] == "evidence_ingested"
    assert (tmp_path / "evidence_f1.json").exists()
    assert steps["close"]["record_type"] == "closed"
    assert steps["close"]["pre_committed_decision"] == "enable cache"
    ctx = steps["context"]
    assert "investigation" in ctx and "lifecycle" in ctx


def test_close_refuses_unregistered_outcome(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG})
        rendered = await srv.call("investigate_challenge", {"investigation_id": iid})
        await srv.call("investigate_challenge",
                       {"investigation_id": iid,
                        "challenge_doc": _verdict(rendered["review_binding"])})
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG,
                        "action": "lock"})
        return await srv.session.call_tool(
            "investigate_close",
            {"investigation_id": iid, "outcome": "ship_it", "decision": "ship"})

    import asyncio
    result = asyncio.run(_wrap(tmp_path, go))
    body = json.loads(result.content[0].text)
    assert body["record_type"] == "error"
    assert "not a pre-committed row" in body["message"]


async def _wrap(cwd, coro_fn):
    async with Server(_server_params(cwd)) as srv:
        return await coro_fn(srv)


def test_stale_challenge_binding_refused(tmp_path):
    """Submit a challenge bound to design v1 after the design was amended."""
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG})
        first = await srv.call("investigate_challenge", {"investigation_id": iid})
        # amend: resubmit the design with a changed budget
        amended = json.loads(json.dumps(MIN_PREREG))
        amended["budget"]["max_acquisition_minutes"] = 60
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": amended})
        stale = dict(first["review_binding"])
        return await srv.session.call_tool(
            "investigate_challenge",
            {"investigation_id": iid,
             "challenge_doc": {"_review_binding": stale, "verdict": "upheld"}})

    import asyncio
    result = asyncio.run(_wrap(tmp_path, go))
    body = json.loads(result.content[0].text)
    assert body["record_type"] == "error"
    assert "binding mismatch" in body["message"]


def test_shared_ledger_cli_writes_mcp_reads(tmp_path):
    """The success criterion: the CLI and the MCP server share one ledger."""
    init = _cli(tmp_path, "init", "Does batching hurt throughput?")
    assert init.returncode == 0
    iid = json.loads(init.stdout)["investigation_id"]
    assert _cli(tmp_path, "gather", "--kind", "internal-code",
                "--ref", "src/batch.py").returncode == 0

    async def go(srv):
        return await srv.call("investigate_context",
                              {"investigation_id": iid, "format": "json"})

    ctx = _run_server(tmp_path, go)
    assert ctx["investigation"]["question"] == "Does batching hurt throughput?"
    assert ctx["counts"]["gathered"] == 1

    # and the reverse: MCP writes, CLI reads
    async def go3(srv):
        return await srv.call("investigate_evaluate",
                              {"investigation_id": iid, "fidelity": 0,
                               "evidence": {"finding": "batching amortizes"}})

    _run_server(tmp_path, go3)
    ledger = _cli(tmp_path, "ledger")
    summary = json.loads(ledger.stdout)
    kinds = [e["kind"] for e in summary["entries"]]
    assert "evidence" in kinds


def test_revise_two_phase_over_mcp(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG})
        rendered = await srv.call("investigate_challenge", {"investigation_id": iid})
        await srv.call("investigate_challenge",
                       {"investigation_id": iid,
                        "challenge_doc": _verdict(rendered["review_binding"])})
        await srv.call("investigate_evaluate",
                       {"investigation_id": iid, "fidelity": 1,
                        "evidence": {"p95_before_ms": 120, "p95_after_ms": 90}})
        await srv.call("investigate_close",
                       {"investigation_id": iid, "outcome": "adopt",
                        "decision": "enable cache"})
        # phase 1: corrected evidence -> brief
        corrected = tmp_path / "corrected.json"
        corrected.write_text(json.dumps({"p95_before_ms": 120, "p95_after_ms": 118}))
        brief = await srv.call("investigate_revise",
                               {"investigation_id": iid,
                                "evidence_path": str(corrected)})
        # phase 2: bound apply with a re-authored presentation
        pres = tmp_path / "presentation.json"
        pres.write_text(json.dumps({
            "challenges": [{"title": "baseline adequacy", "kind": "design_gap",
                            "ref": "challenge:1", "sources": ["challenge:1"],
                            "finding": "tuned incumbent is the right baseline",
                            "resolution": "kept"}],
            "discoveries": [{"title": "p95 effect", "kind": "factual_finding",
                             "sources": ["evidence:1"],
                             "finding": "p95 120ms -> 118ms after correction"}],
            "reused_knowledge": [{"learned": "measure before optimizing",
                                  "applied": "measured both arms",
                                  "source": "gathered:1"}],
        }))
        applied = await srv.call(
            "investigate_revise",
            {"investigation_id": iid, "outcome": "adopt",
             "presentation_path": str(pres),
             "revision_sha": brief["expected_revision"]["sha"]})
        return brief, applied

    brief, applied = _run_server(tmp_path, go)
    assert brief["record_type"] == "revision_brief"
    assert brief["expected_revision"]["sha"]
    assert applied["record_type"] == "revision_applied"
    assert applied["close_ref"].startswith("close:")
    assert applied["revision_sha"] == brief["expected_revision"]["sha"]


def test_published_fidelity_schema_has_bounds(tmp_path):
    """Contract after the REMYX-424 reconciliation: designs register
    F0-F4 rungs, so the evaluate schema bounds fidelity 0..4."""
    async def go(srv):
        tools = await srv.list_tools()
        return tools["investigate_evaluate"]

    schema = _run_server(tmp_path, go)
    fid = schema["properties"]["fidelity"]
    assert fid.get("minimum") == 0 and fid.get("maximum") == 4


def test_evaluate_refuses_out_of_range_fidelity(tmp_path):
    import asyncio
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        return await srv.session.call_tool(
            "investigate_evaluate",
            {"investigation_id": iid, "fidelity": 99, "evidence": {"x": 1}})

    result = asyncio.run(_wrap(tmp_path, go))
    assert result.isError


def test_decide_lock_action_and_amendment_note(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        sub1 = await srv.call("investigate_decide",
                              {"investigation_id": iid, "design": MIN_PREREG})
        rendered = await srv.call("investigate_challenge", {"investigation_id": iid})
        await srv.call("investigate_challenge",
                       {"investigation_id": iid,
                        "challenge_doc": _verdict(rendered["review_binding"])})
        locked = await srv.call("investigate_decide",
                                {"investigation_id": iid, "design": MIN_PREREG,
                                 "action": "lock"})
        amended = json.loads(json.dumps(MIN_PREREG))
        amended["budget"]["max_acquisition_minutes"] = 90
        resub = await srv.call(
            "investigate_decide",
            {"investigation_id": iid, "design": amended,
             "amendment_note": "raised budget after the upheld challenge"})
        bad = await srv.session.call_tool(
            "investigate_decide",
            {"investigation_id": iid, "design": MIN_PREREG, "action": "frobnicate"})
        return sub1, locked, resub, bad

    sub1, locked, resub, bad = _run_server(tmp_path, go)
    assert locked["record_type"] == "prereg_locked"
    assert resub["record_type"] == "prereg_submitted"
    assert resub["id"] > sub1["id"]          # a new draft, superseding the locked one
    body = json.loads(bad.content[0].text)
    assert body["record_type"] == "error" and "action" in body["message"]


def test_share_refuses_unlocked_prereg(tmp_path):
    import asyncio
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG})
        return await srv.session.call_tool("investigate_share", {"investigation_id": iid})

    result = asyncio.run(_wrap(tmp_path, go))
    body = json.loads(result.content[0].text)
    assert body["record_type"] == "error"
    assert "locked pre-registration" in body["message"]
    assert not (tmp_path / "investigation_bundle.json").exists()


def test_share_local_bundle_then_cli_import_round_trip(tmp_path):
    """REMYX-415 success criterion: what one agent exports, another agent
    imports from a fresh directory and continues."""
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG})
        rendered = await srv.call("investigate_challenge", {"investigation_id": iid})
        await srv.call("investigate_challenge",
                       {"investigation_id": iid,
                        "challenge_doc": _verdict(rendered["review_binding"])})
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG,
                        "action": "lock"})
        await srv.call("investigate_evaluate",
                       {"investigation_id": iid, "fidelity": 1,
                        "evidence": {"p95_before_ms": 120, "p95_after_ms": 90}})
        await srv.call("investigate_close",
                       {"investigation_id": iid, "outcome": "adopt",
                        "decision": "enable cache"})
        return await srv.call("investigate_share", {"investigation_id": iid})

    shared = _run_server(tmp_path, go)
    assert shared["mode"] == "local"
    assert Path(shared["bundle_path"]).exists()
    assert Path(shared["inline_html"]).exists()
    assert "window._embeddedBundle" in Path(shared["inline_html"]).read_text()

    collaborator = tmp_path / "collaborator"
    collaborator.mkdir()
    imported = _cli(collaborator, "import", shared["bundle_path"])
    assert imported.returncode == 0, imported.stderr
    ctx = _cli(collaborator, "context")
    assert "Does caching cut p95 latency?" in ctx.stdout
    assert imported.stdout.count("investigation_imported") == 1


def test_unknown_investigation_id_refuses_including_reads(tmp_path):
    """REMYX-424: every scoped tool (reads included) binds the claimed id
    to the ledger; a mismatch refuses before any mutation."""
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        ghost = await srv.session.call_tool(
            "investigate_context",
            {"investigation_id": "inv_from_another_galaxy", "format": "json"})
        ghost_eval = await srv.session.call_tool(
            "investigate_evaluate",
            {"investigation_id": "inv_from_another_galaxy", "fidelity": 0,
             "evidence": {"x": 1}})
        ok_ctx = await srv.call("investigate_context",
                                {"investigation_id": iid, "format": "json"})
        return iid, ghost, ghost_eval, ok_ctx

    iid, ghost, ghost_eval, ok_ctx = _run_server(tmp_path, go)
    for body_text in (ghost.content[0].text, ghost_eval.content[0].text):
        body = json.loads(body_text)
        assert body["record_type"] == "error"
        assert "unknown investigation_id" in body["message"]
        assert iid in body["message"]  # actionable: names the actual id
    # nothing was written by the refused calls
    assert not (tmp_path / "evidence_f0.json").exists()
    ok = ok_ctx if isinstance(ok_ctx, dict) else json.loads(ok_ctx)
    assert ok["investigation"]["investigation_id"] == iid


def test_empty_id_targets_workspace_and_carries_stable_id(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        ctx = await srv.call("investigate_context",
                             {"investigation_id": "", "format": "json"})
        return started, ctx

    started, ctx = _run_server(tmp_path, go)
    assert ctx["investigation"]["investigation_id"] == \
        started["investigation_id"]


def test_context_ref_resolves_a_stored_record(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        await srv.call("investigate_decide",
                       {"investigation_id": iid, "design": MIN_PREREG})
        return await srv.call("investigate_context",
                              {"investigation_id": iid,
                               "format": "json", "ref": "preregistration:1"})

    ref_doc = _run_server(tmp_path, go)
    assert ref_doc["ref"] == "preregistration:1"
    assert ref_doc["record"]["status"] == "draft"
    assert ref_doc["record"]["question"] == MIN_PREREG["question"]


def test_revise_refuses_paths_outside_workspace(tmp_path):
    async def go(srv):
        started = await srv.call("investigate_start",
                                 {"question": MIN_PREREG["question"]})
        iid = started["investigation_id"]
        secret = tmp_path.parent / "outside.json"
        secret.write_text(json.dumps({"v": 1}))
        return await srv.session.call_tool(
            "investigate_revise",
            {"investigation_id": iid, "evidence_path": str(secret)})

    result = _run_server(tmp_path, go)
    body = json.loads(result.content[0].text)
    assert body["record_type"] == "error"
    assert "outside the investigation workspace" in body["message"]
