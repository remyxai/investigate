"""MCP stdio server exposing the investigate methodology to any agent.

Every tool is a thin wrapper over :mod:`investigate.core` — the same functions
the CLI calls — so both surfaces share one SQLite ledger, one verb set, one
set of refusals. Tool names and schemas follow the interface validated by the
Node mock; the implementation is Python end to
end.

Model: one investigation per working directory (``.investigate/`` beside the
project). Every scoped tool — reads included — authorizes the claimed
``investigation_id`` against the ledger's stable id: a mismatched
or unknown id refuses before any mutation; an empty/unset id targets the
workspace investigation (documented migration path for pre-id clients).
``investigate_start`` returns the stable id; carry it in subsequent calls.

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

mcp = FastMCP("investigate", instructions=(
    "Engineering decision intelligence: pre-register an investigation design, "
    "challenge it adversarially, acquire evidence on the cheapest sufficient "
    "fidelity, and close under a pre-committed stopping rule. One "
    "investigation per working directory; call investigate_start first "
    "(it returns the stable investigation_id — pass it to every scoped "
    "tool), investigate_predict to route a question before spending."))


def _ok(record: dict) -> str:
    return json.dumps(record, indent=1, sort_keys=True)


def _guard(fn, *args, **kwargs) -> str:
    try:
        return _ok(fn(*args, **kwargs))
    except InvestigateError as e:
        return json.dumps({"record_type": "error", "code": e.code,
                           "message": str(e)}, indent=1)


def _auth(investigation_id: Optional[str]) -> Path:
    """Bind the tool call to the ledger's stable investigation id before
    anything runs. Raises InvestigateError on mismatch (no mutation)."""
    _led, _iid = K.authorize(investigation_id)
    _led.close()
    return K.resolve_root()


@mcp.tool(description=("Start a new engineering investigation. Records the "
                       "question, creates the local ledger (.investigate/) "
                       "with a stable opaque investigation_id, and returns "
                       "the routing prediction for the question — persisted "
                       "immediately as the decision-time record. Pass the "
                       "returned investigation_id to every subsequent tool."))
def investigate_start(question: str) -> str:
    return _guard(K.init_investigation, Path.cwd(), question, "mcp")


@mcp.tool(description=("Assess a question before investigating: known/novel, "
                       "predicted fidelity, estimated cost, recommendation. "
                       "Read-only preview — nothing is recorded. Known types "
                       "route to cheap predicted fidelity; novel questions "
                       "should run the full methodology."))
def investigate_predict(question: str) -> str:
    from investigate.intelligence import predict
    from investigate import compiler as Comp
    from investigate import registry as R
    from pathlib import Path
    record = predict(question)
    # Fill similar_investigations from the compiler
    try:
        # Use the investigation's parent dir as the default scan root
        from investigate.ledger import find_root
        root = find_root()
        dirs = [root.parent]
    except SystemExit:
        dirs = [Path.cwd()]
    reg = R.scan(dirs)
    if reg:
        compiled = Comp.compile_knowledge(question, "", reg, max_claims=3)
        record["similar_investigations"] = [
            {"claim_id": c["claim_id"], "version": c["version"],
             "statement": c["statement"][:150],
             "relevance": c["relevance_score"],
             "investigation_id": c["investigation_id"],
             "applicability_conditions": c.get("applicability_conditions"),
             "exclusion_conditions": c.get("exclusion_conditions")}
            for c in compiled
        ]
    else:
        record["similar_investigations"] = []
    return _ok(record)


@mcp.tool(description=("Pre-register the investigation design. action='submit' "
                       "records a draft (does NOT lock); after a challenge is "
                       "upheld, action='lock' locks it (evaluate rungs, close "
                       "and share refuse against unlocked designs). design is "
                       "ignored for lock. Amending a locked design requires "
                       "amendment_note and invalidates the prior challenge "
                       "and lock. Design shape: alternatives: [{name, "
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
    def run():
        root = _auth(investigation_id)
        if action == "lock":
            return K.decide_lock(root, "mcp")
        if action != "submit":
            return {"record_type": "error", "code": 2,
                    "message": "action must be 'submit' or 'lock'"}
        return K.decide_submit(design, "mcp", amendment_note, root)
    return _guard(run)


@mcp.tool(description=("Adversarial challenge. With no challenge_doc: if a "
                       "reviewer is configured (INVESTIGATE_REVIEWER_* env), "
                       "runs the review server-side and records the verdict; "
                       "otherwise returns the review prompt and the "
                       "review_binding (id + sha256) of the exact design "
                       "version for a human or second agent to review. With "
                       "challenge_doc: records the verdict, which must cite "
                       "that binding; a submission bound to a stale design "
                       "version is refused. Refused against a closed "
                       "investigation."))
def investigate_challenge(investigation_id: str,
                          challenge_doc: Optional[dict[str, Any]] = None,
                          actor: Optional[str] = None) -> str:
    def run():
        root = _auth(investigation_id)
        if challenge_doc is None:
            config = reviewer_from_env()
            if config is not None:
                return K.challenge_auto_review(config, actor, root)
            return K.challenge_render_prompt(root)
        return K.challenge_submit(challenge_doc, actor, root)
    return _guard(run)


@mcp.tool(description=("Record evidence at a design-registered fidelity rung "
                       "(F0 analytical, F1 probe, F2 benchmark, F3-F4 higher-"
                       "fidelity stages the design registered). The rung must "
                       "be one the locked design registered; evidence recorded "
                       "after the design locks is admissible for close, earlier "
                       "records are kept as exploratory. The payload is stored "
                       "atomically as a digest-ingested ledger record; one "
                       "active payload per rung (re-recording supersedes the "
                       "prior). Refused after close: corrections go through "
                       "investigate_revise."))
def investigate_evaluate(investigation_id: str,
                         fidelity: Annotated[int, Field(ge=0, le=4)],
                         evidence: dict[str, Any]) -> str:
    def run():
        root = _auth(investigation_id)
        return K.record_evidence(evidence, fidelity, "", root, "mcp")
    return _guard(run)


@mcp.tool(description=("Close the investigation under a pre-committed stopping "
                       "rule outcome. The outcome label must be one of the rows "
                       "registered in the design's stopping_rule; the design "
                       "must be locked with its challenge upheld. decision must "
                       "equal the pre-committed decision of that row, never a "
                       "post-hoc choice. The close records its evidence basis; "
                       "a confirmed/refuted label resting on zero admissible "
                       "evidence is flagged as an explicit warning."))
def investigate_close(investigation_id: str, outcome: str,
                      decision: str, rationale: Optional[str] = None,
                      limitations: Optional[str] = None) -> str:
    def run():
        root = _auth(investigation_id)
        return K.close(outcome, rationale, limitations, decision, root, "mcp")
    return _guard(run)


@mcp.tool(description=("Continuation context for any agent: lifecycle state, "
                       "stable investigation id, active decision, evidence, "
                       "knowledge claims, gaps, reading order. Format: json "
                       "or markdown. With ref: resolve one stored record "
                       "instead. With knowledge_dirs: include compiled prior "
                       "claims from the local knowledge registry. knowledge_dirs "
                       "entries are authorized only when inside this "
                       "investigation's workspace or registered in the "
                       "workspace's .investigate/authorized_stores.txt — "
                       "directory markers are not authorization; anything "
                       "else is ignored and reported in knowledge_scan, "
                       "never silently."))
def investigate_context(investigation_id: str, format: str = "json",
                        ref: Optional[str] = None,
                        knowledge_dirs: Optional[list[str]] = None) -> str:
    if format not in ("json", "markdown"):
        return _ok({"record_type": "error", "code": 2,
                    "message": "format must be json or markdown"})
    if ref and format != "json":
        return _ok({"record_type": "error", "code": 2,
                    "message": "ref context currently supports json only"})
    def run():
        root = _auth(investigation_id)
        authorized: list = []
        ignored: list = []
        if knowledge_dirs:
            authorized, ignored = _authorize_knowledge_dirs(root, knowledge_dirs)
        result = K.context(ref=ref, fmt=format, root=root,
                           registry_dirs=authorized or None)
        if format != "json":
            return result  # rendered markdown is not JSON; return as text
        body = json.loads(result)
        if knowledge_dirs and ignored:
            # Reported outside the digest-covered context fields: the scan
            # report describes this call's authorization decisions, not
            # investigation state. An all-refused scan still states its
            # zeros — a refused scan must be distinguishable from a scan
            # that ran and indexed nothing.
            scan = body.setdefault("knowledge_scan", {})
            if not authorized:
                scan.update({"stores": 0, "claims_indexed": 0,
                             "claims_returned": 0})
            scan["ignored"] = ignored
        return body
    return _guard(run)


AUTHORIZED_STORES_FILENAME = "authorized_stores.txt"


def _read_authorized_stores(root: Path) -> list[Path]:
    """The workspace's explicit knowledge-store registration.

    ``<workspace>/.investigate/authorized_stores.txt`` — one path per
    line, ``#`` comments and blank lines ignored. Paths may be absolute
    or relative to the workspace. Each entry authorizes the entry itself
    and its subtree: the operator chooses how broad to grant. Entries are
    resolved, so a symlinked entry authorizes exactly what it points at —
    nothing wider. A missing file authorizes nothing beyond the workspace.
    """
    allowlist = Path(root) / AUTHORIZED_STORES_FILENAME
    if not allowlist.is_file():
        return []
    workspace = root.parent.resolve()
    roots = []
    try:
        text = allowlist.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        p = Path(entry)
        if not p.is_absolute():
            p = workspace / p
        try:
            roots.append(p.resolve())
        except OSError:
            continue
    return roots


def _authorize_knowledge_dirs(root: Path, knowledge_dirs: list):
    """Authorize caller-supplied knowledge directories.

    The MCP surface must not scan arbitrary caller-supplied paths, and a
    recognizable directory structure is NOT an authorization boundary:
    an ``.investigate/`` or Learning Contract marker only identifies a
    candidate store; it grants nothing. A directory is authorized when it
    is inside this investigation's workspace, OR when it is registered in
    the workspace's ``.investigate/authorized_stores.txt`` (the entry or
    its subtree). Anything else — including unregistered sibling
    investigations and symlinked markers — is ignored and reported,
    never silently dropped.
    """
    workspace = root.parent.resolve()
    registered = _read_authorized_stores(root)
    authorized, ignored = [], []
    for d in knowledge_dirs:
        try:
            resolved = Path(d).resolve()
        except OSError:
            ignored.append({"dir": d, "reason": "unresolvable path"})
            continue
        if resolved == workspace or workspace in resolved.parents:
            authorized.append(resolved)
            continue
        if any(resolved == r or r in resolved.parents for r in registered):
            authorized.append(resolved)
            continue
        ignored.append({
            "dir": d,
            "reason": "outside this workspace and not registered in "
                      ".investigate/authorized_stores.txt (directory "
                      "markers are not authorization)"})
    return authorized, ignored


@mcp.tool(description=("Compact correction workflow, two phases. Phase 1: pass "
                       "evidence_path (inside the investigation workspace) to "
                       "re-ingest corrected evidence and get a revision brief "
                       "(affected claims, expected revision sha). Phase 2: pass "
                       "outcome + presentation_path + revision_sha to apply the "
                       "revised close atomically; the sha binds the apply to "
                       "the reviewed evidence state. Paths must resolve inside "
                       "the workspace; the server never reads caller files "
                       "from arbitrary locations."))
def investigate_revise(investigation_id: str,
                       evidence_path: Optional[str] = None,
                       outcome: Optional[str] = None,
                       presentation_path: Optional[str] = None,
                       revision_sha: Optional[str] = None,
                       rationale: Optional[str] = None,
                       limitations: Optional[str] = None) -> str:
    def run():
        root = _auth(investigation_id)
        workspace = Path(root).parent
        if evidence_path:
            safe = K.contained_path(evidence_path, workspace, "evidence_path")
            return K.revise_evidence_brief(safe, "evidence", "", root, "mcp")
        if outcome:
            safe_pres = (K.contained_path(presentation_path, workspace,
                                          "presentation_path")
                         if presentation_path else None)
            return K.revise_apply(outcome, safe_pres, revision_sha,
                                  rationale, limitations, root, "mcp")
        return {"record_type": "error", "code": 2,
                "message": "pass evidence_path (phase 1) or outcome + "
                           "presentation_path + revision_sha (phase 2)"}
    return _guard(run)


@mcp.tool(description=("Export the investigation as a portable, "
                       "digest-manifested bundle (and self-contained viewer "
                       "HTML). Local by default: nothing leaves the machine "
                       "unless publish=true, which uploads a secret GitHub "
                       "gist via the gh CLI and — like local share — requires "
                       "a locked design."))
def investigate_share(investigation_id: str, publish: bool = False,
                      public: bool = False, no_inline: bool = False) -> str:
    def run():
        root = _auth(investigation_id)
        return K.share(publish, public, no_inline, root, "mcp")
    return _guard(run)


def main() -> int:
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
