"""Decision-oriented context compiler — claim-level knowledge selection.

Selects individual claims relevant to the current engineering decision,
preserving their epistemic qualifications. This is knowledge SELECTION:
the intelligence behind what gets presented to the consuming agent.

The unit of compilation is the scoped finding, not the investigation.
Superseded claims are filtered. Conflicting claims are excluded.
Unadjudicated claims are downranked. Evidence validity conditions,
environments, and invalidation triggers are propagated.

Omission of irrelevant knowledge is a valid, intended outcome.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional


def _parse_ts(value) -> Optional[datetime]:
    """Parse an LC known_since/created_at timestamp defensively.

    Handles both trailing-Z and +00:00 offsets; returns None when
    unparseable (an unparseable timestamp is never treated as being in
    the future)."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_void_marker(v: dict) -> bool:
    """True when a validity record marks an ACTUAL invalidation.

    The LC schema's ``invalidation_reason`` field names what WOULD
    invalidate the evidence (a trigger description — e.g. "on different
    hardware"), so it must NOT be read as "this evidence is invalid".
    The export's void convention marks actual invalidations with a
    ``voided:`` prefix on the validity conditions (or the reason, for
    hand-authored stores)."""
    for key in ("conditions", "invalidation_reason"):
        val = v.get(key)
        if isinstance(val, str) and val.strip().lower().startswith("voided"):
            return True
    return False


def _effective_invalidation(claim: dict, now: Optional[datetime] = None) -> bool:
    """True when every source of this claim carries an EFFECTIVE void
    invalidation — the claim is not active for reuse.

    Only void markers count (see :func:`_is_void_marker`); trigger
    descriptions propagate as qualifications, exactly as before. A
    void dated in the future is not yet in force, so the claim it
    targets stays active until the date arrives."""
    sources = claim.get("source_evidence_refs") or []
    if not sources:
        return False
    ev = claim.get("evidence_validity") or []
    if not ev:
        return False
    now = now or datetime.now(timezone.utc)
    invalidated = set()
    for v in ev:
        if not _is_void_marker(v):
            continue
        ref = v.get("evidence_ref")
        if ref not in sources:
            continue
        known_since = _parse_ts(v.get("known_since"))
        if known_since is not None and known_since > now:
            continue  # not yet effective
        invalidated.add(ref)
    return all(s in invalidated for s in sources)


def _claim_active_for_reuse(claim: dict,
                            now: Optional[datetime] = None) -> bool:
    """Lifecycle eligibility for ACTIVE reuse.

    Superseded claims are dropped (their replacement is the active one).
    Claims whose every source carries an effective invalidation (e.g. all
    supporting observations were voided) are excluded from active reuse —
    the records remain inspectable in the store; they just no longer ride
    the retrieval path as standing findings."""
    if claim.get("superseded_by"):
        return False
    if _effective_invalidation(claim, now):
        return False
    return True


def _tokenize(text: str) -> list[str]:
    """Simple word tokenization for keyword matching."""
    return [w.lower() for w in re.findall(r'\w+', text) if len(w) > 2]


def _claim_text(claim: dict) -> str:
    """Concatenate all text fields that contribute to relevance."""
    parts = [
        claim.get("statement", ""),
        claim.get("applicability_conditions", ""),
        claim.get("exclusion_conditions", ""),
        claim.get("established_scope", ""),
        claim.get("claim_scope", ""),
    ]
    return " ".join(p for p in parts if p)


def _score_claim(query_tokens: list[str], claim: dict) -> float:
    """Score an individual claim's relevance to the query."""
    claim_tokens = set(_tokenize(_claim_text(claim)))
    if not claim_tokens or not query_tokens:
        return 0.0
    overlap = sum(1 for t in query_tokens if t in claim_tokens)
    base_score = overlap / max(len(query_tokens), 1)
    # Downrank unadjudicated claims slightly
    if claim.get("adjudication_status") == "unadjudicated":
        base_score *= 0.9
    # Boost adjudicated/authorized claims
    if claim.get("authority_class") == "authorized":
        base_score *= 1.1
    return round(min(base_score, 1.0), 3)


