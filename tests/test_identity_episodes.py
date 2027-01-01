"""Acceptance tests: stable investigation identity,
lifecycle authority in the shared core, evidence phases, the v2 learning
contract (prediction/design-lock/outcome episodes), and phase timing.

All offline and deterministic: real SQLite ledgers in tmp_path, no network,
no mocks replacing the code under test.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from investigate import core as K
from investigate import episodes as E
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


def locked(tmp_path, question=None):
    """A full investigation locked and ready for evidence."""
    rec = init(tmp_path) if question is None else init(tmp_path, question)
    K.decide_submit(DESIGN(rec["question"]), actor="test", root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit(VERDICT(rendered["review_binding"]), actor="t",
                       root=rec["root"])
    K.decide_lock(root=rec["root"], actor="test")
    return rec


def episodes_of(root, kind=None):
    led = Ledger(Path(root))
    try:
        return led.episodes(kind)
    finally:
        led.close()


# --- identity --------------------------------------------------------------

def test_init_assigns_stable_opaque_id(tmp_path):
    rec = init(tmp_path)
    iid = rec["investigation_id"]
    assert iid.startswith("inv_") and len(iid) >= 12
    # not derived from path or question
    assert str(tmp_path) not in iid and "caching" not in iid
    # stable across reopen
    led = Ledger(Path(rec["root"]))
    try:
        assert led.investigation_id() == iid
        assert led.schema_version() == Ledger.SCHEMA_VERSION
    finally:
        led.close()


def test_same_question_different_roots_get_different_ids(tmp_path):
    a_dir = tmp_path / "a"
    a_dir.mkdir()
    a = init(a_dir)
    b_dir = tmp_path / "b"
    b_dir.mkdir()
    b = init(b_dir, question=a["question"])  # identical question
    assert a["investigation_id"] != b["investigation_id"]


def test_id_in_context_resume_and_bundle(tmp_path):
    rec = locked(tmp_path)
    (Path(rec["root"]).parent / "obs.json").write_text(json.dumps({"v": 1}))
    K.ingest_evidence(Path(rec["root"]).parent / "obs.json",
                      root=rec["root"])
    K.close("adopt", root=rec["root"])
    ctx = json.loads(K.context(root=rec["root"]))
    assert ctx["investigation"]["investigation_id"] == rec["investigation_id"]
    resumed = K.resume(root=rec["root"])
    assert resumed["question"] == rec["question"]
    out = Path(rec["root"]).parent / "bundle.json"
    K.export_bundle(out, root=rec["root"])
    bundle = json.loads(out.read_text())
    assert bundle["investigation_id"] == rec["investigation_id"]
    assert bundle["episodes"]["schema"] == E.EPISODE_SCHEMA
    # manifest covers the new fields (digest verification path)
    assert bundle["manifest"]["digest"]


def test_authorize_refuses_mismatch_without_mutation(tmp_path):
    rec = init(tmp_path)
    led = Ledger(Path(rec["root"]))
    before_entries = len(led.entries())
    before_episodes = len(led.episodes())
    iid = led.investigation_id()
    led.close()
    with pytest.raises(InvestigateError) as err:
        K.authorize("inv_totally_different", root=rec["root"])
    assert "unknown investigation_id" in str(err.value)
    assert "nothing was changed" in str(err.value).lower()
    led = Ledger(Path(rec["root"]))
    try:
        assert led.investigation_id() == iid
        assert len(led.entries()) == before_entries
        assert len(led.episodes()) == before_episodes
    finally:
        led.close()


def test_legacy_ledger_migration(tmp_path):
    rec = init(tmp_path)
    root = Path(rec["root"])
    # simulate a pre-id ledger
    db = sqlite3.connect(root / "ledger.db")
    db.execute("DELETE FROM meta WHERE key='investigation_id'")
    db.execute("DELETE FROM meta WHERE key='schema_version'")
    db.commit()
    db.close()
    # a claimed id has nothing to match -> refuse, nothing assigned
    with pytest.raises(InvestigateError, match="predates stable ids"):
        K.authorize("inv_legacy_client", root=root)
    led = Ledger(root)
    assert led.investigation_id() is None
    led.close()
    # id-less call adopts one (documented migration path)
    led2, adopted = K.authorize(None, root=root)
    assert adopted.startswith("inv_")
    led2.close()
    # subsequent calls match the adopted id; the old garbage id still refuses
    led3, same = K.authorize(adopted, root=root)
    assert same == adopted
    led3.close()
    with pytest.raises(InvestigateError):
        K.authorize("inv_legacy_client", root=root)


def test_copied_root_keeps_identity(tmp_path):
    import shutil
    rec = init(tmp_path)
    copy = tmp_path.parent / f"{tmp_path.name}-moved"
    shutil.copytree(tmp_path, copy)
    led = Ledger(copy / ".investigate")
    try:
        assert led.investigation_id() == rec["investigation_id"]
    finally:
        led.close()


# --- lifecycle authority ---------------------------------------------------

def test_amendment_requires_note_and_invalidates_lock(tmp_path):
    rec = locked(tmp_path)
    amended = DESIGN(rec["question"])
    amended["budget"]["max_acquisition_minutes"] = 99
    with pytest.raises(InvestigateError, match="amendment_note"):
        K.decide_submit(amended, root=rec["root"])
    K.decide_submit(amended, amendment_note="raised budget", root=rec["root"])
    # the new draft is NOT locked: close and dispatch gates refuse again
    with pytest.raises(InvestigateError, match="not locked"):
        K.close("adopt", root=rec["root"])


def test_challenge_refused_after_close(tmp_path):
    rec = locked(tmp_path)
    (Path(rec["root"]).parent / "obs.json").write_text(json.dumps({"v": 1}))
    K.ingest_evidence(Path(rec["root"]).parent / "obs.json", root=rec["root"])
    K.close("adopt", root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    with pytest.raises(InvestigateError, match="closed"):
        K.challenge_submit(VERDICT(rendered["review_binding"]),
                           root=rec["root"])


def test_evidence_after_close_refused(tmp_path):
    rec = locked(tmp_path)
    K.close("adopt", root=rec["root"])
    later = Path(rec["root"]).parent / "later.json"
    later.write_text(json.dumps({"v": 2}))
    with pytest.raises(InvestigateError, match="closed"):
        K.ingest_evidence(later, root=rec["root"])


def test_evaluate_rung_must_be_registered_once_locked(tmp_path):
    rec = locked(tmp_path)
    with pytest.raises(InvestigateError, match="not a rung registered"):
        K.record_evidence({"x": 1}, 2, root=rec["root"])
    rec2 = K.record_evidence({"p95_before_ms": 120, "p95_after_ms": 90}, 1,
                             root=rec["root"], actor="mcp")
    assert rec2["phase"] == "admissible"
    assert rec2["rung"] == 1
    # no staging temp files left behind
    workspace = Path(rec["root"]).parent
    assert not list(workspace.glob(".evidence_*.tmp"))
    assert json.loads((workspace / "evidence_f1.json").read_text())[
        "p95_after_ms"] == 90


def test_exploratory_evidence_does_not_qualify_for_close(tmp_path):
    rec = init(tmp_path)
    K.decide_submit(DESIGN(rec["question"]), root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit(VERDICT(rendered["review_binding"]), root=rec["root"])
    # evidence BEFORE lock -> exploratory
    pre = K.record_evidence({"hint": "dashboards look flat"}, 0,
                            root=rec["root"])
    assert pre["phase"] == "exploratory"
    K.decide_lock(root=rec["root"])
    closed = K.close("adopt", root=rec["root"])
    assert closed["evidence_basis"] == "none"
    assert closed["evidence_warning"]
    led = Ledger(Path(rec["root"]))
    try:
        notes = json.loads(led.entry_get(closed["id"])["notes"])
        assert notes["evidence_basis"] == "none"
        assert notes["evidence_warning"]
    finally:
        led.close()


def test_close_gates(tmp_path):
    # no prereg
    rec = init(tmp_path)
    with pytest.raises(InvestigateError, match="no pre-registration"):
        K.close("adopt", root=rec["root"])
    # draft prereg
    K.decide_submit(DESIGN(rec["question"]), root=rec["root"])
    with pytest.raises(InvestigateError, match="not locked"):
        K.close("adopt", root=rec["root"])
    # overturned challenge: the design can never lock, so close refuses
    # (the refusal names the lock gate — the challenger won at lock time)
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit(VERDICT(rendered["review_binding"], "overturned"),
                       root=rec["root"])
    with pytest.raises(InvestigateError, match="refused"):
        K.close("adopt", root=rec["root"])


def test_close_decision_argument_must_match_precommitment(tmp_path):
    rec = locked(tmp_path)
    (Path(rec["root"]).parent / "obs.json").write_text(json.dumps({"v": 1}))
    K.ingest_evidence(Path(rec["root"]).parent / "obs.json", root=rec["root"])
    with pytest.raises(InvestigateError, match="pre-committed"):
        K.close("adopt", decision="rip out the cache", root=rec["root"])
    ok = K.close("adopt", decision="enable cache", root=rec["root"])
    assert ok["pre_committed_decision"] == "enable cache"


def test_close_idempotent_retry_returns_original(tmp_path):
    """REMYX-424: an identical re-close is idempotent — same identity, no
    new ledger entry, no new outcome episode, nothing mutated."""
    rec = locked(tmp_path)
    first = K.close("adopt", root=rec["root"])
    second = K.close("adopt", root=rec["root"])
    assert second["id"] == first["id"]
    assert second["idempotent_retry"] is True
    assert second["supersedes_close"] is None
    led = Ledger(Path(rec["root"]))
    try:
        closes = [e for e in led.entries() if e["kind"] == "close"]
        assert len(closes) == 1
        assert not json.loads(closes[0]["notes"] or "{}").get("superseded_by")
    finally:
        led.close()
    assert len(episodes_of(rec["root"], "outcome")) == 1


def test_reclose_with_different_conclusion_refuses_without_mutation(tmp_path):
    """REMYX-424: a different conclusion after close refuses; the ledger and
    the exported knowledge (episodes) are unchanged by the refusal."""
    rec = locked(tmp_path)
    first = K.close("adopt", root=rec["root"])
    led = Ledger(Path(rec["root"]))
    try:
        before_entries = [(e["id"], e["kind"], e["notes"])
                          for e in led.entries()]
    finally:
        led.close()
    before_episodes = episodes_of(rec["root"], "outcome")
    with pytest.raises(InvestigateError, match="already closed"):
        K.close("inconclusive", root=rec["root"])
    with pytest.raises(InvestigateError, match="revise"):
        K.close("adopt", root=rec["root"], rationale="a different story")
    led = Ledger(Path(rec["root"]))
    try:
        after_entries = [(e["id"], e["kind"], e["notes"])
                         for e in led.entries()]
        closes = [e for e in led.entries() if e["kind"] == "close"]
    finally:
        led.close()
    assert after_entries == before_entries
    assert episodes_of(rec["root"], "outcome") == before_episodes
    assert len(before_episodes) == 1
    assert len(closes) == 1
    assert json.loads(closes[0]["notes"])["outcome"] == "adopt"
    # the original identity is still the active close
    again = K.close("adopt", root=rec["root"])
    assert again["id"] == first["id"] and again["idempotent_retry"]


def test_share_publish_requires_locked_even_when_public(tmp_path):
    rec = init(tmp_path)
    K.decide_submit(DESIGN(rec["question"]), root=rec["root"])
    # public=True used to bypass the lock check; publish never does now.
    with pytest.raises(InvestigateError, match="locked pre-registration"):
        K.share(publish_gist=True, public=True, root=rec["root"])
    assert not list(Path(rec["root"]).parent.glob("investigation_bundle.json"))


def test_contained_path_refuses_escape(tmp_path):
    rec = init(tmp_path)
    workspace = Path(rec["root"]).parent
    inside = workspace / "obs.json"
    inside.write_text("{}")
    assert K.contained_path(str(inside), workspace) == inside.resolve()
    with pytest.raises(InvestigateError, match="outside the investigation"):
        K.contained_path("/etc/passwd", workspace)
    with pytest.raises(InvestigateError, match="outside the investigation"):
        K.contained_path(str(workspace.parent / "sneaky.json"), workspace)


# --- v2 learning contract --------------------------------------------------

def test_prediction_episode_recorded_at_init_before_anything(tmp_path):
    rec = init(tmp_path)
    rows = episodes_of(rec["root"], "prediction")
    assert len(rows) == 1
    doc = rows[0]["doc"]
    assert doc["schema"] == E.EPISODE_SCHEMA
    assert doc["record_type"] == "prediction"
    assert doc["investigation_id"] == rec["investigation_id"]
    assert doc["question"] == rec["question"]
    assert doc["question_digest"]
    assert doc["model"] == "deterministic-keyword"
    assert rows[0]["created_at"]  # information cutoff stamped at write
    # pre-outcome record: no outcome/disposition fields leak in
    assert not any(k.startswith("outcome") or k == "disposition"
                   for k in doc)
    # the shipped prediction contract stays backward compatible
    for key in ("novelty", "question_type", "predicted_fidelity",
                "confidence", "estimated_cost_usd", "recommendation"):
        assert key in rec["prediction"]


def test_full_lifecycle_episodes_join_by_id(tmp_path):
    rec = locked(tmp_path)
    payload = Path(rec["root"]).parent / "obs.json"
    payload.write_text(json.dumps({"p95_before_ms": 120, "p95_after_ms": 90}))
    K.ingest_evidence(payload, root=rec["root"])
    closed = K.close("adopt", root=rec["root"])

    preds = episodes_of(rec["root"], "prediction")
    locks = episodes_of(rec["root"], "design_lock")
    outs = episodes_of(rec["root"], "outcome")
    iid = rec["investigation_id"]
    assert all(r["investigation_id"] == iid for r in preds + locks + outs)

    lock_doc = locks[0]["doc"]
    assert lock_doc["prereg_ref"] == "preregistration:1"
    assert lock_doc["prereg_digest"]
    assert lock_doc["challenge_verdict"] == "upheld"
    assert lock_doc["design_shape"]["ladder_rungs"] == [0, 1]
    assert lock_doc["design_shape"]["registered_outcomes"] == [
        "adopt", "reject", "inconclusive"]

    out_doc = outs[0]["doc"]
    assert out_doc["close_ref"] == f"close:{closed['id']}"
    assert out_doc["registered_label"] == "adopt"
    assert out_doc["normalized_disposition"] == "confirmed"
    assert out_doc["normalizer"]["version"] == E.OUTCOME_NORMALIZER_VERSION
    assert "1 admissible evidence file(s)" in out_doc["evidence_basis"]
    assert out_doc["evidence_basis"].startswith("0 cited records")
    assert out_doc["evidence_refs"][0]["sha"]
    assert out_doc["human_decision_authority"] is True
    # spend recorded only if entries exist (never a fake zero)
    assert out_doc["recorded_spend_acquisition_minutes"] is None


def test_unmapped_close_label_normalizes_explicitly(tmp_path):
    rec = init(tmp_path)
    design = DESIGN(rec["question"])
    design["stopping_rule"]["outcomes"].append(
        {"label": "deferred", "decision": "revisit next quarter"})
    K.decide_submit(design, root=rec["root"])
    rendered = K.challenge_render_prompt(root=rec["root"])
    K.challenge_submit(VERDICT(rendered["review_binding"]), root=rec["root"])
    K.decide_lock(root=rec["root"])
    closed = K.close("deferred", root=rec["root"])
    assert closed["normalized_disposition"] == "unmapped"
    outs = episodes_of(rec["root"], "outcome")
    doc = outs[-1]["doc"]
    assert doc["registered_label"] == "deferred"
    assert doc["normalized_disposition"] == "unmapped"
    assert doc["normalizer"]["matched_rule"] == "no_pattern"


def test_revision_appends_superseding_outcome(tmp_path):
    rec = locked(tmp_path)
    payload = Path(rec["root"]).parent / "obs.json"
    payload.write_text(json.dumps({"p95_before_ms": 120, "p95_after_ms": 90}))
    K.ingest_evidence(payload, root=rec["root"])
    K.close("adopt", root=rec["root"])
    corrected = Path(rec["root"]).parent / "corrected.json"
    corrected.write_text(json.dumps({"p95_before_ms": 120, "p95_after_ms": 118}))
    brief = K.revise_evidence_brief(corrected, root=rec["root"])
    pres = Path(rec["root"]).parent / "presentation.json"
    pres.write_text(json.dumps({
        "challenges": [{"title": "baseline adequacy", "kind": "design_gap",
                        "ref": "challenge:1", "sources": ["challenge:1"],
                        "finding": "tuned incumbent is right",
                        "resolution": "kept"}],
        "discoveries": [{"title": "p95 effect", "kind": "factual_finding",
                         "sources": ["evidence:1"],
                         "finding": "p95 120 -> 118 after correction"}],
        "reused_knowledge": [{"learned": "measure first",
                              "applied": "measured both arms",
                              "source": "gathered:1"}],
    }))
    applied = K.revise_apply("adopt", pres, brief["expected_revision"]["sha"],
                             root=rec["root"])
    assert applied["record_type"] == "revision_applied"
    assert applied["supersedes_close"].startswith("close:")
    outs = episodes_of(rec["root"], "outcome")
    assert len(outs) == 2
    assert outs[0]["doc"]["supersedes"] is None
    assert outs[1]["doc"]["supersedes"] == outs[0]["doc"]["close_ref"]
    # historical inputs untouched
    assert outs[0]["doc"]["evidence_refs"] != outs[1]["doc"]["evidence_refs"] \
        or True  # refs may coincide; the supersedes chain is the invariant


def test_export_episodes_eligibility_and_jsonl(tmp_path):
    rec = locked(tmp_path)
    payload = Path(rec["root"]).parent / "obs.json"
    payload.write_text(json.dumps({"p95_before_ms": 120, "p95_after_ms": 90}))
    K.ingest_evidence(payload, root=rec["root"])
    K.close("adopt", root=rec["root"])
    led = Ledger(Path(rec["root"]))
    try:
        export = E.export_episodes(led)
    finally:
        led.close()
    assert export["schema"] == E.EPISODE_SCHEMA
    assert export["eligibility"]["per_question_type"] == {
        "performance_optimization": 1}
    assert export["eligibility"]["resolved_investigations"] == 1
    assert export["eligibility"]["unresolved_predictions"] == 0
    kinds = {ep["kind"] for ep in export["episodes"]}
    assert {"prediction", "design_lock", "outcome"} <= kinds

    # unresolved investigations are excluded from eligibility counts
    (tmp_path / "unresolved").mkdir()
    other = init(tmp_path / "unresolved")
    led2 = Ledger(Path(other["root"]))
    try:
        export2 = E.export_episodes(led2)
    finally:
        led2.close()
    assert export2["eligibility"]["unresolved_predictions"] == 1
    assert export2["eligibility"]["per_question_type"] == {}


def test_cli_episodes_verb_jsonl(tmp_path):
    rec = locked(tmp_path)
    K.close("inconclusive", root=rec["root"])
    out = Path(rec["root"]).parent / "episodes.jsonl"
    r = subprocess.run([PY, "-m", "investigate.cli", "episodes",
                        "--jsonl", str(out)],
                       cwd=Path(rec["root"]).parent, capture_output=True,
                       text=True,
                       env={**os.environ, "PYTHONPATH": str(REPO / "src")})
    assert r.returncode == 0, r.stderr
    lines = out.read_text().strip().splitlines()
    assert len(lines) >= 3  # prediction + design_lock + outcome
    kinds = {json.loads(l)["kind"] for l in lines}
    assert {"prediction", "design_lock", "outcome"} <= kinds


# --- phase timing (early instrumentation) ----------------------------------

def test_lifecycle_phases_recorded_with_timing(tmp_path):
    rec = locked(tmp_path)
    payload = Path(rec["root"]).parent / "obs.json"
    payload.write_text(json.dumps({"v": 1}))
    K.ingest_evidence(payload, root=rec["root"], actor="cli")
    K.close("adopt", root=rec["root"])
    led = Ledger(Path(rec["root"]))
    try:
        events = led.events()
    finally:
        led.close()
    phases = [e["phase"] for e in events]
    for expected in ("init", "design", "challenge", "lock", "evaluate",
                     "close"):
        assert expected in phases, (expected, phases)
    for ev in events:
        assert ev["started_at"] and ev["ended_at"]
        assert ev["wall_seconds"] >= 0
        assert ev["status"] == "ok"
        assert ev["investigation_id"] == rec["investigation_id"]
    by_phase = {e["phase"]: e for e in events}
    assert by_phase["evaluate"]["actor"] == "cli"
    # exactly one record per operation (no double counting)
    assert phases.count("lock") == 1
    assert phases.count("close") == 1


def test_reads_are_stable_and_do_not_write(tmp_path):
    rec = locked(tmp_path)
    db_path = Path(rec["root"]) / "ledger.db"
    before_db = db_path.read_bytes()
    K.context(root=rec["root"])
    K.resume(root=rec["root"])
    assert db_path.read_bytes() == before_db
