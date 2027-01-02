"""Objective slice tests — the distinctions the module exists to
preserve, plus one decisive acceptance fixture driven entirely through
real CLI lifecycle operations (no fabricated ledger rows):

1. the objective is one workspace-scope artifact shared by investigations;
2. objective revision is distinct from advancement of the preferred
   baseline (the objective stays put while the baseline walks A→B→C),
   and every historical version remains reconstructible in full;
3. availability, consultation, application, reported influence and
   demonstrated impact of prior evidence are separate evidence levels;
4. opportunity selection is a recorded decision, distinct from dispatch;
5. missing or incomparable evidence is explicitly unknown, never negative.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from investigate import objective as OBJ

CLI = [sys.executable, "-m", "investigate.cli"]

SPEC = {
    "objective_id": "obj-test",
    "system_scope": "the investigate package under test",
    "metrics": [
        {"id": "time_to_verified", "unit": "minutes", "direction": "decrease"},
        {"id": "reuse_rate", "unit": "ratio", "direction": "increase",
         "guardrail": "must not regress evidence integrity"},
    ],
    "hard_guardrails": ["evidence integrity must not regress"],
    "baseline": {"config": "config-A", "evidence_refs": ["seed"]},
    "owner": "test",
    "validity_conditions": "workspace under test",
    "constraints": ["local execution only"],
}


@pytest.fixture
def workspace(tmp_path):
    return tmp_path


def cli(cwd, *argv, check=True):
    r = subprocess.run(CLI + list(argv), cwd=cwd, capture_output=True,
                       text=True)
    if check and r.returncode != 0:
        raise AssertionError(
            f"{' '.join(argv)} failed ({r.returncode}): {r.stderr}")
    return json.loads(r.stdout) if r.stdout.strip() else {}


def create_objective(ws, spec=None):
    (ws / "spec.json").write_text(json.dumps(spec or SPEC))
    return cli(ws, "objective", "create", "--spec", "spec.json")


def decide_doc(prior_findings=None, **over):
    doc = {
        "question": "should the pipeline cache probes?",
        "alternatives": [{"name": "cache", "description": "d"},
                         {"name": "nocache", "description": "i"}],
        "adversarial_baseline": {
            "name": "nocache", "description": "i", "why_strongest": "tuned",
            "rejected_candidates": [{"name": "w", "why_rejected": "weak"}]},
        "critical_unknowns": ["hit-rate stability"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read", "est_cost": "5m"},
            {"fidelity": 1, "description": "probe", "est_cost": "15m"}],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 1},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "cache"},
            {"label": "reject", "decision": "nocache"},
            {"label": "inconclusive", "decision": "route"}]},
    }
    if prior_findings is not None:
        doc["prior_findings"] = prior_findings
    doc.update(over)
    return doc


def submit_design(inv, doc, objective=None, amendment=None):
    (inv / "design.json").write_text(json.dumps(doc))
    argv = ["decide", "--submit", "design.json"]
    if objective:
        argv += ["--objective", objective]
    if amendment:
        argv += ["--amendment-note", amendment]
    return cli(inv, *argv)


def submit_raw(inv, doc, objective=None):
    (inv / "design.json").write_text(json.dumps(doc))
    argv = ["decide", "--submit", "design.json"]
    if objective:
        argv += ["--objective", objective]
    return subprocess.run(CLI + argv, cwd=inv, capture_output=True,
                          text=True)


def full_lifecycle(inv, doc, objective):
    submit_design(inv, doc, objective=objective)
    binding = cli(inv, "challenge", "--render-prompt")["review_binding"]
    (inv / "challenge.json").write_text(json.dumps(
        {"verdict": "upheld", "reasoning": "no stronger composition",
         "_review_binding": binding}))
    cli(inv, "challenge", "--submit", "challenge.json")
    cli(inv, "decide", "--lock")


def measure(inv, value, prop):
    run = cli(inv, "run", "true", "--rung", "1")
    ob = cli(inv, "observe", str(value), "--property", prop,
             "--conditions", "test", "--instrument", "pytest",
             "--intervention-ref", f"direct_execution:{run['entry']}")
    return f"observation:{ob['entry']}"


# ── identity, digest, history ─────────────────────────────────────────────


def test_objective_found_from_nested_investigation(workspace):
    create_objective(workspace)
    inv = workspace / "deep" / "nested" / "inv"
    inv.mkdir(parents=True)
    assert OBJ.find_objective(inv) == workspace / "objective.json"
    binding = OBJ.binding_for(inv, "obj-test@1")
    assert binding["version"] == 1
    assert binding["digest"] == json.loads(
        (workspace / "objective.json").read_text())["digest"]


def test_binding_refuses_without_objective(tmp_path):
    with pytest.raises(OBJ.ObjectiveError, match="must exist before"):
        OBJ.binding_for(tmp_path, "obj-test@1")


def test_digest_is_required_not_just_checked(workspace):
    create_objective(workspace)
    p = workspace / "objective.json"
    doc = json.loads(p.read_text())
    del doc["digest"]  # a file that merely lacks its digest
    p.write_text(json.dumps(doc))
    with pytest.raises(OBJ.ObjectiveError, match="carries no digest"):
        OBJ.load_objective(p)
    with pytest.raises(OBJ.ObjectiveError, match="carries no digest"):
        OBJ.binding_for(workspace, "obj-test@1")


def test_tampered_objective_refuses_everywhere(workspace):
    create_objective(workspace)
    p = workspace / "objective.json"
    doc = json.loads(p.read_text())
    doc["hard_guardrails"] = ["nothing matters"]
    p.write_text(json.dumps(doc))
    with pytest.raises(OBJ.ObjectiveError, match="edited outside"):
        OBJ.load_objective(p)
    with pytest.raises(OBJ.ObjectiveError, match="edited outside"):
        OBJ.binding_for(workspace, "obj-test@1")


def test_revision_preserves_full_history_and_flags_reassessment(workspace):
    create_objective(workspace)
    revised = OBJ.revise_objective(
        workspace, {"metrics": [
            {"id": "time_to_verified", "unit": "minutes",
             "direction": "decrease"},
            {"id": "reuse_rate", "unit": "ratio", "direction": "increase"},
        ]}, "drop the guardrail annotation")
    assert revised["version"] == 2
    assert revised["triggers_reassessment"] is True
    v1 = OBJ.resolve_version(workspace, 1)
    assert v1 and v1["metrics"][1]["guardrail"] == \
        "must not regress evidence integrity", \
        "the historical objective must be reconstructible IN FULL"
    editorial = OBJ.revise_objective(
        workspace, {"owner": "someone-else"}, "ownership handoff")
    assert editorial["triggers_reassessment"] is False
    assert len(OBJ.version_history(workspace)) == 3


def test_revision_cannot_relabel_the_objective(workspace):
    create_objective(workspace)
    with pytest.raises(OBJ.ObjectiveError, match="immutable"):
        OBJ.revise_objective(workspace, {"objective_id": "obj-other"}, "x")


def test_stale_version_binding_refuses(workspace):
    create_objective(workspace)
    OBJ.revise_objective(workspace, {"owner": "new"}, "handoff")
    with pytest.raises(OBJ.ObjectiveError, match="re-bind deliberately"):
        OBJ.binding_for(workspace, "obj-test@1")


def test_carried_binding_validates_or_refuses(workspace):
    create_objective(workspace)
    inv = workspace / "inv-1"
    inv.mkdir()
    cli(inv, "init", "q?")
    out = submit_design(inv, decide_doc(), objective="obj-test@1")
    carried = dict(out.get("objective_binding") or {})
    assert carried.get("version") == 1
    OBJ.validate_binding(carried, inv)
    OBJ.revise_objective(workspace, {"owner": "new"}, "revision")
    with pytest.raises(OBJ.ObjectiveError, match="re-bind deliberately"):
        OBJ.validate_binding(carried, inv)


def test_amendment_carries_its_binding_through_validation(workspace):
    create_objective(workspace)
    inv = workspace / "inv-1"
    inv.mkdir()
    cli(inv, "init", "q?")
    out = submit_design(inv, decide_doc(), objective="obj-test@1")
    binding = out["objective_binding"]
    # amendment WITHOUT --objective: the prior binding rides the doc and
    # must pass authoritative validation
    doc = decide_doc(critical_unknowns=["narrower"])
    doc["_objective_binding"] = binding
    amended = submit_design(inv, doc, amendment="narrow the unknowns")
    assert amended["objective_binding"]["version"] == 1
    # …but a stale binding is refused, not adopted
    OBJ.revise_objective(workspace, {"owner": "new"}, "revision")
    doc2 = decide_doc(critical_unknowns=["narrower still"])
    doc2["_objective_binding"] = binding
    (inv / "design.json").write_text(json.dumps(doc2))
    r = subprocess.run(
        CLI + ["decide", "--submit", "design.json", "--amendment-note",
               "narrow again"], cwd=inv, capture_output=True, text=True)
    assert r.returncode == 3
    assert "re-bind deliberately" in r.stderr


# ── baseline advancement: exact identities ───────────────────────────────


def _closed_investigation(ws, name, objective):
    inv = ws / name
    inv.mkdir()
    cli(inv, "init", "q?")
    full_lifecycle(inv, decide_doc(), objective)
    close = cli(inv, "close", "--outcome", "adopt", "--rationale", "r")
    return inv, close


def test_advancement_requires_resolvable_exact_decision(workspace):
    create_objective(workspace)
    _inv1, close1 = _closed_investigation(workspace, "inv-1", "obj-test@1")
    (workspace / "inv-2").mkdir()
    # inv-1's close id does not resolve in inv-2
    with pytest.raises(OBJ.ObjectiveError, match="does not resolve"):
        OBJ.advance_baseline(workspace, "config-B", "inv-2",
                             f"close:{close1['id']}")
    # unresolvable evidence refuses
    with pytest.raises(OBJ.ObjectiveError, match="evidence"):
        OBJ.advance_baseline(workspace, "config-B", "inv-1",
                             f"close:{close1['id']}",
                             evidence=["observation:999"])
    # operator-reported records it explicitly unverified
    rec = OBJ.advance_baseline(workspace, "config-B", "inv-2",
                               f"close:{close1['id']}",
                               operator_reported=True)
    assert rec["adoption_status"] == "operator_reported"
    assert rec["advancing_decision"]["resolution"] == "unresolved"
    # the resolved path (decision identity) resolves the exact close and its prereg
    rec = OBJ.advance_baseline(workspace, "config-C", "inv-1",
                               f"close:{close1['id']}")
    assert rec["adoption_status"] == "decision_resolved"
    assert rec["advancing_decision"]["prereg_ref"] == "preregistration:1"


def test_advancement_rests_on_a_bound_design(workspace):
    create_objective(workspace)
    inv = workspace / "inv-free"
    inv.mkdir()
    cli(inv, "init", "q?")
    full_lifecycle(inv, decide_doc(), None)
    cli(inv, "close", "--outcome", "adopt", "--rationale", "r")
    with pytest.raises(OBJ.ObjectiveError, match="does not bind"):
        OBJ.advance_baseline(workspace, "config-B", "inv-free", "close:1")


def test_baseline_advances_without_touching_the_objective(workspace):
    create_objective(workspace)
    inv, close = _closed_investigation(workspace, "inv-1", "obj-test@1")
    before = (workspace / "objective.json").read_text()
    OBJ.advance_baseline(workspace, "config-B", "inv-1",
                         f"close:{close['id']}")
    assert (workspace / "objective.json").read_text() == before, \
        "baseline advancement mutated the objective"
    assert OBJ.current_baseline(workspace)["config"] == "config-B"


# ── opportunities ────────────────────────────────────────────────────────


def test_opportunity_selection_is_recorded_not_dispatched(workspace):
    create_objective(workspace)
    o = OBJ.add_opportunity(workspace, "faster probe via caching",
                            "probe latency unchanged with cache disabled",
                            "30m")
    assert o["status"] == "proposed"
    sel = OBJ.set_opportunity_status(workspace, "opp-1", "selected",
                                     "cheapest discriminator first")
    assert sel["status"] == "selected"
    report = OBJ.objective_report(workspace)
    assert report["opportunities"][0]["status"] == "selected"
    assert report["unknowns"]["statement"].startswith("unknown is not negative")


# ── THE ACCEPTANCE FIXTURE — two investigations, one objective ────────────


def test_acceptance_two_investigations_one_objective(workspace):
    create_objective(workspace)

    # Investigation 1: design bound to the objective, real measurement,
    # real claim (capture identity recorded by the producer), real close.
    inv1 = workspace / "inv-1"
    inv1.mkdir()
    cli(inv1, "init", "does caching help the probe path?")
    full_lifecycle(inv1, decide_doc(), "obj-test@1")
    ref1 = measure(inv1, 42, "probe_latency_ms")
    cli(inv1, "claim", "probe latency halves with caching at stable "
                       "hit-rate",
        "--type", "scoped_finding", "--sources", ref1,
        "--scope", "this stack, warmed cache", "--applicability",
        "same probe path", "--exclusions", "cold cache")
    claim1 = next(c for c in OBJ.workspace_claims(workspace)
                  if c["investigation_dir"] == "inv-1")
    identity = claim1["capture_identity"]
    assert identity and len(identity) == 32
    close1 = cli(inv1, "close", "--outcome", "adopt",
                 "--rationale", "measured effect is large and stable")
    adv = OBJ.advance_baseline(workspace, "config-B", "inv-1",
                               f"close:{close1['id']}", evidence=[ref1])
    assert adv["adoption_status"] == "decision_resolved"

    # Investigation 2 against the SAME objective: consults inv-1's
    # finding through a structured reference, amends its design (binding
    # carried, not re-stated), then applies the finding for real.
    inv2 = workspace / "inv-2"
    inv2.mkdir()
    cli(inv2, "init", "does the cached probe path hold under retry storms?")
    out2 = submit_design(inv2, decide_doc(prior_findings=[f"inv-1:{identity}"]),
                         objective="obj-test@1")
    binding2 = out2["objective_binding"]
    doc = decide_doc(prior_findings=[f"inv-1:{identity}"],
                     critical_unknowns=["retry behavior"])
    doc["_objective_binding"] = binding2  # amendment carries the binding
    submit_design(inv2, doc, amendment="narrow the ladder to retry storms")
    # (re-challenge and lock the amended design)
    b = cli(inv2, "challenge", "--render-prompt")["review_binding"]
    (inv2 / "challenge.json").write_text(json.dumps(
        {"verdict": "upheld", "reasoning": "ok", "_review_binding": b}))
    cli(inv2, "challenge", "--submit", "challenge.json")
    cli(inv2, "decide", "--lock")

    # application names the prior finding by capture identity — never a
    # bare local entry id, which would collide across investigations
    decision = cli(inv2, "decide-apply",
                   "apply the caching finding to retries")
    app = cli(inv2, "apply", "--claim", identity,
              "--decision", decision["id"], "--applicability", "applicable",
              "--rationale", "same mechanism; retries only add misses",
              "--influenced", "skipped the cold-cache arm entirely",
              "--revalidation", "thundering-herd workloads")
    assert app["cross_investigation"] is True

    # a local claim in inv-2 (its own entry numbering collides with
    # inv-1's) must not inflate cross-investigation reuse
    ref2 = measure(inv2, 7, "retry_probe_latency_ms")
    cli(inv2, "claim", "steady-state latency is flat under retry storms",
        "--type", "scoped_finding", "--sources", ref2,
        "--scope", "this stack", "--applicability", "same path",
        "--exclusions", "none")
    claims2 = [c for c in OBJ.workspace_claims(workspace)
               if c["investigation_dir"] == "inv-2"]
    assert claims2, "inv-2 has its own claim with its own local id"

    # post-adoption observations: one explicitly linked to the adopting
    # decision (workspace-qualified — the adoption lives in inv-1), one
    # unrelated (a different intervention)
    run = cli(inv2, "run", "true", "--rung", "1")
    linked = cli(inv2, "observe", "99", "--property", "post_adoption_check",
                 "--conditions", "after config-B", "--instrument", "pytest",
                 "--intervention-ref", f"direct_execution:{run['entry']}",
                 "--decision-ref", f"inv-1:close:{close1['id']}")
    measure(inv2, 3, "unrelated_disk_io_ms")
    close2 = cli(inv2, "close", "--outcome", "adopt",
                 "--rationale", "finding held under retries")

    # objective revision AFTER the decisions
    OBJ.revise_objective(workspace, {"owner": "review round"},
                         "operational metric definitions")

    report = OBJ.objective_report(workspace)

    # decisions: one per close; the amendment did not duplicate anything
    by_dir = {d["investigation_dir"]: d for d in report["decisions"]}
    assert set(by_dir) == {"inv-1", "inv-2"}
    assert len(report["bindings"]) == 3, "inv-1 x1 + inv-2 original+amended"

    # adoption attributed exactly, decision-resolved
    d1 = by_dir["inv-1"]
    assert d1["actual_adoption"]["config"] == "config-B"
    assert d1["actual_adoption"]["adoption_status"] == "decision_resolved"

    # the linked observation counts as outcome evidence; the unrelated
    # one stays unattributed
    outcome = d1["observed_outcome"]
    assert outcome["status"] == "observed"
    assert outcome["observations"] == [
        {"ref": f"observation:{linked['entry']}",
         "in_investigation": by_dir["inv-2"]["investigation_id"]}]
    assert outcome["subsequent_observations_unattributed"] >= 1

    # a decision with no adoption record keeps decision-linked
    # observations SEPARATE from outcome evidence — unknown either way
    d2_outcome = by_dir["inv-2"]["observed_outcome"]
    assert d2_outcome["status"] == "unknown"
    assert d2_outcome["decision_linked_observations"] == []

    # decisions made under v1 remain reconstructible after revision
    assert d1["objective_version"] == 1
    v1 = OBJ.resolve_version(workspace, 1)
    assert v1["metrics"][0]["id"] == "time_to_verified"
    assert report["version_history_preserved"] == 2

    # knowledge reuse: five separate evidence levels, none inflated
    levels = report["knowledge_reuse"]["levels"]
    inv2_id = by_dir["inv-2"]["investigation_id"]
    assert levels["consulted"] == [
        {"claim": f"inv-1:{identity}", "consulted_by": inv2_id,
         "in_preregistration": 1}]
    assert len(levels["applied"]) == 1
    assert levels["applied"][0]["claim"] == f"inv-1:{identity}"
    assert len(levels["reported_influence"]) == 1
    assert levels["reported_influence"][0]["basis"] == "actor-reported"
    assert levels["demonstrated_impact"] == [], \
        "no mechanism yet independently demonstrates impact — it must " \
        "not be manufactured from reported influence"
    assert levels["available"]["count"] == 2  # two distinct identities

    # missing comparative evidence is explicit, not implied
    assert report["comparative_fitness"]["status"] == "unimplemented"

    # misattribution is refused rather than corrected
    with pytest.raises(OBJ.ObjectiveError, match="no-op"):
        OBJ.advance_baseline(workspace, "config-B", "inv-2",
                             f"close:{close2['id']}")


def test_independent_acquisitions_stay_distinct(workspace):
    """The producer's capture hash covers investigation-LOCAL source
    refs, so two investigations independently establishing identical
    content (each citing its own observation:2) receive the same bare
    hash despite distinct provenance. The report must keep them as two
    findings, refuse to resolve cross-investigation references by the
    bare hash alone, and never attribute one to the other."""
    create_objective(workspace)
    identities = []
    for name in ("inv-1", "inv-2"):
        inv = workspace / name
        inv.mkdir()
        cli(inv, "init", "q?")
        full_lifecycle(inv, decide_doc(), "obj-test@1")
        ref = measure(inv, 42, "probe_latency_ms")
        # same statement, same shape of local source ref (observation:2
        # in both ledgers), same scope fields -> same bare capture hash
        cli(inv, "claim", "caching halves probe latency at stable hit-rate",
            "--type", "scoped_finding", "--sources", ref,
            "--scope", "this stack", "--applicability", "same path",
            "--exclusions", "cold cache")
        identities.append(next(c["capture_identity"] for c
                               in OBJ.workspace_claims(workspace)
                               if c["investigation_dir"] == name))
    assert identities[0] == identities[1], \
        "fixture premise: identical content + same-shaped local refs collide"

    report = OBJ.objective_report(workspace)
    available = report["knowledge_reuse"]["levels"]["available"]
    # TWO findings with distinct provenance, not one merged claim
    assert available["count"] == 2
    assert len({c["from_investigation"]
                for c in available["claims"]}) == 2
    assert all(c["claim"].startswith(("inv-1:", "inv-2:"))
               for c in available["claims"]), \
        "available claims are investigation-qualified"

    # consultation by the bare hash refuses with qualification guidance
    inv3 = workspace / "inv-3"
    inv3.mkdir()
    cli(inv3, "init", "q?")
    r = submit_raw(inv3, decide_doc(prior_findings=[identities[0]]),
                   objective="obj-test@1")
    assert r.returncode != 0 and "unqualified" in r.stderr
    # qualified consultation resolves the INTENDED acquisition only
    out = submit_design(inv3,
                        decide_doc(prior_findings=[f"inv-1:{identities[0]}"]),
                        objective="obj-test@1")
    assert out["objective_binding"]["version"] == 1

    # an application citing the bare hash cross-investigation cannot
    # pick a provenance: it stays unresolved as ambiguous
    decision = cli(inv3, "decide-apply", "apply it")
    cli(inv3, "apply", "--claim", identities[0], "--decision", decision["id"],
        "--applicability", "applicable", "--rationale", "r",
        "--influenced", "i", "--revalidation", "x")
    report = OBJ.objective_report(workspace)
    levels = report["knowledge_reuse"]["levels"]
    assert levels["applied"] == []
    assert levels["applied_unresolved"] and "ambiguous" in \
        levels["applied_unresolved"][0]["resolution"]
    # the qualified consultation is the only reuse event counted
    assert len(levels["consulted"]) == 1
    assert levels["consulted"][0]["claim"] == f"inv-1:{identities[0]}"


def test_duplicate_capture_retired_from_availability(workspace):
    """Duplicate captures keep ONE active finding. Current code marks the
    duplicate at capture (duplicate_of), and earlier versions of a
    revised finding retire the same way — consumed here, not
    approximated by text matching."""
    create_objective(workspace)
    inv = workspace / "inv-1"
    inv.mkdir()
    cli(inv, "init", "q?")
    full_lifecycle(inv, decide_doc(), "obj-test@1")
    ref = measure(inv, 42, "latency_ms")
    for _ in range(2):  # identical claim, captured twice (a retry)
        cli(inv, "claim", "identical finding captured twice",
            "--type", "scoped_finding", "--sources", ref,
            "--scope", "s", "--applicability", "a", "--exclusions", "e")
    # supersession path: a revised claim supersedes the original
    first = cli(inv, "claim", "original finding v1",
                "--type", "scoped_finding", "--sources", ref,
                "--scope", "s1", "--applicability", "a", "--exclusions", "e")
    cli(inv, "claim", "original finding revised",
        "--type", "scoped_finding", "--sources", ref,
        "--scope", "s2", "--applicability", "a2", "--exclusions", "e2",
        "--supersedes", str(first["entry"]))
    cli(inv, "reconcile-claims")
    report = OBJ.objective_report(workspace)
    available = report["knowledge_reuse"]["levels"]["available"]
    # one finding from the duplicate pair + one active revision — the
    # superseded v1 and the duplicate are NOT active
    assert available["count"] == 2, available
    # unit-level check of the retirement split for the supersession pair
    claims = OBJ.workspace_claims(workspace)
    active, rev_retired, life_retired, _ = OBJ._active_claims(
        claims, "9999-12-31T00:00:00Z")
    assert len([c for c in active if "revised" in c["statement"]]) == 1
    assert any(c.get("retired_by") for c in life_retired), \
        "the superseded v1 must retire via its lifecycle edge"
    available = report["knowledge_reuse"]["levels"]["available"]
    assert available["retired_by_lifecycle"] >= 1


def test_unresolvable_prior_findings_refuse_at_submit(workspace):
    create_objective(workspace)
    inv = workspace / "inv-1"
    inv.mkdir()
    cli(inv, "init", "q?")
    # bare capture identity: ambiguous across investigations, refused
    r = submit_raw(inv, decide_doc(prior_findings=["0" * 32]),
                   objective="obj-test@1")
    assert r.returncode != 0
    assert "unqualified" in r.stderr
    assert "Traceback" not in r.stderr
    # qualified but pointing at nothing that exists
    r = submit_raw(inv, decide_doc(prior_findings=[f"inv-9:{'0' * 32}"]),
                   objective="obj-test@1")
    assert r.returncode != 0
    assert "does not resolve" in r.stderr
    assert "Traceback" not in r.stderr


# ── CLI surface ──────────────────────────────────────────────────────────


def test_cli_round_trip(workspace):
    create_objective(workspace)
    shown = cli(workspace, "objective", "show")
    assert shown["version"] == 1 and shown["digest"]
    report = cli(workspace, "objective", "report")
    assert report["objective"]["objective_id"] == "obj-test"
    cli(workspace, "objective", "opportunity", "--hypothesis", "h",
        "--discriminator", "d", "--est-cost", "5m")
    out = cli(workspace, "objective", "opportunity", "--set-status",
              "selected", "--opportunity-id", "opp-1", "--rationale", "cheap")
    assert out["status"] == "selected"


def test_stale_binding_is_a_clean_refusal_not_a_traceback(workspace):
    create_objective(workspace)
    inv = workspace / "inv-1"
    inv.mkdir()
    cli(inv, "init", "q?")
    r = submit_raw(inv, decide_doc(), objective="obj-test@7")
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "re-bind deliberately" in r.stderr
    assert "Traceback" not in r.stderr
