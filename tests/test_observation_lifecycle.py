"""Regression tests for— audited observation supersession/void.

Two operations, both preserving the original record:
  * supersede (`observe --supersedes N`) — replace a mis-captured
    observation with a corrected one
  * void (`investigate void N --reason R`) — mark unusable, no replacement

Criteria under test: original values/receipts/decision-time records
unchanged; superseded/voided observations excluded from ACTIVE use (new
claims may not cite them) while remaining historically accessible; claims
relying on the corrected observation are surfaced for reassessment; LC
export and repeat export preserve the correction; no ledger/JSONL editing.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, run  # noqa: E402

from investigate.ledger import Ledger


def ready(tmp_path):
    init_with_prereg(tmp_path, lock=True)
    return Ledger(tmp_path / ".investigate")


def execution(tmp_path):
    assert run("record-external", "--command", "echo x", "--actor",
               "developer", "--exit", "0", cwd=tmp_path).returncode == 0


def observe(tmp_path, prop="mrr", value="0.5", supersedes=None):
    argv = ["observe", "--property", prop, "--conditions", "c",
            "--instrument", "i", "--provenance", "tool_attested",
            "--intervention-ref", "external_execution:1", value]
    if supersedes is not None:
        argv += ["--supersedes", str(supersedes)]
    r = run(*argv, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def claim(tmp_path, sources, statement="s"):
    return run("claim", "--type", "scoped_finding", statement,
               "--sources", *sources,
               "--applicability", "when it holds",
               "--exclusions", "when it does not", cwd=tmp_path)


def meta_of(led, entry_id):
    return json.loads(led.entry_get(entry_id)["notes"])


class TestSupersede:
    def test_correction_links_both_directions(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, value="0.9")
        second = observe(tmp_path, value="0.95", supersedes=first["entry"])
        assert second["correction"]["superseded_entry"] == first["entry"]
        led = Ledger(tmp_path / ".investigate")
        prior = meta_of(led, first["entry"])
        assert prior["superseded_by"] == f"observation:{second['entry']}"
        # original row is preserved, not rewritten
        assert prior["value"] == "0.9"
        assert meta_of(led, second["entry"])["supersedes"] == \
            f"observation:{first['entry']}"

    def test_affected_claims_surfaced_for_reassessment(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        assert claim(tmp_path, [f"observation:{first['entry']}"],
                     "claim grounded on the mis-capture").returncode == 0
        second = observe(tmp_path, value="0.95", supersedes=first["entry"])
        affected = second["correction"]["affected_claims"]
        assert len(affected) == 1
        assert "mis-capture" in affected[0]["statement"]

    def test_new_claims_cannot_cite_superseded_observation(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        second = observe(tmp_path, value="0.95", supersedes=first["entry"])
        r = claim(tmp_path, [f"observation:{first['entry']}"])
        assert r.returncode == 3
        assert "superseded observation" in r.stderr
        assert f"observation:{second['entry']}" in r.stderr
        assert claim(tmp_path, [f"observation:{second['entry']}"]
                     ).returncode == 0

    def test_double_supersede_refused(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        observe(tmp_path, value="0.95", supersedes=first["entry"])
        r = run("observe", "--property", "m", "--conditions", "c",
                "--instrument", "i", "--intervention-ref",
                "external_execution:1", "0.96",
                "--supersedes", str(first["entry"]), cwd=tmp_path)
        assert r.returncode == 3
        assert "already superseded" in r.stderr

    def test_supersede_non_observation_refused(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        r = run("observe", "--property", "m", "--conditions", "c",
                "--instrument", "i", "--intervention-ref",
                "external_execution:1", "1.0",
                "--supersedes", "1", cwd=tmp_path)
        assert r.returncode == 3
        assert "not an observation" in r.stderr

    def test_export_excludes_superseded_from_active_keeps_history(self, tmp_path):
        pytest.importorskip("learning_contract.access", reason="learning_contract.access not in this release (0.1.0a1 wheel predates it)")
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, prop="mrr", value="0.9")
        second = observe(tmp_path, prop="mrr", value="0.95",
                         supersedes=first["entry"])
        assert run("export-lc", "--dest", "lc_out", cwd=tmp_path
                   ).returncode == 0
        sys.path.insert(0, str(Path(
            "~/tools/learning-contract/src").expanduser()))
        from learning_contract.access import StoreAccessor
        a = StoreAccessor(tmp_path / "lc_out")
        assert not a.validate()
        active_vals = {str(o.get("value")) for o in a.filter("observation")}
        assert "0.95" in active_vals and "0.9" not in active_vals
        hist = a.filter("observation", include_superseded=True)
        hist_vals = {str(o.get("value")) for o in hist}
        assert "0.9" in hist_vals  # historically accessible
        prior_row = next(o for o in hist if str(o.get("value")) == "0.9")
        repl_row = next(o for o in hist if str(o.get("value")) == "0.95")
        assert prior_row["superseded_by"] == repl_row["id"]

    def test_repeat_export_preserves_correction(self, tmp_path):
        pytest.importorskip("learning_contract.access", reason="learning_contract.access not in this release (0.1.0a1 wheel predates it)")
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        observe(tmp_path, value="0.95", supersedes=first["entry"])
        assert run("export-lc", "--dest", "lc_out", cwd=tmp_path
                   ).returncode == 0
        r2 = run("export-lc", "--dest", "lc_out", cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        summary = json.loads(r2.stdout)
        assert summary.get("validation_problems", []) == []

    def test_receipt_captured_before_correction_is_untouched(self, tmp_path):
        """Historical receipts are artifacts of their time; a later
        correction must not rewrite them."""
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        (tmp_path / "ev.json").write_text(json.dumps(
            {"runner": "t", "observations": []}))
        assert run("receipt", "ev.json", "--claim", "c",
                   "--scope", '{"store": "s"}', cwd=tmp_path
                   ).returncode == 0
        led = Ledger(tmp_path / ".investigate")
        receipt_notes = next(
            e["notes"] for e in led.entries() if e["kind"] == "receipt")
        observe(tmp_path, value="0.95", supersedes=first["entry"])
        led2 = Ledger(tmp_path / ".investigate")
        receipt_notes2 = next(
            e["notes"] for e in led2.entries() if e["kind"] == "receipt")
        assert receipt_notes == receipt_notes2


class TestVoid:
    def test_void_records_audit_and_marks_target(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, prop="smoke", value="1")
        r = run("void", str(first["entry"]),
                "--reason", "CLI format probe, not a measurement",
                cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["record_type"] == "observation_void"
        assert out["voided"] == first["entry"]
        led = Ledger(tmp_path / ".investigate")
        target = meta_of(led, first["entry"])
        assert target["voided_by"] == f"observation_void:{out['entry']}"
        assert target["void_reason"] == "CLI format probe, not a measurement"
        assert target["value"] == "1"  # original preserved
        audit = meta_of(led, out["entry"])
        assert audit["reason"].startswith("CLI format probe")

    def test_new_claims_cannot_cite_voided_observation(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        run("void", str(first["entry"]), "--reason", "bad capture",
            cwd=tmp_path)
        r = claim(tmp_path, [f"observation:{first['entry']}"])
        assert r.returncode == 3
        assert "voided observation" in r.stderr
        assert "bad capture" in r.stderr

    def test_void_surfaces_affected_claims(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        claim(tmp_path, [f"observation:{first['entry']}"], "grounded on bad")
        r = run("void", str(first["entry"]), "--reason", "probe",
                cwd=tmp_path)
        assert len(json.loads(r.stdout)["affected_claims"]) == 1

    def test_void_refusals(self, tmp_path):
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path)
        # void a non-observation
        r = run("void", "1", "--reason", "x", cwd=tmp_path)
        assert r.returncode == 3
        assert "not an observation" in r.stderr
        # double void
        run("void", str(first["entry"]), "--reason", "x", cwd=tmp_path)
        r = run("void", str(first["entry"]), "--reason", "y", cwd=tmp_path)
        assert r.returncode == 3
        assert "already voided" in r.stderr
        # supersede a voided observation
        r = run("observe", "--property", "m", "--conditions", "c",
                "--instrument", "i", "--intervention-ref",
                "external_execution:1", "2.0",
                "--supersedes", str(first["entry"]), cwd=tmp_path)
        assert r.returncode == 3
        assert "already voided" in r.stderr

    def test_export_carries_void_as_evidence_validity(self, tmp_path):
        pytest.importorskip("learning_contract.access", reason="learning_contract.access not in this release (0.1.0a1 wheel predates it)")
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, prop="smoke", value="1")
        run("void", str(first["entry"]), "--reason", "probe artifact",
            cwd=tmp_path)
        assert run("export-lc", "--dest", "lc_out", cwd=tmp_path
                   ).returncode == 0
        from learning_contract.access import StoreAccessor
        a = StoreAccessor(tmp_path / "lc_out")
        obs = a.filter("observation", include_superseded=True)
        assert any(str(o.get("value")) == "1" for o in obs)  # preserved
        evv = a.filter("evidence_validity", include_superseded=True)
        assert any(e.get("invalidation_reason") == "probe artifact"
                   for e in evv)
        r2 = run("export-lc", "--dest", "lc_out", cwd=tmp_path)
        assert r2.returncode == 0 and \
            json.loads(r2.stdout).get("validation_problems", []) == []


class TestPostExportCorrection:
    """Corrections captured AFTER the observation already exported into a
    destination — the incremental path. A destination observation whose
    only change is gaining superseded_by is a lifecycle update applied to
    the PROSPECTIVE copy; the real destination is never mutated unless
    the prospective store validates clean."""

    def _snapshot(self, dest):
        return {p.name: p.read_bytes()
                for p in dest.iterdir() if p.is_file()}

    def test_supersede_after_export_updates_destination(self, tmp_path):
        pytest.importorskip("learning_contract.access", reason="learning_contract.access not in this release (0.1.0a1 wheel predates it)")
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, prop="mrr", value="0.9")
        assert run("export-lc", "--dest", "lc_out", "--no-auto-discover",
                   cwd=tmp_path).returncode == 0
        # correction captured AFTER the export
        second = observe(tmp_path, prop="mrr", value="0.95",
                         supersedes=first["entry"])
        r = run("export-lc", "--dest", "lc_out", "--no-auto-discover",
                cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        summary = json.loads(r.stdout)
        assert summary.get("lifecycle_updates"), "edge not applied"
        from learning_contract.access import StoreAccessor
        a = StoreAccessor(tmp_path / "lc_out")
        assert not a.validate()
        active_vals = {str(o.get("value"))
                       for o in a.filter("observation")}
        assert "0.95" in active_vals and "0.9" not in active_vals
        # repeat export after the update is idempotent
        r2 = run("export-lc", "--dest", "lc_out", "--no-auto-discover",
                 cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        assert not json.loads(r2.stdout).get("conflicts")

    def test_failed_export_leaves_destination_byte_identical(self, tmp_path):
        """A run combining a valid lifecycle update with an unrelated
        CONFLICTING record must leave the destination untouched — the
        update never lands ahead of the gate."""
        pytest.importorskip("learning_contract.access", reason="learning_contract.access not in this release (0.1.0a1 wheel predates it)")
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, prop="mrr", value="0.9")
        other = observe(tmp_path, prop="latency_ms", value="12.0")
        assert run("export-lc", "--dest", "lc_out", "--no-auto-discover",
                   cwd=tmp_path).returncode == 0
        before = self._snapshot(tmp_path / "lc_out")
        # a valid correction (lifecycle update) PLUS a content mutation
        # under a stable id (conflict) in the same run
        observe(tmp_path, prop="mrr", value="0.95", supersedes=first["entry"])
        led = Ledger(tmp_path / ".investigate")
        row = led.entry_get(other["entry"])
        meta = json.loads(row["notes"])
        meta["value"] = "999.0"  # same id, different content -> conflict
        led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                       (json.dumps(meta), other["entry"]))
        led.db.commit()
        led.close()
        r = run("export-lc", "--dest", "lc_out", "--no-auto-discover",
                cwd=tmp_path)
        assert r.returncode != 0
        assert json.loads(r.stdout).get("conflicts")
        assert self._snapshot(tmp_path / "lc_out") == before

    def test_void_known_since_is_the_void_event_time(self, tmp_path):
        """known_since = when the invalidation became KNOWN (the
        observation_void event), never the original observation's
        creation time — otherwise historical replay would see the
        invalidation before the void existed."""
        pytest.importorskip("learning_contract.access", reason="learning_contract.access not in this release (0.1.0a1 wheel predates it)")
        ready(tmp_path)
        execution(tmp_path)
        first = observe(tmp_path, prop="smoke", value="1")
        out = run("void", str(first["entry"]), "--reason", "probe",
                  cwd=tmp_path)
        void_entry = json.loads(out.stdout)["entry"]
        assert run("export-lc", "--dest", "lc_out", "--no-auto-discover",
                   cwd=tmp_path).returncode == 0
        led = Ledger(tmp_path / ".investigate")
        void_created = led.entry_get(void_entry)["created_at"]
        obs_created = led.entry_get(first["entry"])["created_at"]
        led.close()
        from learning_contract.access import StoreAccessor
        a = StoreAccessor(tmp_path / "lc_out")
        evv = next(e for e in
                   a.filter("evidence_validity", include_superseded=True)
                   if e.get("invalidation_reason") == "probe")
        assert evv["known_since"] == void_created
        assert void_created >= obs_created
