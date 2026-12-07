"""Pre-registration schema and gating — the discipline layer.

An investigation cannot dispatch until its pre-registration is LOCKED, and it
can only lock when:
  1. the document is structurally valid (question, alternatives, an adversarial
     baseline carrying why_strongest + rejected_candidates, critical unknowns,
     an experiment ladder with fidelities and cost estimates, a budget, and a
     stopping rule with at least two pre-committed outcomes); and
  2. the adversarial baseline has been CHALLENGED and the challenge verdict is
     "upheld". An overturned challenge requires a new pre-registration and a
     new challenge — you cannot lock your way past your own challenger.

These gates exist because every one of them encodes a failure this research
program actually committed or caught: unchallenged baselines that flattered
the proposed design, investigations that drifted past their question, and
scope expansion after inconclusive results.
"""
from __future__ import annotations

from typing import Any, Optional

REQUIRED_TOP = ("question", "alternatives", "adversarial_baseline",
                "critical_unknowns", "experiment_ladder", "budget",
                "stopping_rule")
# Optional, schema-checked when present:
#   "runner": {"command": [...], "cohort": "...", "notes": "..."}
#     — a manually pinned acquisition command; dispatch must run exactly this.
#   "_provenance": {"actor": "...", "recorded_at": "..."}  (stamped by CLI)
#   "_amendment_note": "..."  (required when superseding a locked pre-reg)

CHALLENGE_REQUIRED = ("verdict", "reasoning")
BASELINE_REQUIRED = ("name", "description", "why_strongest", "rejected_candidates")


class PreregError(ValueError):
    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__("pre-registration incomplete: " + "; ".join(missing))


def validate_prereg(doc: dict) -> None:
    """Raise PreregError listing every missing or malformed required field."""
    missing: list[str] = []
    if not isinstance(doc, dict):
        raise PreregError(["document must be a JSON object"])
    for key in REQUIRED_TOP:
        if key not in doc:
            missing.append(f"missing '{key}'")

    if "question" in doc and not (isinstance(doc["question"], str) and doc["question"].strip()):
        missing.append("'question' must be a non-empty string")

    alts = doc.get("alternatives")
    if isinstance(alts, list):
        if len(alts) < 1:
            missing.append("'alternatives' must list at least the proposed design")
        for i, a in enumerate(alts):
            if not isinstance(a, dict) or not a.get("name") or not a.get("description"):
                missing.append(f"'alternatives[{i}]' needs name+description")

    ab = doc.get("adversarial_baseline")
    if isinstance(ab, dict):
        for k in BASELINE_REQUIRED:
            if not ab.get(k):
                missing.append(f"'adversarial_baseline.{k}' is required")
        rc = ab.get("rejected_candidates")
        if isinstance(rc, list) and rc:
            for i, r in enumerate(rc):
                if not isinstance(r, dict) or not r.get("name") or not r.get("why_rejected"):
                    missing.append(f"'rejected_candidates[{i}]' needs name+why_rejected")
        elif not rc:
            missing.append("'adversarial_baseline.rejected_candidates' must name >=1 "
                           "weaker candidate and why it was rejected")

    unk = doc.get("critical_unknowns")
    if isinstance(unk, list) and len(unk) == 0:
        missing.append("'critical_unknowns' must name at least one unknown")

    ladder = doc.get("experiment_ladder")
    if isinstance(ladder, list) and ladder:
        for i, step in enumerate(ladder):
            if not isinstance(step, dict) or "fidelity" not in step or not step.get("description"):
                missing.append(f"'experiment_ladder[{i}]' needs fidelity (0-4) + description")
            elif not step.get("est_cost"):
                missing.append(f"'experiment_ladder[{i}]' needs est_cost")
    elif isinstance(ladder, list):
        missing.append("'experiment_ladder' must have >=1 step (start at fidelity 0: "
                       "analytical reading — it resolves more than intuition suggests)")

    budget = doc.get("budget")
    if isinstance(budget, dict):
        if not budget.get("max_acquisition_minutes"):
            missing.append("'budget.max_acquisition_minutes' is required")
        if not budget.get("max_wall_hours"):
            missing.append("'budget.max_wall_hours' is required")

    sr = doc.get("stopping_rule")
    if isinstance(sr, dict):
        outs = sr.get("outcomes")
        if isinstance(outs, list):
            if len(outs) < 2:
                missing.append("'stopping_rule.outcomes' needs >=2 pre-committed rows")
            for i, o in enumerate(outs):
                if not isinstance(o, dict) or not o.get("label") or not o.get("decision"):
                    missing.append(f"'stopping_rule.outcomes[{i}]' needs label+decision")
            labels = [o.get("label") for o in outs if isinstance(o, dict)]
            if "inconclusive" not in [str(l).lower() for l in labels]:
                missing.append("'stopping_rule' must include an explicit 'inconclusive' "
                               "row — inconclusive results route somewhere, they do not "
                               "authorize scope expansion")

    runner = doc.get("runner")
    if runner is not None:
        if not isinstance(runner, dict) or not runner.get("command"):
            missing.append("'runner' when present needs a command list")

    if missing:
        raise PreregError(missing)


def validate_challenge(doc: dict) -> None:
    missing = [k for k in CHALLENGE_REQUIRED if not isinstance(doc, dict) or not doc.get(k)]
    if isinstance(doc, dict):
        v = doc.get("verdict")
        if v not in ("upheld", "overturned"):
            missing.append("'verdict' must be 'upheld' or 'overturned'")
    if missing:
        raise PreregError(missing)


def lock_check(prereg_doc: Optional[dict], challenge_doc: Optional[dict],
               prereg_status: Optional[str]) -> Optional[str]:
    """Return the reason dispatch must refuse, or None if cleared to run."""
    if not prereg_doc:
        return "no pre-registration submitted"
    try:
        validate_prereg(prereg_doc)
    except PreregError as e:
        return e.args[0]
    if not challenge_doc:
        return ("adversarial baseline not challenged — run the challenge pass "
                "('expdesign challenge render-prompt' / 'submit')")
    try:
        validate_challenge(challenge_doc)
    except PreregError as e:
        return "challenge invalid: " + e.args[0]
    if challenge_doc.get("verdict") != "upheld":
        return ("challenge OVERTURNED the baseline choice — submit a revised "
                "pre-registration and a fresh challenge; you cannot lock past "
                "your challenger")
    if prereg_status != "locked":
        return ("pre-registration is '%s', not locked — 'expdesign decide lock' "
                "after the challenge is upheld" % prereg_status)
    return None
