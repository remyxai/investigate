"""MCP stdio server exposing the investigate methodology to any agent.

Every tool is a thin wrapper over :mod:`investigate.core` — the same functions
the CLI calls — so both surfaces share one SQLite ledger, one verb set, one
set of refusals. Tool names and schemas follow the interface validated by the
Node mock (REMYX-415 recovery comment); the implementation is Python end to
end.

Model: one investigation per working directory (``.investigate/`` beside the
project). ``investigation_id`` is accepted for interface compatibility and
resolves to the investigation in the server's working directory.

The adversarial challenge is two-phase by design: ``investigate_challenge``
returns the review prompt and the binding of the exact design version; a
reviewer (another agent session, another model, a colleague) returns a verdict
document that must cite that binding to be recorded. An automated reviewer
backend is a later phase and will slot in behind the same submit path.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Optional

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from investigate import core as K
from investigate.challenge_reviewer import reviewer_from_env
from investigate.core import InvestigateError
from investigate.intelligence import predict

mcp = FastMCP("investigate", instructions=(
    "Engineering decision intelligence: pre-register an investigation design, "
    "challenge it adversarially, acquire evidence on the cheapest sufficient "
    "fidelity, and close under a pre-committed stopping rule. One "
    "investigation per working directory; call investigate_start first, "
    "investigate_predict to route a question before spending."))


def _ok(record: dict) -> str:
    return json.dumps(record, indent=1, sort_keys=True)


def _guard(fn, *args, **kwargs) -> str:
    try:
        return _ok(fn(*args, **kwargs))
    except InvestigateError as e:
        return json.dumps({"record_type": "error", "code": e.code,
                           "message": str(e)}, indent=1)


@mcp.tool(description=("Start a new engineering investigation. Records the "
                       "question, creates the local ledger (.investigate/), "
                       "and returns the routing prediction for the question."))
def investigate_start(question: str) -> str:
    record = K.init_investigation(Path.cwd(), question)
    record["prediction"] = predict(question)
    return _ok(record)


@mcp.tool(description=("Assess a question before investigating: known/novel, "
                       "predicted fidelity, estimated cost, recommendation. "
                       "Known types route to cheap predicted fidelity; novel "
                       "questions should run the full methodology."))
def investigate_predict(question: str) -> str:
    record = predict(question)
    record["similar_investigations"] = []  # cross-investigation index: later phase
    return _ok(record)


@mcp.tool(description=("Pre-register the investigation design. action='submit' "
                       "records a draft (does NOT lock); after a challenge is "
                       "upheld, action='lock' locks it (dispatch and share "
                       "refuse against unlocked designs). design is ignored "
                       "for lock. When superseding a locked design, pass "
                       "amendment_note. Design shape: alternatives: [{name, "
                       "description}]; adversarial_baseline: {name, "
                       "description, why_strongest, rejected_candidates: "
                       "[{name, why_rejected}]}; critical_unknowns: [str]; "
                       "experiment_ladder: [{fidelity 0-4, description, "
                       "est_cost}] (est_cost may be 0); budget: "
                       "{max_acquisition_minutes, max_wall_hours}; "
                       "stopping_rule: {outcomes: [{label, decision, "
                       "condition?}]} with an explicit 'inconclusive' row."))
def investigate_decide(investigation_id: str, design: dict[str, Any],
                       action: str = "submit",
                       amendment_note: Optional[str] = None) -> str:
    if action == "lock":
        return _guard(K.decide_lock)
    if action != "submit":
        return _ok({"record_type": "error", "code": 2,
                    "message": "action must be 'submit' or 'lock'"})
    return _guard(K.decide_submit, design, None, amendment_note)


@mcp.tool(description=("Adversarial challenge. With no challenge_doc: if a "
                       "reviewer is configured (INVESTIGATE_REVIEWER_* env), "
                       "runs the review server-side and records the verdict; "
                       "otherwise returns the review prompt and the "
                       "review_binding (id + sha256) of the exact design "
                       "version for a human or second agent to review. With "
                       "challenge_doc: records the verdict, which must cite "
                       "that binding; a submission bound to a stale design "
                       "version is refused."))
def investigate_challenge(investigation_id: str,
                          challenge_doc: Optional[dict[str, Any]] = None,
                          actor: Optional[str] = None) -> str:
    if challenge_doc is None:
        config = reviewer_from_env()
        if config is not None:
            return _guard(K.challenge_auto_review, config, actor)
        return _guard(K.challenge_render_prompt)
    return _guard(K.challenge_submit, challenge_doc, actor)


@mcp.tool(description=("Record evidence at a fidelity level (F0 analytical, "
                       "F1 probe, F2 benchmark). The evidence object is stored "
                       "as a digest-ingested ledger record; one active payload "
                       "per fidelity rung (re-recording supersedes the prior)."))
def investigate_evaluate(investigation_id: str,
                         fidelity: Annotated[int, Field(ge=0, le=3)],
                         evidence: dict[str, Any]) -> str:
    root = K.resolve_root()
    fname = f"evidence_f{fidelity}.json"
    fpath = root.parent / fname
    fpath.write_text(json.dumps(evidence, indent=1, sort_keys=True))
    return _guard(K.ingest_evidence, fpath, f"f{fidelity}")


@mcp.tool(description=("Close the investigation under a pre-committed stopping "
                       "rule outcome. The outcome label must be one of the rows "
                       "registered in the design's stopping_rule; the decision "
                       "is the pre-committed decision of that row, never a "
                       "post-hoc choice."))
def investigate_close(investigation_id: str, outcome: str,
                      decision: str, rationale: Optional[str] = None,
                      limitations: Optional[str] = None) -> str:
    return _guard(K.close, outcome, rationale, limitations)


@mcp.tool(description=("Continuation context for any agent: lifecycle state, "
                       "active decision, evidence, gaps, reading order. Format: "
                       "json or markdown."))
def investigate_context(investigation_id: str,
                        format: str = "json") -> str:
    if format not in ("json", "markdown"):
        return _ok({"record_type": "error", "code": 2,
                    "message": "format must be json or markdown"})
    try:
        return K.context(fmt=format)
    except InvestigateError as e:
        return json.dumps({"record_type": "error", "code": e.code,
                           "message": str(e)}, indent=1)


@mcp.tool(description=("Compact correction workflow, two phases. Phase 1: pass "
                       "evidence_path to re-ingest corrected evidence and get a "
                       "revision brief (affected claims, expected revision sha). "
                       "Phase 2: pass outcome + presentation_path + revision_sha "
                       "to apply the revised close atomically; the sha binds the "
                       "apply to the reviewed evidence state."))
def investigate_revise(investigation_id: str,
                       evidence_path: Optional[str] = None,
                       outcome: Optional[str] = None,
                       presentation_path: Optional[str] = None,
                       revision_sha: Optional[str] = None,
                       rationale: Optional[str] = None,
                       limitations: Optional[str] = None) -> str:
    if evidence_path:
        return _guard(K.revise_evidence_brief, evidence_path, "evidence")
    if outcome:
        return _guard(K.revise_apply, outcome,
                      Path(presentation_path) if presentation_path else None,
                      revision_sha, rationale, limitations)
    return _ok({"record_type": "error", "code": 2,
                "message": "pass evidence_path (phase 1) or outcome + "
                           "presentation_path + revision_sha (phase 2)"})


@mcp.tool(description=("Export the investigation as a portable, "
                       "digest-manifested bundle (and self-contained viewer "
                       "HTML). Local by default: nothing leaves the machine "
                       "unless publish=true, which uploads a secret GitHub "
                       "gist via the gh CLI."))
def investigate_share(investigation_id: str, publish: bool = False,
                      public: bool = False, no_inline: bool = False) -> str:
    return _guard(K.share, publish, public, no_inline)


def main() -> int:
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
