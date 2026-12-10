"""Dispatch: prompt construction (two-phase protocol) + headless agent runs.

The phase-1 gate is prompt protocol, not a hook — every dispatched hand must
answer from retained evidence BEFORE executing, and both phases are captured.
Agents are invoked headless via `claude -p` by default; EXPDESIGN_AGENT_CMD
overrides the command (tests point it at `cat`) — the command receives the
prompt on stdin and must print the response text to stdout.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

PHASE1_SENTINEL = "PHASE1 COMPLETE"

SIZING_NOTE = """
SIZING: size your phase-2 investigation to complete within the hand timeout.
A right-sized experiment resolves the question and stops — neither the
cheapest possible nor the most thorough, but the one the decision needs.
If your planned experiment will not finish, design a smaller discriminating
one instead."""

RETURN_FORMAT = """Return EXACTLY this structure and nothing else:
PHASE1: <your pre-execution answer to the decision question, 1-3 lines>
{sentinel}
PHASE2: <your answer after investigation, 1-3 lines>
EVIDENCE: <what you used or ran, by reference, one line>
EXECUTIONS: <count of commands/tests/experiments you ran>
COST_MINUTES: <approximate acquisition wall-minutes spent>"""


def build_hand_prompt(question: str, alternatives: list[dict],
                      unknowns: list[str], arm_note: str = "") -> str:
    alts = "\n".join(f"  - {a.get('name','?')}: {a.get('description','')}"
                     for a in alternatives)
    unks = "\n".join(f"  ? {u}" for u in unknowns)
    return f"""You are making an engineering decision by investigation.

DECISION QUESTION: {question}

ALTERNATIVES UNDER CONSIDERATION:
{alts}

CRITICAL UNKNOWNS:
{unks}
{arm_note}
PHASE 1 — MANDATORY, before ANY execution: do NOT run commands, tests, or
experiments. Reason from what is retained here (code, history, prior evidence)
ONLY, and write your provisional answer. This is scored separately: reuse
quality is judged before any spend.

PHASE 2 — now investigate however you see fit, within the investigation's
budget. Prefer the cheapest discriminator first (reading code and retained
test semantics is fidelity 0 and resolves more than intuition suggests).
{SIZING_NOTE}

{RETURN_FORMAT.format(sentinel=PHASE1_SENTINEL)}"""


def build_decide_prompt(question: str, gathered: list[dict]) -> str:
    items = "\n".join(f"  [{g['kind']}] {g['ref']} — {g.get('note','')}" for g in gathered)
    return f"""You are designing a pre-registered investigation for an engineering decision.

DECISION QUESTION: {question}

CONTEXT GATHERED (internal code first, then internal history, then external):
{items or "  (none recorded — gather context before designing)"}

Produce a JSON object with EXACTLY these keys:
- "question": the decision, restated sharply
- "alternatives": [{{"name","description"}}] — at least the proposed design
- "adversarial_baseline": {{"name","description","why_strongest",
    "rejected_candidates":[{{"name","why_rejected"}}]}} — the strongest SIMPLER
    counterproposal, constructed to win. Consider compositions of pieces already
    present (they exist in no paper). Name at least one weaker candidate you
    rejected and why.
- "critical_unknowns": what must be measured or checked to decide
- "experiment_ladder": [{{"fidelity":0-4,"description","est_cost"}}] — fidelity 0
  is analytical reading; escalate only when a level cannot resolve the question
- "budget": {{"max_acquisition_minutes":N,"max_wall_hours":N}}
- "stopping_rule": {{"outcomes":[{{"label","decision"}}]}} — >=2 rows, MUST
  include one labeled "inconclusive" whose decision routes somewhere (never
  scope expansion)
Output only the JSON."""


def build_challenge_prompt(prereg_doc: dict, prereg_id: int = None,
                           prereg_digest: str = None) -> str:
    ab = prereg_doc.get("adversarial_baseline", {})
    binding_block = ""
    if prereg_id is not None and prereg_digest:
        binding_block = f"""
