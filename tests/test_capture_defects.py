"""Regression tests for capture defects D1-D5 (PR #16 corrections)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, prereg, run  # noqa: E402

from investigate.ledger import Ledger


def ready(tmp_path):
    init_with_prereg(tmp_path, lock=True)
    return Ledger(tmp_path / ".investigate")


class TestD1CommitmentValidation:
    """D1: run --rung requires a locked design; draft designs stay unbound."""

    def test_rung_with_locked_design_succeeds(self, tmp_path):
        ready(tmp_path)
        r = run("run", "--rung", "0", "--timeout", "5",
                "echo", "hello", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["governing_design"] == "preregistration:1"
        assert out["ladder_rung"] == 0
        # the execution can be cited by a receipt for reconciliation
        led = Ledger(tmp_path / ".investigate")
        meta = json.loads(led.entry_get(out["entry"])["notes"])
        assert meta["governing_design"] == "preregistration:1"
        assert meta["ladder_rung"] == 0

    def test_rung_without_locked_design_refused(self, tmp_path):
        """A draft prereg must not label exploratory work as committed."""
        assert run("init", "Q?", cwd=tmp_path).returncode == 0
        (tmp_path / "p.json").write_text(json.dumps(prereg()))
        assert run("decide", "--submit", "p.json", cwd=tmp_path).returncode == 0
        # prereg is DRAFT, not locked
        r = run("run", "--rung", "0", "--timeout", "5",
                "echo", "hello", cwd=tmp_path)
        assert r.returncode == 3
        assert "locked design" in r.stderr

    def test_exploratory_run_without_rung_succeeds_unbound(self, tmp_path):
        """Exploratory work without --rung is preserved, never auto-bound."""
        assert run("init", "Q?", cwd=tmp_path).returncode == 0
        r = run("run", "--timeout", "5", "echo", "hello", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out.get("governing_design") is None
        assert out.get("ladder_rung") is None

    def test_receipt_can_cite_direct_execution_and_ground_rung(self, tmp_path):
        """Full D1 integration: run + receipt = grounded rung (verified
        through context projection, not just receipt creation)."""
        ready(tmp_path)
        r = run("run", "--rung", "0", "--timeout", "5",
                "echo", "probe", cwd=tmp_path)
        exec_out = json.loads(r.stdout)
        ev = tmp_path / "ev.json"
        ev.write_text(json.dumps({"observations": [{"value": 1}]}))
        r2 = run("receipt", str(ev), "--claim", "probe ran",
                 "--scope", "{}", "--rung", "0",
                 "--design", "preregistration:1",
                 "--execution-ref", f"direct_execution:{exec_out['entry']}",
                 "--validity", "holds at this head",
                 cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr
        # the rung must actually be grounded in the context projection
        ctx = json.loads(run("context", cwd=tmp_path).stdout)
        assert not any(i["fidelity"] == 0 for i in ctx["not_executed"]), \
            "rung 0 should be grounded (done) after run + receipt"

    def test_unregistered_rung_refused(self, tmp_path):
        """--rung must name a fidelity that exists in the locked ladder."""
        ready(tmp_path)
        r = run("run", "--rung", "99", "--timeout", "5",
                "echo", "hello", cwd=tmp_path)
        assert r.returncode == 3
        assert "not registered" in r.stderr


class TestD3PortableEvidence:
    """D3: portable paths, correct supersession, external artifacts."""

    def test_duplicate_basenames_survive_projection(self, tmp_path):
        """baseline/results.json and candidate/results.json must BOTH appear
        in the projected context (not collapsed by basename)."""
        ready(tmp_path)
        for d in ("baseline", "candidate"):
            p = tmp_path / d / "results.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"source": d}))
            run("ingest", str(p), cwd=tmp_path)
        ctx = json.loads(run("context", cwd=tmp_path).stdout)
        evidence_files = [e["file"] for e in ctx["active_evidence"]]
        assert any("baseline" in f for f in evidence_files), \
            f"baseline evidence missing from projection: {evidence_files}"
        assert any("candidate" in f for f in evidence_files), \
            f"candidate evidence missing from projection: {evidence_files}"

    def test_native_artifact_survives_export(self, tmp_path):
        """A non-JSON file must round-trip through export without error."""
        ready(tmp_path)
        log = tmp_path / "build.log"
        log.write_text("Step 1: compile\nStep 2: link\nDone.\n")
        run("ingest", str(log), cwd=tmp_path)
        r = run("export", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        export_meta = json.loads(r.stdout)
        bundle = json.loads(Path(export_meta["path"]).read_text())
        log_ev = [e for e in bundle.get("evidence", [])
                  if "build.log" in e.get("file", "")]
        assert len(log_ev) == 1
        assert log_ev[0]["embedded"] is True
        assert log_ev[0]["encoding"] == "base64"

    def test_external_artifact_exports_as_unavailable(self, tmp_path):
        """An [external]/ artifact exports without pretending it's embedded."""
        ready(tmp_path)
        ev = Path("/tmp/external_export_test.json")
        ev.write_text(json.dumps({"external": True}))
        run("ingest", str(ev), cwd=tmp_path)
        r = run("export", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        export_meta = json.loads(r.stdout)
        bundle = json.loads(Path(export_meta["path"]).read_text())
        ext_ev = [e for e in bundle.get("evidence", [])
                  if "[external]" in e.get("file", "")]
        assert len(ext_ev) == 1
        assert ext_ev[0]["embedded"] is False
        assert ext_ev[0]["availability"] == "external_unavailable"

    def test_relative_path_stored(self, tmp_path):
        ready(tmp_path)
        ev = tmp_path / "results" / "probe.json"
        ev.parent.mkdir(parents=True, exist_ok=True)
        ev.write_text(json.dumps({"value": 1}))
        r = run("ingest", str(ev), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        # the stored file should be a relative path, not just the basename
        led = Ledger(tmp_path / ".investigate")
        meta = json.loads(led.entry_get(out["entry"])["notes"])
        assert "/" in meta["file"]  # relative path, not bare name
        assert "results/probe.json" in meta["file"]

    def test_duplicate_basenames_different_dirs_not_superseded(self, tmp_path):
        """baseline/results.json must NOT supersede candidate/results.json."""
        ready(tmp_path)
        for d in ("baseline", "candidate"):
            p = tmp_path / d / "results.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"source": d}))
            run("ingest", str(p), cwd=tmp_path)
        led = Ledger(tmp_path / ".investigate")
        evidence = [e for e in led.entries() if e["kind"] == "evidence"]
        # both should be active (neither superseded)
        for e in evidence:
            meta = json.loads(e["notes"])
            assert "superseded_by" not in meta, \
                f"evidence {e['id']} ({meta['file']}) was incorrectly superseded"

    def test_same_path_supersedes(self, tmp_path):
        ready(tmp_path)
        ev = tmp_path / "results.json"
        ev.write_text(json.dumps({"v": 1}))
        run("ingest", str(ev), cwd=tmp_path)
        ev.write_text(json.dumps({"v": 2}))
        run("ingest", str(ev), cwd=tmp_path)
        led = Ledger(tmp_path / ".investigate")
        evidence = [e for e in led.entries() if e["kind"] == "evidence"]
        metas = [json.loads(e["notes"]) for e in evidence]
        assert any("superseded_by" in m for m in metas)

    def test_external_artifact_honest_reference(self, tmp_path):
        ready(tmp_path)
        ev = Path("/tmp/external_artifact_test.json")
        ev.write_text(json.dumps({"external": True}))
        r = run("ingest", str(ev), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        led = Ledger(tmp_path / ".investigate")
        out = json.loads(r.stdout)
        meta = json.loads(led.entry_get(out["entry"])["notes"])
        assert "[external]" in meta["file"]
        assert meta["sha"]  # digest is the portable identity

    def test_two_external_artifacts_same_basename_distinct(self, tmp_path):
        """Two different external files BOTH named results.json must NOT
        supersede each other — their full digests distinguish them."""
        ready(tmp_path)
        # create two different files with IDENTICAL basenames in /tmp
        for i, content in enumerate([{"run": 1}, {"run": 2}]):
            p = Path(f"/tmp/ext_same_base_{i}/results.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(content))
            run("ingest", str(p), cwd=tmp_path)
        led = Ledger(tmp_path / ".investigate")
        ext_evs = [e for e in led.entries() if e["kind"] == "evidence"]
        metas = [json.loads(e["notes"]) for e in ext_evs]
        files = [m["file"] for m in metas]
        # both are [external]/<full_digest>/results.json with different digests
        assert all("[external]/" in f for f in files)
        assert all("results.json" in f for f in files)
        assert len(set(files)) == 2, \
            f"external artifacts with same basename should have distinct identities: {files}"


class TestRoundTrip:
    """End-to-end: ingest → export → import → context → verify."""

    def test_native_artifact_round_trip(self, tmp_path):
        """A non-JSON file survives ingest → export → import."""
        src = tmp_path / "src"
        src.mkdir()
        init_with_prereg(src, lock=True)
        log = src / "build.log"
        log.write_text("Step 1: compile\nStep 2: link\nDone.\n")
        run("ingest", str(log), cwd=src)
        r = run("export", cwd=src)
        assert r.returncode == 0, r.stderr
        bundle_path = json.loads(r.stdout)["path"]
        dest = tmp_path / "dest"
        dest.mkdir()
        r2 = run("import", bundle_path, cwd=dest)
        assert r2.returncode == 0, r2.stderr
        # the log file must be materialized at the destination
        restored = dest / "build.log"
        assert restored.exists(), "native artifact not materialized on import"
        assert restored.read_text() == "Step 1: compile\nStep 2: link\nDone.\n"

    def test_nested_evidence_round_trip(self, tmp_path):
        """baseline/results.json survives ingest → export → import."""
        src = tmp_path / "src"
        src.mkdir()
        init_with_prereg(src, lock=True)
        ev = src / "baseline" / "results.json"
        ev.parent.mkdir(parents=True)
        ev.write_text(json.dumps({"metric": 42}))
        run("ingest", str(ev), cwd=src)
        r = run("export", cwd=src)
        assert r.returncode == 0, r.stderr
        bundle_path = json.loads(r.stdout)["path"]
        dest = tmp_path / "dest"
        dest.mkdir()
        r2 = run("import", bundle_path, cwd=dest)
        assert r2.returncode == 0, r2.stderr
        restored = dest / "baseline" / "results.json"
        assert restored.exists(), "nested evidence not materialized on import"
        assert json.loads(restored.read_text())["metric"] == 42

    def test_external_artifact_round_trip(self, tmp_path):
        """An external artifact survives export → import as a registration."""
        src = tmp_path / "src"
        src.mkdir()
        init_with_prereg(src, lock=True)
        ext = Path("/tmp/ext_roundtrip_test.json")
        ext.write_text(json.dumps({"external": True}))
        run("ingest", str(ext), cwd=src)
        r = run("export", cwd=src)
        assert r.returncode == 0, r.stderr
        bundle_path = json.loads(r.stdout)["path"]
        dest = tmp_path / "dest"
        dest.mkdir()
        r2 = run("import", bundle_path, cwd=dest)
        assert r2.returncode == 0, r2.stderr
        # the external artifact is NOT materialized — it's a registration
        ctx = json.loads(run("context", cwd=dest).stdout)
        ext_ev = [e for e in ctx["active_evidence"]
                  if "[external]" in e.get("file", "")]
        assert len(ext_ev) == 1
        assert ext_ev[0]["available"] is False

    def test_full_lifecycle_round_trip(self, tmp_path):
        """Ingest (JSON + native + nested) → export → import → context
        shows all evidence with correct identities; re-export matches."""
        src = tmp_path / "src"
        src.mkdir()
        init_with_prereg(src, lock=True)
        # JSON evidence
        (src / "results.json").write_text(json.dumps({"v": 1}))
        run("ingest", str(src / "results.json"), cwd=src)
        # native artifact
        (src / "run.log").write_text("PASS\n")
        run("ingest", str(src / "run.log"), cwd=src)
        # nested
        (src / "sub" / "data.json").parent.mkdir()
        (src / "sub" / "data.json").write_text(json.dumps({"nested": True}))
        run("ingest", str(src / "sub" / "data.json"), cwd=src)

        r = run("export", cwd=src)
        assert r.returncode == 0, r.stderr
        bundle_path = json.loads(r.stdout)["path"]

        dest = tmp_path / "dest"
        dest.mkdir()
        r2 = run("import", bundle_path, cwd=dest)
        assert r2.returncode == 0, r2.stderr

        ctx = json.loads(run("context", cwd=dest).stdout)
        files = sorted(e["file"] for e in ctx["active_evidence"])
        assert len(files) == 3
        assert any("results.json" in f for f in files)
        assert any("run.log" in f for f in files)
        assert any("sub/data.json" in f or "sub\\data.json" in f for f in files)

        # Re-export from the imported destination and verify evidence integrity
        r3 = run("export", cwd=dest)
        assert r3.returncode == 0, r3.stderr
        reexport_path = json.loads(r3.stdout)["path"]
        reexport = json.loads(Path(reexport_path).read_text())
        orig = json.loads(Path(bundle_path).read_text())
        # same number of evidence records survived the round-trip
        assert len(reexport["evidence"]) == len(orig["evidence"])
        # every native (base64) evidence payload's digest matches between
        # export and re-export; JSON payloads may differ due to serialization
        orig_by_file = {e.get("file"): e for e in orig["evidence"]}
        for ev in reexport["evidence"]:
            orig_ev = orig_by_file.get(ev.get("file"))
            if orig_ev and orig_ev.get("encoding") == "base64":
                # native artifacts: bytes must be identical
                assert ev.get("sha") == orig_ev.get("sha"), \
                    f"native artifact digest mismatch on re-export: {ev['file']}"
            # JSON payloads: semantic equivalence (data matches)
            if orig_ev and orig_ev.get("encoding") == "json":
                assert ev.get("data") == orig_ev.get("data"), \
                    f"JSON payload content changed on re-export: {ev['file']}"

    def test_import_rejects_investigate_path(self, tmp_path):
        """Evidence targeting .investigate/ must be refused."""
        src = tmp_path / "src"
        src.mkdir()
        init_with_prereg(src, lock=True)
        (src / "safe.json").write_text(json.dumps({"v": 1}))
        run("ingest", str(src / "safe.json"), cwd=src)
        r = run("export", cwd=src)
        bundle_path = json.loads(r.stdout)["path"]
        # tamper: change the evidence file path to target .investigate/
        bundle = json.loads(Path(bundle_path).read_text())
        for ev in bundle.get("evidence", []):
            if ev.get("file"):
                ev["file"] = ".investigate/ledger.db"
        # remove the manifest so the tampered bundle isn't rejected on digest
        bundle.pop("manifest", None)
        tampered = tmp_path / "tampered.json"
        tampered.write_text(json.dumps(bundle))
        dest = tmp_path / "dest"
        dest.mkdir()
        r2 = run("import", str(tampered), cwd=dest)
        assert r2.returncode == 3
        assert ".investigate" in r2.stderr

    def test_import_rejects_digest_mismatch(self, tmp_path):
        """A corrupted native payload must be rejected on import AND
        leave the destination directory clean (no partial .investigate/)."""
        src = tmp_path / "src"
        src.mkdir()
        init_with_prereg(src, lock=True)
        (src / "data.log").write_text("original content\n")
        run("ingest", str(src / "data.log"), cwd=src)
        r = run("export", cwd=src)
        bundle_path = json.loads(r.stdout)["path"]
        bundle = json.loads(Path(bundle_path).read_text())
        # tamper: corrupt the base64 payload but keep the original sha
        import base64
        for ev in bundle.get("evidence", []):
            if ev.get("data_b64"):
                ev["data_b64"] = base64.b64encode(b"CORRUPTED").decode()
        bundle.pop("manifest", None)
        tampered = tmp_path / "tampered.json"
        tampered.write_text(json.dumps(bundle))
        dest = tmp_path / "dest"
        dest.mkdir()
        r2 = run("import", str(tampered), cwd=dest)
        assert r2.returncode == 3
        assert "digest mismatch" in r2.stderr
        # the destination must remain clean — no partial .investigate/
        assert not (dest / ".investigate").exists(), \
            "corrupted bundle left partial .investigate/ state behind"
class TestD2NativeArtifacts:
    """D2: non-JSON files register without conversion."""

    def test_plain_text_log(self, tmp_path):
        ready(tmp_path)
        log = tmp_path / "build.log"
        log.write_text("Step 1: compile\nStep 2: link\nDone.\n")
        r = run("ingest", str(log), cwd=tmp_path)
        assert r.returncode == 0, r.stderr

    def test_yaml_file(self, tmp_path):
        ready(tmp_path)
        cfg = tmp_path / "config.yaml"
        cfg.write_text("key: value\nlist:\n  - item1\n  - item2\n")
        r = run("ingest", str(cfg), cwd=tmp_path)
        assert r.returncode == 0, r.stderr

    def test_utf8_bom_json(self, tmp_path):
        ready(tmp_path)
        bom = tmp_path / "bom.json"
        bom.write_bytes(b"\xef\xbb\xbf" + json.dumps({"key": "val"}).encode())
        r = run("ingest", str(bom), cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        led = Ledger(tmp_path / ".investigate")
        meta = json.loads(led.entry_get(out["entry"])["notes"])
        # BOM-stripped JSON should still extract keys
        assert "key" in meta.get("keys", [])


class TestD4CostAccounting:
    """D4: wall_seconds at full precision; timeout recorded."""

    def test_wall_seconds_precision(self, tmp_path):
        ready(tmp_path)
        r = run("run", "--timeout", "5", "echo", "fast", cwd=tmp_path)
        assert r.returncode == 0
        out = json.loads(r.stdout)
        # wall_seconds, not wall_min
        assert "wall_seconds" in out
        assert out["wall_seconds"] < 5

    def test_ledger_value_in_minutes_for_compat(self, tmp_path):
        """The generic entry.value stays in minutes for backward compat;
        precise wall_seconds lives in the notes metadata."""
        ready(tmp_path)
        r = run("run", "--timeout", "5", "echo", "fast", cwd=tmp_path)
        out = json.loads(r.stdout)
        led = Ledger(tmp_path / ".investigate")
        entry = led.entry_get(out["entry"])
        # value should be small (< 1 minute for a sub-second echo)
        assert entry["value"] < 1.0, \
            f"entry.value {entry['value']} looks like seconds, not minutes"
        meta = json.loads(entry["notes"])
        assert meta["wall_seconds"] < 5  # precise seconds in metadata

    def test_timeout_records_attempt(self, tmp_path):
        ready(tmp_path)
        r = run("run", "--timeout", "1", "sleep", "10", cwd=tmp_path)
        assert r.returncode == 124  # standard timeout exit code
        out = json.loads(r.stdout)
        assert out["timeout"] is True
        assert out["returncode"] is None
        assert out["wall_seconds"] >= 1
        # the entry exists in the ledger
        led = Ledger(tmp_path / ".investigate")
        meta = json.loads(led.entry_get(out["entry"])["notes"])
        assert meta["timeout"] is True


class TestD5GatherVocabulary:
    """D5: extended vocabulary accepted."""

    @pytest.mark.parametrize("kind", [
        "ci-log", "pr-state", "test-output", "dependency-state",
        "internal-code", "internal-history", "external",
    ])
    def test_gather_kind_accepted(self, tmp_path, kind):
        assert run("init", "Q?", cwd=tmp_path).returncode == 0
        r = run("gather", "--kind", kind, "--ref", "test-ref", cwd=tmp_path)
        assert r.returncode == 0, r.stderr

    def test_invalid_kind_rejected(self, tmp_path):
        assert run("init", "Q?", cwd=tmp_path).returncode == 0
        r = run("gather", "--kind", "made-up", "--ref", "ref", cwd=tmp_path)
        assert r.returncode != 0
