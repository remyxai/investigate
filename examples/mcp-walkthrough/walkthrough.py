#!/usr/bin/env python3
"""Verify an investigate MCP install in one minute — no agent, no API keys.

Drives the real MCP server over stdio with nothing but the Python standard
library, walking the full lifecycle: start -> predict -> decide -> challenge
(render, then submit an upheld verdict) -> lock -> evaluate -> close ->
context -> share. On success you have a closed investigation and a bundle
you can open in a browser or import elsewhere.

Usage:
  python walkthrough.py                    # uses the local checkout/venv
  python walkthrough.py investigate-mcp    # uses an installed command
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

WORKDIR = "walkthrough-demo"

DESIGN = {
    "question": "Does caching cut p95 latency for the read path?",
    "alternatives": [
        {"name": "candidate", "description": "response cache"},
        {"name": "baseline", "description": "current serving path"},
    ],
    "adversarial_baseline": {
        "name": "current serving path",
        "description": "the incumbent, measured as it runs today",
        "why_strongest": "fielded and maintained; any comparison must beat it",
        "rejected_candidates": [
            {"name": "client-side cache",
             "why_rejected": "changes two layers at once; confounds the read path"},
        ],
    },
    "critical_unknowns": ["p95 delta under the production read mix"],
    "experiment_ladder": [
        {"fidelity": 0, "description": "read p95 from existing dashboards",
         "est_cost": "0"},
        {"fidelity": 1, "description": "load-test candidate vs baseline",
         "est_cost": "20"},
    ],
    "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 2},
    "stopping_rule": {"outcomes": [
        {"label": "adopt", "decision": "enable the cache", "condition": "p95 down 20%+"},
        {"label": "reject", "decision": "keep the current path", "condition": "no meaningful delta"},
        {"label": "inconclusive", "decision": "re-scope the question", "condition": "mixed evidence"},
    ]},
}


class Client:
    """Minimal MCP stdio client: newline-delimited JSON-RPC, stdlib only."""

    def __init__(self, command: list[str], cwd: Path):
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd=str(cwd))
        self._next_id = 0

    def _send(self, payload: dict) -> None:
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": self._next_id,
                    "method": method, "params": params})
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"server closed during {method}")
            msg = json.loads(line)
            if msg.get("id") == self._next_id:
                if "error" in msg:
                    raise RuntimeError(f"{method} failed: {msg['error']}")
                return msg["result"]

    def notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def start(self) -> None:
        self.request("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "investigate-walkthrough", "version": "1.0"}})
        self.notify("notifications/initialized")

    def call(self, tool: str, args: dict) -> dict:
        result = self.request("tools/call", {"name": tool, "arguments": args})
        assert not result.get("isError"), f"{tool} errored: {result}"
        return json.loads(result["content"][0]["text"])

    def close(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


def step(label: str) -> None:
    print(f"  {label}")


def main() -> int:
    command = [sys.executable, "-m", "investigate_mcp.server"]
    if len(sys.argv) > 1:
        command = [sys.argv[1]]
    workdir = Path.cwd() / WORKDIR
    if workdir.exists():
        print(f"refused: {WORKDIR}/ already exists here; remove it to re-run")
        return 2
    workdir.mkdir()
    print(f"investigate MCP walkthrough (server: {' '.join(command)}, dir: {WORKDIR}/)")

    client = Client(command, workdir)
    try:
        client.start()
        step("server initialized over stdio")

        started = client.call("investigate_start", {"question": DESIGN["question"]})
        pred = started["prediction"]
        step(f"start: ledger at {started['root']}")
        step(f"routed: {pred['question_type']} "
             f"(fidelity {pred['predicted_fidelity']}, est ${pred['estimated_cost_usd']})")

        pred2 = client.call("investigate_predict",
                            {"question": "Quantum interference in fungal networks"})
        assert pred2["novelty"] == "novel"
        step("predict: novel questions refuse a cheap answer, route to methodology")

        submitted = client.call("investigate_decide", {
            "investigation_id": started.get("investigation_id", ""),
            "design": DESIGN})
        assert submitted["record_type"] == "prereg_submitted"
        step(f"decide: pre-registration {submitted['id']} submitted (draft, not locked)")

        rendered = client.call("investigate_challenge", {"investigation_id": ""})
        binding = rendered["review_binding"]
        verdict = {"_review_binding": binding, "verdict": "upheld",
                   "reasoning": "baseline, budget, ladder and stopping rule are present "
                                "and the incumbent is properly represented"}
        recorded = client.call("investigate_challenge", {
            "investigation_id": "", "challenge_doc": verdict})
        assert recorded["record_type"] == "challenge_recorded"
        step(f"challenge: round {recorded['round']}, verdict {recorded['verdict']} "
             f"(bound to design sha {binding['sha256'][:12]}…)")

        locked = client.call("investigate_decide", {
            "investigation_id": "", "design": DESIGN, "action": "lock"})
        assert locked["record_type"] == "prereg_locked"
        step(f"lock: pre-registration locked (dispatch is now cleared)")

        ev = client.call("investigate_evaluate", {
            "investigation_id": "", "fidelity": 0,
            "evidence": {"finding": "dashboards show p95 120ms flat; cache expected "
                                    "to absorb ~30% on hot keys"}})
        assert ev["record_type"] == "evidence_ingested"
        step(f"evaluate: F0 evidence recorded (digest {ev['sha'][:12]}…)")

        closed = client.call("investigate_close", {
            "investigation_id": "", "outcome": "adopt", "decision": "enable the cache"})
        assert closed["record_type"] == "closed"
        step(f"close: outcome '{closed['outcome']}', pre-committed decision: "
             f"{closed['pre_committed_decision']}")

        ctx = client.request("tools/call", {"name": "investigate_context",
                                            "arguments": {"investigation_id": "",
                                                          "format": "json"}})
        assert not ctx.get("isError")
        step("context: continuation context renders for the next agent")

        shared = client.call("investigate_share", {"investigation_id": ""})
        assert shared["mode"] == "local"
        step(f"share: bundle at {shared['bundle_path']}")
        step(f"share: viewer HTML at {shared['inline_html']} (open in a browser)")
    finally:
        client.close()

    print("\nOK: full lifecycle over MCP. Register the server in your agent with")
    print('{"mcpServers": {"investigate": {"command": "investigate-mcp"}}} and run')
    print("the same tools from Claude Code, Cursor, Windsurf or Codex.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
