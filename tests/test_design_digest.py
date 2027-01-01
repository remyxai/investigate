"""Challenge-binding digest visibility: the canonical design digest is a
published, verifiable product capability.

The W#3 challenge arc's independent reviewers could not reproduce the
review-binding sha256 from any published artifact — one eventually derived
the recipe out-of-band. These tests pin the product guarantees that make
that unnecessary: the recipe is published, one shared function computes
every digest, out-of-band verification matches, stale bindings refuse, and
historical digests keep verifying after amendments.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from investigate import core as K
from investigate.core import InvestigateError
from investigate.ledger import Ledger


def DESIGN(question="Does caching cut p95 latency?"):
    return {
        "question": question,
        "alternatives": [
            {"name": "candidate", "description": "response cache"},
            {"name": "baseline", "description": "no cache"},
        ],
        "adversarial_baseline": {
            "name": "no cache",
            "description": "current serving path",
            "why_strongest": "simplest known-good configuration",
            "rejected_candidates": [
                {"name": "client cache", "why_rejected": "two layers at once"},
            ],
        },
        "critical_unknowns": ["p95 delta under production read mix"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read p95 from dashboards",
             "est_cost": "0"},
            {"fidelity": 1, "description": "load-test candidate vs baseline",
             "est_cost": "20"},
        ],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 2},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "enable cache",
             "condition": "p95 -20%"},
            {"label": "reject", "decision": "keep no cache",
             "condition": "no delta"},
            {"label": "inconclusive", "decision": "re-scope",
             "condition": "mixed"},
        ]},
    }


VERDICT = lambda binding, verdict="upheld": {  # noqa: E731
    "_review_binding": binding, "verdict": verdict,
    "reasoning": "baseline, budget, ladder and stopping rule present"}


def test_published_recipe_reproduces_the_binding_out_of_band(tmp_path):
    """The guarantee the W#3 reviewers lacked: following the PUBLISHED
    recipe by hand (no product code beyond canonical_design_json itself)
    reproduces the binding the challenge prompt cites."""
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    out = K.decide_submit(DESIGN(rec["question"]), actor="t", root=rec["root"])
    binding = out["design_binding"]
    assert binding["sha256"]

    # out-of-band: read the ledger-stored doc, apply the recipe by hand
    led = Ledger(Path(rec["root"]))
    try:
        row = led.prereg_get(binding["id"])
        doc = json.loads(row["doc"])
    finally:
        led.close()
    hand = hashlib.sha256(json.dumps(
        doc, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    assert hand == binding["sha256"]

    # and the product's verification agrees
    v = K.verify_binding(binding["id"], binding["sha256"], root=rec["root"])
    assert v["matches"] is True
    assert "preregistration:" in v["prereg_ref"]


def test_digest_is_over_the_ledger_doc_not_the_authoring_file(tmp_path):
    """The documented trap: the authoring file lacks the injected
    _provenance keys, so its digest differs. Verification must say so
    rather than silently matching."""
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    design = DESIGN(rec["question"])
    out = K.decide_submit(design, actor="t", root=rec["root"])
    binding = out["design_binding"]

    file_digest = hashlib.sha256(json.dumps(
        design, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    assert file_digest != binding["sha256"]  # injected keys matter

    v = K.verify_binding(binding["id"], file_digest, root=rec["root"])
    assert v["matches"] is False
    assert "computed_sha256" in v  # the comparison is offered, not hidden


def test_historical_digests_keep_verifying_after_amendment(tmp_path):
    """Amendment changes the active design; a verdict bound to the OLD
    version still verifies against the row it named — historical
    artifacts never rot."""
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    out1 = K.decide_submit(DESIGN(rec["question"]), actor="t", root=rec["root"])
    old = out1["design_binding"]
    rendered = K.challenge_render_prompt(root=rec["root"])
    assert rendered["review_binding"]["sha256"] == old["sha256"]
    K.challenge_submit(VERDICT(rendered["review_binding"]), actor="t",
                       root=rec["root"])
    K.decide_lock(root=rec["root"], actor="t")

    amended = DESIGN(rec["question"])
    amended["budget"]["max_wall_hours"] = 4
    K.decide_submit(amended, amendment_note="raised wall budget",
                    root=rec["root"])

    # the old digest still verifies against preregistration:1
    v_old = K.verify_binding(old["id"], old["sha256"], root=rec["root"])
    assert v_old["matches"] is True
    # the new binding differs (it is a different design version)
    rendered2 = K.challenge_render_prompt(root=rec["root"])
    assert rendered2["review_binding"]["sha256"] != old["sha256"]


def test_context_publishes_the_design_digest(tmp_path):
    """A fresh agent reading only the continuation context sees the
    canonical digest and its algorithm pointer."""
    import investigate.context as C
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    out = K.decide_submit(DESIGN(rec["question"]), actor="t", root=rec["root"])
    body = json.loads(K.context(fmt="json", root=rec["root"]))
    dd = body["investigation"]["design_digest"]
    assert dd["sha256"] == out["design_binding"]["sha256"]
    assert dd["prereg_ref"] == "preregistration:1"
    assert "DESIGN_DIGEST_RECIPE" in dd["algorithm"]


def test_stale_binding_still_refuses_challenge_submission(tmp_path):
    """The existing refusal semantics are unchanged: a verdict bound to a
    superseded design version cannot be recorded against the new one."""
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    K.decide_submit(DESIGN(rec["question"]), actor="t", root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    stale_binding = rendered["review_binding"]
    # amend the design so the binding goes stale
    amended = DESIGN(rec["question"])
    amended["budget"]["max_wall_hours"] = 4
    K.decide_submit(amended, amendment_note="raised wall budget",
                    root=rec["root"])
    with pytest.raises(InvestigateError) as exc:
        K.challenge_submit(VERDICT(stale_binding), actor="t",
                           root=rec["root"])
    assert "bound to" in str(exc.value) or "sha256" in str(exc.value)


def test_one_canonicalization_function_everywhere(tmp_path):
    """prereg_binding, context and verification all route through the one
    shared canonical_design_json — there is exactly one digest algorithm."""
    from investigate.ledger import canonical_design_json
    rec = K.init_investigation(tmp_path, DESIGN()["question"], actor="t")
    out = K.decide_submit(DESIGN(rec["question"]), actor="t", root=rec["root"])
    led = Ledger(Path(rec["root"]))
    try:
        doc = json.loads(led.prereg_get(1)["doc"])
    finally:
        led.close()
    direct = hashlib.sha256(canonical_design_json(doc).encode()).hexdigest()
    assert direct == out["design_binding"]["sha256"]
    body = json.loads(K.context(fmt="json", root=rec["root"]))
    assert body["investigation"]["design_digest"]["sha256"] == direct
    assert K.verify_binding(1, direct, root=rec["root"])["matches"] is True
