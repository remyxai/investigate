"""Regression tests for— cross-investigation claim supersession.

Scenario matrix under test (review-bound):
  A establishes v1 -> standalone export valid
  B imports + consults v1 -> exact historical identity preserved
  B establishes v2 supersedes v1 -> explicit supersession relationship
  B combined export -> valid, connected, v2 active / v1 historical
  repeated combined export -> idempotent
  A re-export (registry auto-discovery) -> does NOT resurrect v1
  missing predecessor -> explicit unresolved, nonzero exit
  conflicting predecessor in source bundle -> import error, nonzero exit
"""
import json
import sys
from pathlib import Path

import pytest

# Nearly every scenario exports to a Learning Contract store and reads
# it back through StoreAccessor; without the access module these skip
# cleanly and run for real in the lc-integration CI matrix. The a1 leg
# of the matrix tolerates exactly this skip reason (that wheel predates
# learning_contract.access); everything else is zero-tolerance.
pytest.importorskip(
    "learning_contract.access",
    reason="learning_contract.access not in this release "
           "(0.1.0a1 wheel predates it)")

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, prereg, run  # noqa: E402

from investigate.ledger import Ledger


def seed_investigation(tmp_path, name):
    """A full investigation with one evidence-backed claim; returns
    (dir, claim_entry, claim_lc_id, investigation_id)."""
    d = tmp_path / name
    d.mkdir()
    init_with_prereg(d, lock=True)
    assert run("record-external", "--command", "echo x", "--actor",
               "developer", "--exit", "0", cwd=d).returncode == 0
    assert run("observe", "--property", "mrr", "--conditions", "c",
               "--instrument", "i", "--provenance", "tool_attested",
               "--intervention-ref", "external_execution:1", "0.5",
               cwd=d).returncode == 0
    assert run("claim", "--type", "scoped_finding", f"{name} finding",
               "--sources", "observation:2",
               "--applicability", "when it holds",
               "--exclusions", "when it does not", cwd=d).returncode == 0
    led = Ledger(d / ".investigate")
    entry = led.db.execute(
        "SELECT id FROM entries WHERE kind='knowledge_claim' "
        "ORDER BY id DESC LIMIT 1").fetchone()["id"]
    iid = led.investigation_id()
    led.close()
    return d, entry, f"lc_kc_{iid}_{entry}", iid


def add_claim(d, statement, sources, supersedes=None):
    argv = ["claim", "--type", "scoped_finding", statement,
            "--sources", *sources,
            "--applicability", "when it holds",
            "--exclusions", "when it does not"]
    if supersedes:
        argv += ["--supersedes", supersedes]
    return run(*argv, cwd=d)


