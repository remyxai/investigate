"""Routing intelligence: taxonomy completeness and novelty detection.

These are the free-intelligence rules from the PFN probe (REMYX-411) as
ported to the shared core; they gate how every surface (CLI, skill, MCP)
routes a question before any money is spent.
"""
from investigate.intelligence import KNOWN_PATTERNS, TAXONOMY, detect_novelty, predict


def test_taxonomy_has_ten_types_with_fidelity_and_cost():
    assert len(TAXONOMY) == 10
    for name, entry in TAXONOMY.items():
        assert isinstance(entry["fidelity"], int) and entry["fidelity"] in (0, 1, 2), name
        assert isinstance(entry["cost_usd"], int) and entry["cost_usd"] >= 0, name
        assert entry["desc"], name


def test_every_known_pattern_maps_to_taxonomy():
    for pattern in KNOWN_PATTERNS:
        assert pattern["type"] in TAXONOMY, pattern["type"]


def test_known_question_routes_to_predicted_fidelity():
    out = predict("Should we add response caching to cut p95 latency?")
    assert out["novelty"] == "known"
    assert out["question_type"] == "performance_optimization"
    assert out["predicted_fidelity"] == 1
    assert out["estimated_cost_usd"] == 5
    assert out["confidence"] > 0.5


def test_audit_questions_route_to_fidelity_zero():
    out = predict("Are the benchmark claims in this paper reproducible from released data?")
    assert out["question_type"] == "claims_audit"
    assert out["predicted_fidelity"] == 0
    assert out["estimated_cost_usd"] == 0


def test_novel_question_refuses_prediction():
    out = predict("Quantum interference in fungal networks")
    assert out["novelty"] == "novel"
    assert out["question_type"] == "unknown"
    assert out["predicted_fidelity"] is None
    assert out["estimated_cost_usd"] is None
    assert "methodology" in out["recommendation"]


def test_more_keyword_hits_raise_confidence():
    one = detect_novelty("latency regression")["confidence"]
    many = detect_novelty("cache latency p95 response time")["confidence"]
    assert many > one
    assert many <= 0.9
