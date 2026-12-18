"""Question-type taxonomy and novelty routing — the free intelligence layer.

Ported verbatim from the validated MCP mock (REMYX-415 recovery comment,
2026-12-16). Pure stdlib: this module must stay dependency-free so the CLI,
the skill entry point and the MCP server all share one routing implementation.

Deployment ladder (REMYX-411): the lookup + keyword heuristic is the minimal
rung, deployable today. IsolationForest / TabPFN (the ``intelligence`` extra)
layer on top and fall back to these functions when absent.
"""
from __future__ import annotations

from typing import Any, Optional

# question type -> predicted resolving fidelity + estimated cost (USD).
# Fidelity 0 = analytical, 1 = probe, 2 = benchmark.
TAXONOMY: dict[str, dict[str, Any]] = {
    "claims_audit":             {"fidelity": 0, "cost_usd": 0,  "desc": "verify published claims from released data"},
    "data_audit":               {"fidelity": 0, "cost_usd": 0,  "desc": "audit data quality/composition from released artifacts"},
    "tier_classification":      {"fidelity": 0, "cost_usd": 0,  "desc": "classify capabilities by evidence tier"},
    "intake_audit":             {"fidelity": 0, "cost_usd": 0,  "desc": "derive acceptance bars from merged-PR history"},
    "failure_modes":            {"fidelity": 1, "cost_usd": 2,  "desc": "identify when/how a method fails"},
    "interaction_mapping":      {"fidelity": 1, "cost_usd": 5,  "desc": "map how components interact"},
    "triage_ranking":           {"fidelity": 1, "cost_usd": 1,  "desc": "rank candidates by readiness"},
    "mechanism_validity":       {"fidelity": 2, "cost_usd": 10, "desc": "verify a mechanism works as claimed"},
    "method_comparison":        {"fidelity": 2, "cost_usd": 15, "desc": "compare methods at matched conditions"},
    "performance_optimization": {"fidelity": 1, "cost_usd": 5,  "desc": "measure optimization impact"},
}

# keyword patterns -> question type (the mock's validated routing rules)
KNOWN_PATTERNS: list[dict[str, Any]] = [
    {"keywords": ["cache", "caching", "latency", "p95", "response time"], "type": "performance_optimization"},
    {"keywords": ["quantization", "bit", "precision", "compress"], "type": "method_comparison"},
    {"keywords": ["embedding", "vector", "similarity", "retrieval"], "type": "method_comparison"},
    {"keywords": ["reward", "penalty", "rl", "reinforcement", "training signal"], "type": "interaction_mapping"},
    {"keywords": ["benchmark", "claim", "reported", "reproduce"], "type": "claims_audit"},
    {"keywords": ["label", "bias", "dataset", "sourcing"], "type": "data_audit"},
    {"keywords": ["upstream", "merge", "contribut", "fork"], "type": "intake_audit"},
    {"keywords": ["syntax", "ast", "parse", "valid"], "type": "failure_modes"},
    {"keywords": ["optimizer", "gradient", "convergence", "schedule"], "type": "mechanism_validity"},
]


def detect_novelty(question: str) -> dict[str, Any]:
    """Keyword routing: best keyword-hit count >= 1 means known type."""
    q = question.lower()
    scored = []
    for pattern in KNOWN_PATTERNS:
        hits = [kw for kw in pattern["keywords"] if kw in q]
        if hits:
            scored.append({"type": pattern["type"], "keyword_hits": len(hits),
                           "matched": hits})
    scored.sort(key=lambda c: (-c["keyword_hits"], c["type"]))
    if scored:
        return {"novelty": "known", "type": scored[0]["type"],
                "confidence": min(0.9, 0.5 + scored[0]["keyword_hits"] * 0.15),
                "matched_patterns": scored}
    return {"novelty": "novel", "type": "unknown", "confidence": 0.3,
            "matched_patterns": []}


def predict(question: str) -> dict[str, Any]:
    """Assess a question before investigating: known/novel, predicted
    fidelity, estimated cost, routing recommendation.

    This is a read-only preview of the deterministic rung. Fields beyond
    the original contract (model, candidates, reasons) are additive and
    feed the prediction episode recorded at init (REMYX-423)."""
    det = detect_novelty(question)
    qtype = det["type"]
    if qtype in TAXONOMY:
        entry = TAXONOMY[qtype]
        fidelity = entry["fidelity"]
        cost = entry["cost_usd"]
        if fidelity == 0:
            recommendation = (f"Known type ({qtype}): start at F0 analytical "
                              f"(est. ${cost}).")
        elif fidelity == 1:
            recommendation = (f"Known type ({qtype}): design for F1 probe "
                              f"(est. ${cost}); try F0 checks first.")
        else:
            recommendation = (f"Known type ({qtype}): plan for F2 benchmark "
                              f"(est. ${cost}); pre-register before spending.")
    else:
        fidelity, cost = None, None
        recommendation = ("Novel question type: no cheap prediction applies. "
                          "Run the full methodology (pre-register, challenge, "
                          "evidence ladder).")
    return {
        "novelty": det["novelty"],
        "question_type": qtype,
        "predicted_fidelity": fidelity,
        "confidence": det["confidence"],
        "estimated_cost_usd": cost,
        "recommendation": recommendation,
        # additive (v2 learning contract): provenance + what was considered
        "model": "deterministic-keyword",
        "model_version": "1",
        "candidates": [
            {"type": c["type"], "keyword_hits": c["keyword_hits"]}
            for c in det["matched_patterns"][:5]
        ],
        "reasons": [
            ("keyword routing matched "
             f"{det['matched_patterns'][0]['keyword_hits']} pattern term(s)"
             if det["matched_patterns"]
             else "no taxonomy pattern matched the question"),
        ],
    }