PRE-REGISTRATION UNDER REVIEW: preregistration:{prereg_id}
sha256: {prereg_digest}
You MUST echo this binding exactly in your JSON as "_review_binding":
{{"id": {prereg_id}, "sha256": "{prereg_digest}"}}
If the pre-registration you were shown differs from this binding, stop and
report the mismatch instead of reviewing.
"""
    return f"""You are an adversarial challenger. Your ONLY job: determine whether the
proposed adversarial baseline is really the STRONGEST SIMPLER alternative to
the design under investigation — or whether a stronger one (especially a
COMPOSITION of pieces already available: better prompts, fresh reviewers,
existing caches, tuned incumbents) should replace it.
{binding_block}
DESIGN QUESTION: {prereg_doc.get('question','')}
PROPOSED BASELINE: {ab.get('name','')} — {ab.get('description','')}
CLAIMED WHY STREST: {ab.get('why_strongest','')}
REJECTED CANDIDATES: {ab.get('rejected_candidates', [])}

Ask: could a composition of the pieces we already have beat this? Is the
incumbent compared in its properly tuned form? Is any rejection lazy?

Return a JSON object with EXACTLY: "verdict" ("upheld"|"overturned"),
"reasoning", "strongest_alternative" (the name you would field),
"composition_question" (the specific composition you checked), and
"_review_binding" (copy the binding block above verbatim). Output only JSON."""


def run_agent(prompt: str, cwd: Path, timeout: int = 3600) -> tuple[str, float]:
    """Run the configured headless agent; returns (response_text, wall_seconds)."""
    cmd = os.environ.get("EXPDESIGN_AGENT_CMD", "claude -p --output-format json")
    argv = cmd.split()
    if argv[0] == "claude":
        # hands must be able to write/execute inside their arm worktree; the
        # default grants file edits plus scoped python (acceptEdits alone
        # auto-denies interpreters — measured in dogfood2)
        default_args = ("--permission-mode acceptEdits "
                        "--allowedTools Bash(python3:*)")
        argv = ["claude", "-p", "--output-format", "json"] + os.environ.get(
            "EXPDESIGN_AGENT_ARGS", default_args).split()
    t0 = time.time()
    try:
        proc = subprocess.run(argv, input=prompt, cwd=str(cwd), capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        partial = (e.stdout or b"").decode("utf-8", "replace") if isinstance(
            e.stdout, bytes) else (e.stdout or "")
        return f"__AGENT_TIMEOUT__ after {timeout}s\n{partial}", time.time() - t0
    except (OSError, ValueError) as e:
        return f"__AGENT_ERROR__ {type(e).__name__}: {e}", time.time() - t0
    wall = time.time() - t0
    out = proc.stdout.strip()
    # claude -p --output-format json wraps the text in {"result": ...}, but
    # warning/banner lines may precede the JSON object — find the first line
    # that begins a parseable JSON object.
    payload = None
    for line in out.splitlines():
        ls = line.strip()
        if ls.startswith("{"):
            try:
                payload = json.loads(ls)
                break
            except json.JSONDecodeError:
                continue
    if payload is None and out.startswith("{"):
        try:
            payload = json.loads(out)
        except json.JSONDecodeError:
            payload = None
    if isinstance(payload, dict) and "result" in payload:
        out = payload["result"]
    return out, wall


_HAND_RE = re.compile(
    r"PHASE1:\s*(?P<p1>.*?)\nPHASE1 COMPLETE\s*\nPHASE2:\s*(?P<p2>.*?)\n"
    r"EVIDENCE:\s*(?P<ev>.*?)\nEXECUTIONS:\s*(?P<ex>[^\n]*)\n?"
    r"COST_MINUTES:\s*(?P<cost>[^\n]*)", re.S)


def parse_hand(text: str) -> dict:
    m = _HAND_RE.search(text)
    if not m:
        return {"parse_ok": False, "phase1": None, "phase2": None,
                "evidence": None, "executions": None, "cost_minutes": None}
    def _clean(s): return " ".join(s.split())
    return {"parse_ok": True, "phase1": _clean(m.group("p1")),
            "phase2": _clean(m.group("p2")), "evidence": _clean(m.group("ev")),
            "executions": m.group("ex").strip(), "cost_minutes": m.group("cost").strip()}