class TestCrossInvestigationSupersession:
    def test_full_lifecycle(self, tmp_path):
        from learning_contract.access import StoreAccessor
        from learning_contract.consultation import ConsultationIndex

        d_a, e_a, v1, iid_a = seed_investigation(tmp_path, "inv_a")

        # 1. A standalone export is valid
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        store_a = StoreAccessor(d_a / "learning_contract")
        assert not store_a.validate()

        # 2. B consults v1 from A's store (exact historical identity)
        idx = ConsultationIndex(store_a)
        assert any(c["id"] == v1 for c in idx._claims)

        # 3. B establishes v2 superseding v1 by stable LC id
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        assert run("record-external", "--command", "echo y", "--actor",
                   "developer", "--exit", "0", cwd=d_b).returncode == 0
        assert run("observe", "--property", "mrr", "--conditions", "c",
                   "--instrument", "i", "--provenance", "tool_attested",
                   "--intervention-ref", "external_execution:1", "0.95",
                   cwd=d_b).returncode == 0
        r = add_claim(d_b, "inv_b revised finding", ["observation:2"],
                      supersedes=v1)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["version"] == 1
        assert out["supersedes"] == v1

        # 4. B's combined export: valid, connected, edge materialized
        r = run("export-lc", "--dest", "learning_contract",
                "--include-bundle", str(d_a / "learning_contract"),
                cwd=d_b)
        assert r.returncode == 0, r.stderr
        summary = json.loads(r.stdout)
        assert summary.get("unresolved_supersessions") is None
        assert not summary.get("validation_problems")
        assert summary.get("applied_supersessions")
        store_b = StoreAccessor(d_b / "learning_contract")
        assert not store_b.validate()
        hist = store_b.filter("knowledge_claim", include_superseded=True)
        v1_rec = next(c for c in hist if c["id"] == v1)
        v2_rec = next(c for c in hist
                      if c.get("supersedes") == v1)
        assert v1_rec["superseded_by"] == v2_rec["id"]

        # 5. Fresh consultation: v2 active, v1 historically accessible
        active = StoreAccessor(d_b / "learning_contract").filter(
            "knowledge_claim")
        assert v2_rec["id"] in {c["id"] for c in active}
        assert v1 not in {c["id"] for c in active}
        # 6. Historical replay: v1 still resolvable
        hist_ids = {c["id"] for c in store_b.filter("knowledge_claim", include_superseded=True)}
        assert v1 in hist_ids

        # 7. Repeated combined export is idempotent
        r2 = run("export-lc", "--dest", "learning_contract",
                 "--include-bundle", str(d_a / "learning_contract"),
                 cwd=d_b)
        assert r2.returncode == 0, r2.stderr
        s2 = json.loads(r2.stdout)
        assert not s2.get("validation_problems")
        assert not s2.get("conflicts")

        # 8. Re-export of A does NOT resurrect v1 as active
        #    (incoming-edge discovery under an authorized --scan-dir; the
        #    default scan covers only the investigation's own directory —
        #    sibling stores require explicit authorization)
        r3 = run("export-lc", "--dest", "learning_contract",
                 "--scan-dir", str(tmp_path), cwd=d_a)
        assert r3.returncode == 0, r3.stderr
        store_a2 = StoreAccessor(d_a / "learning_contract")
        assert not store_a2.validate()
        active_a = {c["id"] for c in store_a2.filter("knowledge_claim")}
        assert v1 not in active_a
        v1_after = next(
            c for c in store_a2.filter("knowledge_claim",
                                       include_superseded=True)
            if c["id"] == v1)
        assert v1_after.get("superseded_by") == v2_rec["id"]

    def test_missing_predecessor_reported_not_silent(self, tmp_path):
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        assert run("record-external", "--command", "echo y", "--actor",
                   "developer", "--exit", "0", cwd=d_b).returncode == 0
        assert run("observe", "--property", "mrr", "--conditions", "c",
                   "--instrument", "i", "--provenance", "tool_attested",
                   "--intervention-ref", "external_execution:1", "0.9",
                   cwd=d_b).returncode == 0
        assert add_claim(d_b, "s", ["observation:2"],
                         supersedes=v1).returncode == 0
        # export WITHOUT A's bundle -> explicit dangling-supersedes
        # validation problem, nonzero exit (the contract flags the
        # missing predecessor; the export's summary carries the
        # diagnostic pointer to --include-bundle)
        r = run("export-lc", "--dest", "learning_contract",
                "--no-auto-discover", cwd=d_b)
        assert r.returncode == 3
        assert "dangling supersedes" in r.stderr
        assert v1 in r.stderr

    def test_source_bundle_conflict_refused(self, tmp_path):
        """A source bundle already superseding the predecessor with a
        DIFFERENT claim is an import error, never an overwrite (#25
        protections not relaxed)."""
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        # forge a bundle whose v1 is superseded by some other claim
        forged = tmp_path / "forged"
        forged.mkdir()
        for f in (d_a / "learning_contract").iterdir():
            (forged / f.name).write_text(f.read_text())
        claims = [json.loads(l) for l in
                  (forged / "knowledge_claims.jsonl").read_text().splitlines()
                  if l.strip()]
        for c in claims:
            if c["id"] == v1:
                c["superseded_by"] = "lc_kc_inv_other_99"
        (forged / "knowledge_claims.jsonl").write_text(
            "\n".join(json.dumps(c) for c in claims))
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        assert run("record-external", "--command", "echo y", "--actor",
                   "developer", "--exit", "0", cwd=d_b).returncode == 0
        assert run("observe", "--property", "mrr", "--conditions", "c",
                   "--instrument", "i", "--provenance", "tool_attested",
                   "--intervention-ref", "external_execution:1", "0.9",
                   cwd=d_b).returncode == 0
        assert add_claim(d_b, "s", ["observation:2"],
                         supersedes=v1).returncode == 0
        r = run("export-lc", "--dest", "learning_contract",
                "--include-bundle", str(forged),
                "--no-auto-discover", cwd=d_b)
        assert r.returncode == 3
        # publication blocked; the forged edge was NOT overwritten — the
        # import refusal is recorded in the summary (printed with the
        # validation branch's nonzero exit)
        summary = json.loads(r.stdout)
        assert any("refusing to overwrite" in e
                   for e in summary.get("import_errors", []))
        assert not summary.get("applied_supersessions")

    def test_capture_refusals(self, tmp_path):
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        # malformed supersedes
        r = add_claim(d_b, "s", ["observation:2"], supersedes="not-an-id")
        assert r.returncode == 2
        assert "stable LC claim id" in r.stderr
        # double supersede of the same external claim
        assert add_claim(d_b, "first", ["observation:2"],
                         supersedes="lc_kc_inv_ghost_1").returncode == 0
        r = add_claim(d_b, "second", ["observation:2"],
                      supersedes="lc_kc_inv_ghost_1")
        assert r.returncode == 3
        assert "already superseded by this investigation" in r.stderr

    def test_affected_applications_surfaced(self, tmp_path):
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        # B applies A's v1 to a B decision, then supersedes it
        assert run("decide-apply", "route on v1", cwd=d_b).returncode == 0
        r = run("apply", "--claim", v1, "--decision", "route on v1",
                "--applicability", "applicable", "--rationale", "r",
                "--influenced", "i", "--revalidation", "rv", cwd=d_b)
        assert r.returncode == 0, r.stderr
        assert run("record-external", "--command", "echo y", "--actor",
                   "developer", "--exit", "0", cwd=d_b).returncode == 0
        assert run("observe", "--property", "mrr", "--conditions", "c",
                   "--instrument", "i", "--provenance", "tool_attested",
                   "--intervention-ref", "external_execution:1", "0.9",
                   cwd=d_b).returncode == 0
        r = add_claim(d_b, "s", ["observation:2"], supersedes=v1)
        affected = json.loads(r.stdout)["supersession"]["affected_applications"]
        assert len(affected) == 1
        assert affected[0]["target_decision"]

    def test_registry_dedup_treats_edge_only_diff_as_same_claim(self, tmp_path):
        from investigate import registry as R
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        # same claim, one copy with an edge, one without
        base = json.loads((d_a / "learning_contract" /
                           "knowledge_claims.jsonl").read_text().splitlines()[0])
        with_edge = {**base, "superseded_by": "lc_kc_inv_b_9"}
        store1, store2 = tmp_path / "s1", tmp_path / "s2"
        for d, rec in ((store1, base), (store2, with_edge)):
            d.mkdir()
            (d / "knowledge_claims.jsonl").write_text(json.dumps(rec))
        reg = R.scan([tmp_path])
        conflicts = [c for e in reg for c in e.get("conflicts", [])]
        assert not conflicts


