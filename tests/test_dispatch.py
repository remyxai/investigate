"""Dispatch tests: prompt protocol + hand parsing + end-to-end CLI gating."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from investigate import dispatch as D

GOOD_RETURN = """PHASE1: From retained evidence alone, the incumbent already meets the bar.
PHASE1 COMPLETE
PHASE2: Confirmed after running the suite — incumbent holds.
EVIDENCE: RECEIPTS/e6_d1.yaml; suite run 35 passed
EXECUTIONS: 2
COST_MINUTES: 0.4"""


class TestPromptProtocol:
    def test_hand_prompt_carries_phase1_gate_and_structured_return(self):
        p = D.build_hand_prompt("Q?", [{"name": "a", "description": "d"}], ["u"])
        assert "PHASE 1" in p and "before ANY execution" in p
        assert "PHASE1 COMPLETE" in p
        assert "fidelity 0" in p
        assert "EXECUTIONS:" in p and "COST_MINUTES:" in p

    def test_decide_prompt_includes_composition_and_inconclusive(self):
        p = D.build_decide_prompt("Q?", [{"kind": "internal-code", "ref": "r", "note": ""}])
        assert "COMPOSITION" in p or "composition" in p
        assert "inconclusive" in p
        assert "rejected_candidates" in p

    def test_challenge_prompt_targets_strongest(self):
        pr = {"question": "Q", "adversarial_baseline": {
            "name": "b", "description": "d", "why_strongest": "s",
            "rejected_candidates": []}}
        p = D.build_challenge_prompt(pr)
        assert "STRONGEST" in p and "composition" in p


class TestParseHand:
    def test_good_return_parses(self):
        r = D.parse_hand(GOOD_RETURN)
        assert r["parse_ok"]
        assert "incumbent already meets" in r["phase1"]
        assert r["executions"] == "2"
        assert r["cost_minutes"] == "0.4"

    def test_garbage_fails_gracefully(self):
        r = D.parse_hand("the agent just talked")
        assert not r["parse_ok"]


def run(argv):
    return subprocess.run(
        [sys.executable, "-m", "investigate.cli", *argv],
        capture_output=True, text=True)


def submit_bound(doc):
    """Submit a challenge carrying the binding of the design it reviewed."""
    binding = json.loads(run(["challenge", "--render-prompt"]).stdout
                         )["review_binding"]
    Path("ch.json").write_text(json.dumps({**doc, "_review_binding": binding}))
    return run(["challenge", "--submit", "ch.json"])


class TestCLIGates:
    """End-to-end: the CLI must refuse dispatch until the discipline holds."""

    @pytest.fixture
    def inv(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        run(["init", "Should we adopt the proposed architecture?"])
        yield tmp_path

    def _submit_prereg(self):
        doc = {
            "question": "Adopt?", "alternatives": [{"name": "X", "description": "p"}],
            "adversarial_baseline": {"name": "b", "description": "d",
                "why_strongest": "s",
                "rejected_candidates": [{"name": "w", "why_rejected": "r"}]},
            "critical_unknowns": ["u"],
            "experiment_ladder": [{"fidelity": 0, "description": "read",
                                   "est_cost": "min"}],
            "budget": {"max_acquisition_minutes": 10, "max_wall_hours": 1},
            "stopping_rule": {"outcomes": [
                {"label": "X wins", "decision": "adopt"},
                {"label": "inconclusive", "decision": "keep incumbent"}]}}
        Path("prereg.json").write_text(json.dumps(doc))
        assert run(["decide", "--submit", "prereg.json"]).returncode == 0

    def test_dispatch_refused_before_prereg(self, inv):
        r = run(["dispatch", "--arm", "A", "--dry-run"])
        assert r.returncode == 3 and "no pre-registration" in r.stderr

    def test_dispatch_refused_before_challenge(self, inv):
        self._submit_prereg()
        r = run(["dispatch", "--arm", "A", "--dry-run"])
        assert r.returncode == 3 and "not challenged" in r.stderr

    def test_dispatch_refused_when_overturned(self, inv):
        self._submit_prereg()
        assert submit_bound(
            {"verdict": "overturned", "reasoning": "stronger composite"}).returncode == 0
        r = run(["dispatch", "--arm", "A", "--dry-run"])
        assert r.returncode == 3 and "OVERTURNED" in r.stderr

    def test_close_refuses_on_draft(self, inv):
        self._submit_prereg()
        r = run(["close", "--outcome", "lets-do-more-research"])
        assert r.returncode == 3 and "not locked" in r.stderr

    def test_close_refuses_unregistered_outcome(self, inv):
        self._submit_prereg()
        assert submit_bound(
            {"verdict": "upheld", "reasoning": "checked"}).returncode == 0
        assert run(["decide", "--lock"]).returncode == 0
        r = run(["close", "--outcome", "lets-do-more-research"])
        assert r.returncode == 3 and "unregistered" in r.stderr

    def test_full_path_locks_and_dispatches_stub(self, inv):
        self._submit_prereg()
        assert submit_bound(
            {"verdict": "upheld", "reasoning": "checked",
             "composition_question": "c"}).returncode == 0
        assert run(["decide", "--lock"]).returncode == 0
        assert run(["arm", "A"]).returncode == 0
        # stub agent: echo a canned valid return from stdin? our runner passes
        # the prompt on stdin and cats it back — simulate via a tiny script
        stub = inv / "stub.sh"
        stub.write_text("#!/bin/bash\ncat >/dev/null; printf '%s\\n' '" +
                        GOOD_RETURN.replace("'", "'\\''") + "'\n")
        stub.chmod(0o755)
        env = dict(os.environ, EXPDESIGN_AGENT_CMD=str(stub))
        r = subprocess.run([sys.executable, "-m", "investigate.cli", "dispatch",
                            "--arm", "A"], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["parse_ok"] is True and out["arm"] == "A"
        # ledger carries the hand + self-reported cost
        led = json.loads(run(["ledger"]).stdout)
        kinds = [e["kind"] for e in led["entries"]]
        assert "agent_wall_seconds" in kinds and "acquisition_minutes" in kinds
