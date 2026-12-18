"""The v2 learning contract: decision-time predictions and outcomes as
immutable, joinable records (REMYX-423).

An episode row is written once and never updated — corrections arrive as
superseding rows, so history stays replayable and as-of queries stay
honest. Rows join by stable investigation id plus prereg/close refs and
digests, never by question text or path. Every doc carries the schema
version; the projection is additive over bundle/v1 (old ledgers and bundles
stay readable).

Prediction docs record what was knowable at decision time only. Outcome
docs record what actually happened, separately from what was predicted.
Missing facts are null, never zero.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

EPISODE_SCHEMA = "investigation-episode/v2"

# Versioned mapping from an arbitrary pre-committed close label to a small
# normalized disposition. The original label is always retained alongside;
# "unmapped" is an explicit outcome, not an error.
OUTCOME_NORMALIZER_VERSION = "1"

# (substring of the lowercased label, normalized disposition), first hit wins.
OUTCOME_RULES: list[tuple[str, str]] = [
    ("inconclusive", "inconclusive"),
    ("abandon", "abandoned"),
    ("abort", "abandoned"),
    ("suspend", "abandoned"),
    ("stopped", "abandoned"),
    ("budget", "abandoned"),
    ("confirm", "confirmed"),
    ("supported", "confirmed"),
    ("adopt", "confirmed"),
    ("upheld", "confirmed"),
    ("refut", "refuted"),
    ("reject", "refuted"),
    ("disconfirm", "refuted"),
    ("discarded", "refuted"),
    ("fail", "failed"),
    ("error", "failed"),
]

# Dispositions that assert a finding about the world. Closing under one of
# these with zero admissible evidence is refused: a label alone does not
# establish truth. inconclusive/abandoned/failed assert no such finding.
EVIDENCE_REQUIRED_DISPOSITIONS = {"confirmed", "refuted"}


def normalize_outcome(label: str) -> tuple[str, str]:
    """Return (normalized disposition, matched rule) for a close label."""
    low = (label or "").lower()
    for pattern, disposition in OUTCOME_RULES:
        if pattern in low:
            return disposition, pattern
    return "unmapped", "no_pattern"


def _question_digest(question: str) -> str:
    return hashlib.sha256((question or "").encode("utf-8")).hexdigest()[:16]


def make_prediction_episode(investigation_id: Optional[str], question: str,
                            prediction: dict, decision_point: str = "init",
                            source_refs: Optional[list] = None) -> dict:
    """Immutable prediction-at-decision record (pre-lock, pre-evidence)."""
    return {
        "schema": EPISODE_SCHEMA,
        "record_type": "prediction",
        "decision_point": decision_point,
        "investigation_id": investigation_id,
        "question": question,
        "question_digest": _question_digest(question),
        "question_type": prediction.get("question_type"),
        "novelty": prediction.get("novelty"),
        "candidates": prediction.get("candidates") or [],
        "model": prediction.get("model"),
        "model_version": prediction.get("model_version"),
        "uncertainty": {
            "confidence": prediction.get("confidence"),
            "calibrated": False,
            "note": "heuristic keyword confidence, not a calibrated probability",
        },
        "predicted_fidelity": prediction.get("predicted_fidelity"),
        "estimated_cost_usd": prediction.get("estimated_cost_usd"),
        "route": prediction.get("recommendation"),
        "reasons": prediction.get("reasons") or [],
        "source_refs": source_refs or [],
        "information_cutoff": None,  # stamped at write time (created_at)
        "no_future_information": True,
    }


def make_design_lock_episode(investigation_id: Optional[str],
                             prereg: dict, prereg_doc: dict,
                             binding: dict, challenge_doc: Optional[dict],
                             supersedes: Optional[str]) -> dict:
    """The design decision: which preregistration was locked, against which
    challenge verdict, and what it supersedes."""
    return {
        "schema": EPISODE_SCHEMA,
        "record_type": "design_lock",
        "decision_point": "lock",
        "investigation_id": investigation_id,
        "prereg_ref": f"preregistration:{prereg['id']}",
        "prereg_digest": binding["sha256"],
        "challenge_ref": (f"challenge:{challenge_doc.get('_round')}"
                          if challenge_doc else None),
        "challenge_verdict": (challenge_doc or {}).get("verdict"),
        "review_binding": (challenge_doc or {}).get("_review_binding"),
        "design_shape": {
            "alternatives": len(prereg_doc.get("alternatives") or []),
            "ladder_rungs": [step.get("fidelity") for step in
                             (prereg_doc.get("experiment_ladder") or [])],
            "registered_outcomes": [row.get("label") for row in
                                    (prereg_doc.get("stopping_rule") or {})
                                    .get("outcomes", [])],
        },
        "supersedes": supersedes,
        "no_future_information": True,
    }


def make_outcome_episode(investigation_id: Optional[str], close_id: int,
                         close_data: dict, prereg: Optional[dict],
                         evidence_refs: list, supersedes: Optional[str]) -> dict:
    """What actually happened: the close, its evidence basis, and the
    normalized disposition — kept separate from any prediction."""
    disposition, rule = normalize_outcome(close_data.get("outcome", ""))
    spend = close_data.get("_recorded_spend_acquisition_minutes")
    return {
        "schema": EPISODE_SCHEMA,
        "record_type": "outcome",
        "decision_point": "close",
        "investigation_id": investigation_id,
        "close_ref": f"close:{close_id}",
        "prereg_ref": close_data.get("prereg_ref"),
        "registered_label": close_data.get("outcome"),
        "normalized_disposition": disposition,
        "normalizer": {"version": OUTCOME_NORMALIZER_VERSION,
                       "matched_rule": rule},
        "pre_committed_decision": close_data.get("decision"),
        "rationale": close_data.get("rationale"),
        "limitations": close_data.get("limitations"),
        "evidence_basis": close_data.get("evidence_basis"),
        "evidence_refs": evidence_refs,
        "recorded_spend_acquisition_minutes": spend,
        "spend_note": ("recorded ledger entries only; absent means unknown, "
                       "not zero") if spend is not None else None,
        "supersedes": supersedes,
        "human_decision_authority": True,
    }


def export_episodes(led) -> dict:
    """Versioned projection of every episode in this ledger, with eligibility
    counts per question type. Eligible for training/calibration = the
    investigation resolved under a normalized disposition (anything but
    unmapped); predictions from unresolved investigations are excluded from
    the eligible counts and remain available as context."""
    ids = {led.investigation_id()}
    prediction_rows = led.episodes("prediction")
    lock_rows = led.episodes("design_lock")
    outcome_rows = led.episodes("outcome")

    resolved: dict[Optional[str], str] = {}
    for row in outcome_rows:
        doc = row.get("doc") or {}
        iid = doc.get("investigation_id")
        if iid and doc.get("normalized_disposition"):
            resolved[iid] = doc["normalized_disposition"]

    episodes_out = []
    eligibility: dict[str, int] = {}
    phenomena: dict[str, int] = {}
    unresolved = 0
    for row in prediction_rows + lock_rows + outcome_rows:
        doc = dict(row.get("doc") or {})
        if doc is None:
            continue
        iid = row["investigation_id"] or doc.get("investigation_id")
        if row["kind"] == "prediction":
            doc.setdefault("information_cutoff", row["created_at"])
            if iid in resolved:
                if resolved[iid] != "unmapped":
                    qtype = doc.get("question_type") or "unknown"
                    eligibility[qtype] = eligibility.get(qtype, 0) + 1
                    key = f"{qtype}:{'known' if doc.get('novelty') == 'known' else 'novel'}"
                    phenomena[key] = phenomena.get(key, 0) + 1
            else:
                unresolved += 1
        episodes_out.append({
            "id": row["id"], "kind": row["kind"],
            "investigation_id": iid, "created_at": row["created_at"],
            "doc": doc,
        })

    return {
        "schema": EPISODE_SCHEMA,
        "episodes": episodes_out,
        "eligibility": {
            "per_question_type": eligibility,
            "per_type_novelty": phenomena,
            "resolved_investigations": len(resolved),
            "unresolved_predictions": unresolved,
            "note": ("eligible = prediction from an investigation resolved "
                     "under a normalized disposition; ~20 per type is the "
                     "REMYX-419 readiness gate, not a quality proof"),
        },
    }