class TestIncomingSupersessions:
    def test_discovers_edges_for_own_claims_only(self, tmp_path):
        from investigate import registry as R
        d_a, _, v1, iid_a = seed_investigation(tmp_path, "inv_a")
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        # no edges yet
        stores, edges, competing = R.incoming_supersessions([tmp_path], iid_a)
        assert edges == {} and stores == [] and competing == {}
        # write an edge into a sibling copy
        edged = tmp_path / "inv_b" / "learning_contract"
        edged.mkdir(parents=True)
        rec = json.loads((d_a / "learning_contract" /
                          "knowledge_claims.jsonl").read_text().splitlines()[0])
        rec["superseded_by"] = "lc_kc_inv_bb_7"
        (edged / "knowledge_claims.jsonl").write_text(json.dumps(rec))
        stores, edges, competing = R.incoming_supersessions([tmp_path], iid_a)
        assert edges == {v1: "lc_kc_inv_bb_7"}
        assert competing == {}
        assert edged.resolve() in stores


class TestPublicationIntegrity:
    """A successful lifecycle must handle unsuccessful updates safely:
    a failed export leaves the destination byte-identical."""

    def _snapshot(self, dest):
        return {p.name: p.read_bytes() for p in dest.iterdir()
                if p.is_file()}

    def test_conflicted_export_preserves_destination(self, tmp_path):
        """Valid supersession + unrelated conflicting record in one run:
        nonzero exit, destination byte-identical (the lifecycle update
        must NOT land ahead of the gate)."""
        pytest.importorskip("learning_contract")
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        assert run("record-external", "--command", "echo y", "--actor",
                   "developer", "--exit", "0", cwd=d_b).returncode == 0
        assert run("observe", "--property", "mrr", "--conditions", "c",
                   "--instrument", "i", "--provenance", "tool_attested",
                   "--intervention-ref", "external_execution:1", "0.9",
                   cwd=d_b).returncode == 0
        assert add_claim(d_b, "superseding claim", ["observation:2"],
                         supersedes=v1).returncode == 0
        # an unrelated CONFLICT: mutate a destination record's content
        # under its stable id by editing B's own exported obs? Instead:
        # pre-seed the destination with a different record under an id
        # B's export will emit. B's observation 2 exports as
        # lc_obs_<iidB>_2 — plant a conflicting copy in A's dest first.
        from learning_contract.contract import Contract
        dest = d_a / "learning_contract"
        c = Contract(dest)
        led_b = Ledger(d_b / ".investigate")
        iid_b = led_b.investigation_id()
        obs_entry = led_b.db.execute(
            "SELECT id FROM entries WHERE kind='observation' "
            "ORDER BY id DESC LIMIT 1").fetchone()["id"]
        led_b.close()
        any_iv = c.all("intervention")[0]["id"]
        c.add("observation", id=f"lc_obs_{iid_b}_{obs_entry}",
              investigation_id=iid_b,
              intervention_id=any_iv,
              measured_property="PLANTED CONFLICT", value="x",
              conditions="c", instrument="i",
              provenance="directly_observed",
              created_at="2020-01-01T00:00:00+00:00")
        before = self._snapshot(dest)
        r = run("export-lc", "--dest", "learning_contract",
                "--include-bundle", str(d_a / "learning_contract"),
                "--no-auto-discover", cwd=d_b)
        assert r.returncode != 0
        assert json.loads(r.stdout).get("conflicts")
        # the supersession lifecycle update did NOT land
        assert self._snapshot(dest) == before


