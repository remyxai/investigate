"""Resource budgets: deterministic accounting, enforced ceilings,
explicit amendments.

The workload-#2 failure shape: a pre-registered ceiling of 6 subagents was
exceeded by 4 with nothing noticing until a manual count after the fact.
The contract under test: a pre-registered ceiling is either enforced or
explicitly amended BEFORE it is exceeded — there is no third path — and
planning estimates never refuse anything.

All offline and deterministic: real SQLite ledgers in tmp_path.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from investigate import core as K
from investigate.core import InvestigateError
from investigate.ledger import Ledger

REPO = Path(__file__).resolve().parent.parent
PY = sys.executable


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


def init(tmp_path, question="Does caching cut p95 latency?"):
    return K.init_investigation(tmp_path, question, actor="test")


def locked(tmp_path):
    rec = init(tmp_path)
    K.decide_submit(DESIGN(rec["question"]), actor="test", root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit(VERDICT(rendered["review_binding"]), actor="t",
                       root=rec["root"])
    K.decide_lock(root=rec["root"], actor="test")
    return rec


def state(root, resource="subagents"):
    led = Ledger(Path(root))
    try:
        return K.budget_state(led)[resource]
    finally:
        led.close()


def cli(root, *argv):
    return subprocess.run(
        [PY, "-m", "investigate.cli", "budget", *argv],
        capture_output=True, text=True, cwd=root,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")})


# --- the contract ----------------------------------------------------------

def test_ceiling_enforced_at_the_boundary(tmp_path):
    rec = init(tmp_path)
    K.budget_set("subagents", 6, note="prereg v4", root=rec["root"])
    for i in range(6):
        out = K.budget_charge("subagents", 1, note=f"reviewer {i}",
                              root=rec["root"])
    assert out["charged"] == 6
    assert out["exhausted"] is True
    assert out["remaining"] == 0
    with pytest.raises(InvestigateError) as exc:
        K.budget_charge("subagents", 1, note="seventh", root=rec["root"])
    msg = str(exc.value)
    assert "would exceed the pre-registered ceiling" in msg
    assert "investigate budget amend subagents 7" in msg
    # refused charge mutated nothing
    assert state(rec["root"])["charged"] == 6


def test_amendment_is_explicit_and_audited(tmp_path):
    rec = init(tmp_path)
    K.budget_set("subagents", 6, root=rec["root"])
    K.budget_charge("subagents", 6, note="six reviewers", root=rec["root"])
    # amending without a reason refuses
    with pytest.raises(InvestigateError):
        K.budget_amend("subagents", 10, reason="  ", root=rec["root"])
    # amending below recorded history refuses
    with pytest.raises(InvestigateError):
        K.budget_amend("subagents", 5, reason="too late", root=rec["root"])
    out = K.budget_amend("subagents", 10,
                         reason="clause-c adjudication needs isolated "
                                "reviewers; prereg ceiling was scoped to "
                                "the parity arc only",
                         authorized_by="operator",
                         root=rec["root"])
    assert out["ceiling"] == 10
    assert len(out["amendments"]) == 1
    assert "adjudication" in out["amendments"][0]["reason"]
    # charges under the amended ceiling proceed
    K.budget_charge("subagents", 4, note="adjudication panel",
                    root=rec["root"])
    row = state(rec["root"])
    assert row["charged"] == 10
    assert row["exhausted"] is True
    # history is immutable: the original ceiling and amendment both remain
    assert row["amendments"][0]["ceiling"] == 10
    assert row["ceiling_entry"] is not None


def test_setting_an_existing_ceiling_is_an_amendment_not_a_silent_change(tmp_path):
    rec = init(tmp_path)
    K.budget_set("usd", 25, root=rec["root"])
    with pytest.raises(InvestigateError) as exc:
        K.budget_set("usd", 60, root=rec["root"])
    assert "amend" in str(exc.value)
    assert state(rec["root"], "usd")["ceiling"] == 25


def test_estimates_never_refuse(tmp_path):
    rec = init(tmp_path)
    K.budget_estimate("wall_hours", 8, note="planning", root=rec["root"])
    # 9 charged against an 8-hour estimate: recorded, visible, not refused
    out = K.budget_charge("wall_hours", 9, note="actual", root=rec["root"])
    assert out["charged"] == 9
    assert out.get("ceiling") is None
    assert out.get("enforced") is False


def test_charge_without_a_ceiling_is_bookkeeping(tmp_path):
    rec = init(tmp_path)
    out = K.budget_charge("subagents", 10, note="w2 as it actually ran",
                          root=rec["root"])
    assert out["enforced"] is False
    # a ceiling set below already-charged history refuses
    with pytest.raises(InvestigateError):
        K.budget_set("subagents", 6, root=rec["root"])


def test_charge_requires_attribution(tmp_path):
    rec = init(tmp_path)
    with pytest.raises(InvestigateError):
        K.budget_charge("subagents", 1, note="", root=rec["root"])
    with pytest.raises(InvestigateError):
        K.budget_charge("subagents", 0, note="zero", root=rec["root"])


def test_close_records_authorized_versus_consumed(tmp_path):
    rec = locked(tmp_path)
    K.budget_set("subagents", 6, root=rec["root"])
    K.budget_charge("subagents", 6, note="reviewers", root=rec["root"])
    K.budget_amend("subagents", 10, reason="clause-c panel",
                   authorized_by="operator", root=rec["root"])
    K.budget_charge("subagents", 4, note="adjudication", root=rec["root"])
    out = K.close("adopt", "evidence recorded", root=rec["root"])
    led = Ledger(Path(rec["root"]))
    try:
        close_row = next(e for e in led.entries() if e["kind"] == "close")
        saved = json.loads(close_row["notes"])
    finally:
        led.close()
    budget = saved["budget"]["subagents"]
    assert budget["ceiling"] == 10
    assert budget["charged"] == 10
    assert len(budget["amendments"]) == 1


def test_status_lists_every_resource(tmp_path):
    rec = init(tmp_path)
    K.budget_set("subagents", 6, root=rec["root"])
    K.budget_estimate("wall_hours", 8, root=rec["root"])
    K.budget_charge("subagents", 2, note="reviewers", root=rec["root"])
    out = K.budget_status(root=rec["root"])
    assert set(out["resources"]) == {"subagents", "wall_hours"}
    assert out["resources"]["subagents"]["remaining"] == 4


# --- the workload-#2 overrun, replayed at the CLI --------------------------

def test_w2_overrun_replay_refuses_then_accepts_an_explicit_amendment(tmp_path):
    """The exact defect shape: prereg ceiling 6 subagents, ten actually used.
    Before the fix nothing noticed until a manual count. Now the seventh
    charge refuses, and the only way past it is an amendment on the record."""
    rec = init(tmp_path)
    r = cli(rec["root"], "set", "subagents", "6", "--note", "prereg v4")
    assert r.returncode == 0, r.stderr
    for i in range(6):
        r = cli(rec["root"], "charge", "subagents", "1",
                "--note", f"challenge v{i} reviewer")
        assert r.returncode == 0, r.stderr
    # the seventh charge is refused with the amendment command spelled out
    r = cli(rec["root"], "charge", "subagents", "1", "--note", "seventh")
    assert r.returncode == 3
    assert "would exceed the pre-registered ceiling" in r.stderr
    assert "budget amend subagents" in r.stderr
    # nothing was charged by the refusal
    r = cli(rec["root"], "status")
    assert json.loads(r.stdout)["resources"]["subagents"]["charged"] == 6
    # an un-authorized amendment records a proposal but enforces nothing:
    # the charge still refuses
    r = cli(rec["root"], "amend", "subagents", "10",
            "--reason", "adjudication needs isolated reviewers")
    assert r.returncode == 0, r.stderr
    r = cli(rec["root"], "charge", "subagents", "1", "--note", "still seventh")
    assert r.returncode == 3
    assert "NOT authorized" in r.stderr
    # the authorized amendment is what lets the remaining charges through
    r = cli(rec["root"], "amend", "subagents", "10",
            "--reason", "adjudication needs isolated reviewers",
            "--authorized-by", "operator")
    assert r.returncode == 0, r.stderr
    for i in range(4):
        r = cli(rec["root"], "charge", "subagents", "1",
                "--note", f"clause-c panel {i}")
        assert r.returncode == 0, r.stderr
    r = cli(rec["root"], "status")
    row = json.loads(r.stdout)["resources"]["subagents"]
    assert row["charged"] == 10
    assert row["exhausted"] is True
    assert len(row["amendments"]) == 1
    assert "isolated reviewers" in row["amendments"][0]["reason"]


def test_amendment_without_authority_is_a_proposal_not_a_ceiling(tmp_path):
    """A reason is intent, not authority: an amendment recorded without an
    authorizing party must not move the enforced ceiling, and the refusal
    it fails to avert must say a proposal is pending."""
    rec = init(tmp_path)
    K.budget_set("subagents", 6, root=rec["root"])
    K.budget_charge("subagents", 6, note="reviewers", root=rec["root"])

    out = K.budget_amend("subagents", 10, reason="agent wants more",
                         root=rec["root"])
    assert out.get("proposed") is True
    assert out["ceiling"] == 6  # enforcement unchanged
    assert out["proposals"] and out["proposals"][0]["ceiling"] == 10

    # the charge past the OLD ceiling still refuses, and says why
    with pytest.raises(InvestigateError) as exc:
        K.budget_charge("subagents", 1, note="eighth", root=rec["root"])
    msg = str(exc.value)
    assert "would exceed the pre-registered ceiling" in msg
    assert "NOT authorized" in msg
    assert "--authorized-by" in msg
    assert state(rec["root"])["charged"] == 6  # nothing mutated

    # authorization makes the same amendment effective, with attribution
    out2 = K.budget_amend("subagents", 10, reason="operator approved",
                          authorized_by="operator", root=rec["root"])
    assert out2["ceiling"] == 10
    assert out2["amendments"][-1]["authorized_by"] == "operator"
    K.budget_charge("subagents", 4, note="panel", root=rec["root"])
    assert state(rec["root"])["charged"] == 10


def test_close_envelope_distinguishes_proposals_from_authorized_amendments(tmp_path):
    rec = locked(tmp_path)
    K.budget_set("subagents", 6, root=rec["root"])
    K.budget_charge("subagents", 6, note="reviewers", root=rec["root"])
    K.budget_amend("subagents", 9, reason="unauthorized ask",
                   root=rec["root"])  # proposal only
    K.budget_amend("subagents", 8, reason="operator raised",
                   authorized_by="operator", root=rec["root"])
    K.budget_charge("subagents", 2, note="extra", root=rec["root"])
    K.close("adopt", "done", root=rec["root"])
    led = Ledger(Path(rec["root"]))
    try:
        close_row = next(e for e in led.entries() if e["kind"] == "close")
        saved = json.loads(close_row["notes"])
    finally:
        led.close()
    budget = saved["budget"]["subagents"]
    assert budget["ceiling"] == 8           # the authorized value, not 9
    assert budget["charged"] == 8
    assert [a["ceiling"] for a in budget["amendments"]] == [8]
    assert [p["ceiling"] for p in budget["proposals"]] == [9]