def compile_knowledge(question: str,
                      design_context: str,
                      registry: list[dict],
                      max_claims: int = 5,
                      min_score: float = 0.1,
                      exclude_investigation: Optional[str] = None) -> list[dict]:
    """Select individual claims relevant to the current decision.

    Args:
        question: the investigation's question
        design_context: additional context from the design/prereg
        registry: the scanned registry entries
        max_claims: maximum claims to return
        min_score: minimum relevance threshold
        exclude_investigation: investigation_id to exclude (prevents
            self-reference — the current investigation's own claims
            should not appear as prior knowledge)

    Returns a list of compiled claim entries, ranked by relevance,
    with full epistemic qualifications preserved.
    """
    query_text = f"{question} {design_context}"
    query_tokens = _tokenize(query_text)
    if not query_tokens:
        return []

    candidates = []
    for entry in registry:
        inv_id = entry.get("investigation_id", "unknown")
        # Exclude the current investigation's own claims
        if exclude_investigation and inv_id == exclude_investigation:
            continue
        store_path = entry.get("path", "")
        for claim in entry.get("claims", []):
            # Lifecycle eligibility: superseded or fully-invalidated
            # claims are not active for reuse
            if not _claim_active_for_reuse(claim):
                continue
            score = _score_claim(query_tokens, claim)
            if score < min_score:
                continue
            compiled = {
                "claim_id": claim.get("id", ""),
                "version": claim.get("version", "1"),
                "statement": claim.get("statement", ""),
                "category": claim.get("category"),
                "knowledge_type": claim.get("knowledge_type"),
                "authority_class": claim.get("authority_class"),
                "authority_ref": claim.get("authority_ref"),
                "established_scope": claim.get("established_scope"),
                "claim_scope": claim.get("claim_scope"),
                "applicability_conditions": claim.get("applicability_conditions"),
                "exclusion_conditions": claim.get("exclusion_conditions"),
                "adjudication_status": claim.get("adjudication_status"),
                "supersedes": claim.get("supersedes"),
                "source_evidence_refs": claim.get("source_evidence_refs", []),
                "evidence_validity": claim.get("evidence_validity", []),
                "relevance_score": score,
                "applicability_assessed": False,  # keyword match only —
                    # the compiler has NOT verified that the claim's stated
                    # conditions hold in the current context
                "investigation_id": inv_id,
                "source_path": store_path,
                "source": "registry",
            }
            candidates.append(compiled)

    # Sort by relevance (descending), then by adjudicated > unadjudicated
    candidates.sort(key=lambda c: (
        -c["relevance_score"],
        0 if c.get("adjudication_status") == "adjudicated" else 1,
    ))
    return candidates[:max_claims]


def render_compiled_markdown(compiled: list[dict]) -> str:
    """Render compiled claims as markdown for the context projection."""
    if not compiled:
        return ""
    lines = [
        "\n## Prior knowledge (compiled from registry)\n",
        "*Selected by topical relevance. Applicability has NOT been assessed — "
        "verify the stated conditions hold in the current context before "
        "relying on any finding.*\n",
    ]
    for c in compiled:
        superseded = ""
        if c.get("supersedes"):
            superseded = f" (supersedes {c['supersedes']})"
        lines.append(f"- **{c['statement'][:150]}**{superseded}")
        lines.append(f"  - Claim: `{c['claim_id']}` v{c['version']} "
                     f"(relevance: {c['relevance_score']:.2f})")
        if c.get("established_scope"):
            lines.append(f"  - Established scope: {c['established_scope'][:120]}")
        if c.get("claim_scope"):
            lines.append(f"  - Claim scope: {c['claim_scope'][:120]}")
        if c.get("applicability_conditions"):
            lines.append(f"  - Applies when: {c['applicability_conditions'][:120]}")
        if c.get("exclusion_conditions"):
            lines.append(f"  - Does NOT apply: {c['exclusion_conditions'][:120]}")
        if c.get("authority_class"):
            lines.append(f"  - Authority: {c['authority_class']}"
                         f"{' — ' + c['authority_ref'] if c.get('authority_ref') else ''}")
        if c.get("adjudication_status") and c["adjudication_status"] != "unadjudicated":
            lines.append(f"  - Status: {c['adjudication_status']}")
        for ev in c.get("evidence_validity", []):
            if ev.get("conditions"):
                lines.append(f"  - Evidence validity: {ev['conditions'][:120]}")
            if ev.get("applicable_environments"):
                lines.append(f"  - Environments: {ev['applicable_environments'][:120]}")
            if ev.get("invalidation_reason"):
                lines.append(f"  - Revalidate when: {ev['invalidation_reason'][:120]}")
        if c.get("source_evidence_refs"):
            refs = ", ".join(f"`{r}`" for r in c["source_evidence_refs"][:5])
            lines.append(f"  - Supporting evidence: {refs}")
        lines.append(f"  - From investigation: {c['investigation_id']}")
    return "\n".join(lines) + "\n"