class TestCompetingEdges:
    def test_registry_rejects_distinct_successors(self, tmp_path):
        """v1->v2 in one store and v1->v3 in another are competing
        lifecycle assertions — reported as conflicts, never deduplicated
        into equivalence."""
        from investigate import registry as R
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        base = json.loads((d_a / "learning_contract" /
                           "knowledge_claims.jsonl").read_text()
                          .splitlines()[0])
        s2, s3 = tmp_path / "s2", tmp_path / "s3"
        for d, succ in ((s2, "lc_kc_inv_b_2"), (s3, "lc_kc_inv_c_9")):
            d.mkdir()
            (d / "knowledge_claims.jsonl").write_text(
                json.dumps({**base, "superseded_by": succ}))
        reg = R.scan([tmp_path])
        conflicts = [c for e in reg for c in e.get("conflicts", [])]
        assert conflicts and any(c["claim_id"] == v1 for c in conflicts)

    def test_incoming_discovery_reports_competing_successors(self, tmp_path):
        from investigate import registry as R
        d_a, _, v1, iid_a = seed_investigation(tmp_path, "inv_a")
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        base = json.loads((d_a / "learning_contract" /
                           "knowledge_claims.jsonl").read_text()
                          .splitlines()[0])
        for name, succ in (("e1", "lc_kc_inv_b_2"), ("e2", "lc_kc_inv_c_9")):
            d = tmp_path / name
            d.mkdir()
            (d / "knowledge_claims.jsonl").write_text(
                json.dumps({**base, "superseded_by": succ}))
        stores, edges, competing = R.incoming_supersessions([tmp_path],
                                                            iid_a)
        assert v1 not in edges  # ambiguous edge is never selected
        assert competing.get(v1) == ["lc_kc_inv_b_2", "lc_kc_inv_c_9"]


