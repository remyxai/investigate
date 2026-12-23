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

    def test_receipt_can_cite_direct_execution(self, tmp_path):
        """Full D1 integration: run + receipt = grounded rung."""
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
                 cwd=tmp_path)
        assert r2.returncode == 0, r2.stderr


class TestD3PortableEvidence:
    """D3: portable paths, correct supersession, external artifacts."""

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