class TestDecisionTimeReplay:
    def test_predecessor_visible_at_earlier_decision_time(self, tmp_path):
        """Decision-time replay: a decision recorded BEFORE the
        supersession must still see the predecessor's basis as
        known-at-decision-time, and evidence post-dating the decision
        (the successor's) must not be smuggled into the historical view.
        Active-set filtering alone does not establish this."""
        pytest.importorskip("learning_contract")
        from learning_contract.contract import Contract as LCContract
        d_a, _, v1, _ = seed_investigation(tmp_path, "inv_a")
        # A records a decision grounded on v1's evidence, then exports
        dp_out = run("decide-apply", "route on v1", cwd=d_a)
        assert dp_out.returncode == 0, dp_out.stderr
        dp_dec = json.loads(dp_out.stdout)["id"]
        assert run("apply", "--claim", "3", "--decision", dp_dec,
                   "--applicability", "applicable", "--rationale", "r",
                   "--influenced", "i", "--revalidation", "rv",
                   cwd=d_a).returncode == 0
        assert run("export-lc", "--dest", "learning_contract",
                   "--no-auto-discover", cwd=d_a).returncode == 0
        a_store = LCContract(d_a / "learning_contract")
        dp_ids = [dp["id"] for dp in a_store.all("decision_point")]
        assert dp_ids
        dp_time = a_store.get("decision_point", dp_ids[0])["created_at"]
        # B supersedes v1 LATER and combines
        d_b, _, _, _ = seed_investigation(tmp_path, "inv_b")
        assert run("record-external", "--command", "echo y", "--actor",
                   "developer", "--exit", "0", cwd=d_b).returncode == 0
        assert run("observe", "--property", "mrr", "--conditions", "c",
                   "--instrument", "i", "--provenance", "tool_attested",
                   "--intervention-ref", "external_execution:1", "0.95",
                   cwd=d_b).returncode == 0
        assert add_claim(d_b, "b rev", ["observation:2"],
                         supersedes=v1).returncode == 0
        assert run("export-lc", "--dest", "learning_contract",
                   "--include-bundle", str(d_a / "learning_contract"),
                   "--no-auto-discover", cwd=d_b).returncode == 0
        combined = LCContract(d_b / "learning_contract")
        proj = combined.decision_time_projection(dp_ids[0])
        for ev in proj["evidence_at_decision_time"]:
            assert "error" not in ev or "TEMPORAL" not in ev.get("error", ""), ev
            # every evidence presented as known-at-decision-time really
            # predates the decision
            t = ev.get("created_at", ev.get("registered_at", ""))
            assert not t or t <= dp_time, ev.get("id")
        # the successor's basis (B's observation) postdates the decision
        # and is NOT in the historical evidence set
        hist_ids = {e.get("id") for e in proj["evidence_at_decision_time"]}
        iid_b = Ledger(d_b / ".investigate").investigation_id()
        assert f"lc_obs_{iid_b}_2" not in hist_ids


class TestCompetingOnlyRefusal:
    def test_competing_only_discovery_refuses_and_preserves_destination(self, tmp_path):
        """When the ONLY discovered relationships are competing (edges
        empty, competing nonempty), the export must refuse with a
        nonzero exit — including the bundles would trip import conflicts,
        but EXCLUDING them would let the export succeed and resurrect
        the superseded claim as active. Destination stays unchanged."""
        pytest.importorskip("learning_contract.access")
        from investigate import registry as R
        d_a, _, v1, iid_a = seed_investigation(tmp_path, "inv_a")
        r0 = run("export-lc", "--dest", "learning_contract",
                 "--no-auto-discover", cwd=d_a)
        assert r0.returncode == 0, r0.stderr
        before = {p.name: p.read_bytes()
                  for p in (d_a / "learning_contract").iterdir()
                  if p.is_file()}
        base = json.loads((d_a / "learning_contract" /
                           "knowledge_claims.jsonl").read_text()
                          .splitlines()[0])
        for name, succ in (("e1", "lc_kc_inv_b_2"), ("e2", "lc_kc_inv_c_9")):
            d = tmp_path / name
            d.mkdir()
            (d / "knowledge_claims.jsonl").write_text(
                json.dumps({**base, "superseded_by": succ}))
        stores, edges, competing = R.incoming_supersessions([tmp_path], iid_a)
        assert edges == {} and competing  # exclusively competing
        r = run("export-lc", "--dest", "learning_contract",
                "--scan-dir", str(tmp_path), cwd=d_a)
        assert r.returncode == 3, (r.returncode, r.stderr)
        assert "COMPETING SUPERSESSION" in r.stderr
        assert "refusing to export" in r.stderr
        after = {p.name: p.read_bytes()
                 for p in (d_a / "learning_contract").iterdir()
                 if p.is_file()}
        assert after == before, "destination changed on a refused export"
