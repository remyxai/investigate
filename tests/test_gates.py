"""Gate tests: the discipline layer must refuse what it claims to refuse."""
from __future__ import annotations

import json

from investigate import prereg as P

VALID = {
    "question": "Adopt X or keep Y?",
    "alternatives": [{"name": "X", "description": "proposed"},
                     {"name": "Y", "description": "incumbent, tuned"}],
    "adversarial_baseline": {
        "name": "Y-tuned + fresh reviewer",
        "description": "incumbent with matched information access",
        "why_strongest": "composes pieces already present; exists in no paper",
        "rejected_candidates": [
            {"name": "bare Y", "why_rejected": "caricature; not its tuned form"}],
    },
    "critical_unknowns": ["delta under matched cohort"],
    "experiment_ladder": [
        {"fidelity": 0, "description": "read code/tests", "est_cost": "minutes"},
        {"fidelity": 2, "description": "paired pilot", "est_cost": "~1h"}],
    "budget": {"max_acquisition_minutes": 60, "max_wall_hours": 4},
    "stopping_rule": {"outcomes": [
        {"label": "X wins", "decision": "adopt X"},
        {"label": "inconclusive", "decision": "keep Y; revisit in Q1"}]},
}

UPHELD = {"verdict": "upheld", "reasoning": "checked compositions; none stronger"}


def _mutate(remove=None, **overrides):
    doc = json.loads(json.dumps(VALID))
    for k in (remove or []):
        doc.pop(k, None)
    doc.update(overrides)
    return doc


class TestPreregValidation:
    def test_valid_passes(self):
        P.validate_prereg(VALID)

    def test_missing_each_top_field(self):
        for k in ("question", "adversarial_baseline", "budget", "stopping_rule"):
            try:
                P.validate_prereg(_mutate(remove=[k]))
            except P.PreregError as e:
                assert f"'{k}'" in str(e) or k in str(e)
            else:
                raise AssertionError(f"{k} removal not caught")

    def test_no_rejected_candidates_rejected(self):
        doc = _mutate()
        doc["adversarial_baseline"]["rejected_candidates"] = []
        try:
            P.validate_prereg(doc)
        except P.PreregError as e:
            assert "rejected_candidates" in str(e)
        else:
            raise AssertionError("empty rejected_candidates not caught")

    def test_inconclusive_row_required(self):
        doc = _mutate()
        doc["stopping_rule"]["outcomes"] = [{"label": "X wins", "decision": "adopt"}]
        try:
            P.validate_prereg(doc)
        except P.PreregError as e:
            assert "inconclusive" in str(e)
        else:
            raise AssertionError("missing inconclusive row not caught")

    def test_ladder_must_start_low_and_have_costs(self):
        doc = _mutate()
        doc["experiment_ladder"] = [
            {"fidelity": 3, "description": "full run"}]
        try:
            P.validate_prereg(doc)
        except P.PreregError as e:
            assert "est_cost" in str(e)
        else:
            raise AssertionError("costless ladder step not caught")


class TestLockGate:
    def test_no_prereg_refused(self):
        r = P.lock_check(None, None, None)
        assert r and "no pre-registration" in r

    def test_unchallenged_refused(self):
        r = P.lock_check(VALID, None, "draft")
        assert r and "not challenged" in r

    def test_overturned_refused(self):
        ch = {"verdict": "overturned", "reasoning": "stronger composite exists"}
        r = P.lock_check(VALID, ch, "draft")
        assert r and "OVERTURNED" in r

    def test_upheld_unlocked_refused(self):
        r = P.lock_check(VALID, UPHELD, "draft")
        assert r and "not locked" in r

    def test_upheld_locked_cleared(self):
        assert P.lock_check(VALID, UPHELD, "locked") is None

    def test_invalid_challenge_refused(self):
        r = P.lock_check(VALID, {"verdict": "maybe"}, "draft")
        assert r and "challenge invalid" in r


class TestOverrideProvenance:
    def test_human_baseline_override_via_human_challenge(self):
        # A human may replace the baseline directly: their challenge IS the
        # challenge; provenance records who decided. Still one uniform rule:
        # nothing locks without an upheld challenge.
        ch = {"verdict": "upheld", "reasoning": "human-selected",
              "_provenance": {"actor": "human"}}
        try:
            P.validate_challenge(ch)
        except P.PreregError:
            raise AssertionError("human-filed challenge rejected")
        assert P.lock_check(VALID, ch, "locked") is None

    def test_manual_runner_pinning_validated(self):
        doc = json.loads(json.dumps(VALID))
        doc["runner"] = {"command": ["python3", "acquire.py", "--seeds", "0"],
                         "cohort": "sst2[0:4000]@seed13", "notes": "pinned by human"}
        P.validate_prereg(doc)  # accepted
        doc["runner"] = {"cohort": "x"}  # command missing
        try:
            P.validate_prereg(doc)
        except P.PreregError as e:
            assert "runner" in str(e)
        else:
            raise AssertionError("runner without command not caught")


import subprocess as _sp
import sys as _sys
def run(argv):
    return _sp.run([_sys.executable, "-m", "investigate.cli", *argv],
                   capture_output=True, text=True)


class TestDogfood2Fixes:
    def test_timeout_recorded_not_lost(self):
        from investigate import dispatch as D
        import subprocess
        # a command that times out instantly with timeout=1
        text, wall = D.run_agent("x", cwd=__import__("pathlib").Path("/tmp"),
                                 timeout=1)
        assert text.startswith(("__AGENT_TIMEOUT__", "__AGENT_ERROR__"))

    def test_budget_gate_refuses_at_ceiling(self, tmp_path, monkeypatch):
        import json as j
        from investigate.ledger import Ledger
        monkeypatch.chdir(tmp_path)
        run(["init", "Q?"])
        doc = {"question": "Q?", "alternatives": [{"name": "X", "description": "p"}],
            "adversarial_baseline": {"name": "b", "description": "d",
                "why_strongest": "s",
                "rejected_candidates": [{"name": "w", "why_rejected": "r"}]},
            "critical_unknowns": ["u"],
            "experiment_ladder": [{"fidelity": 0, "description": "read", "est_cost": "m"}],
            "budget": {"max_acquisition_minutes": 10, "max_wall_hours": 1},
            "stopping_rule": {"outcomes": [
                {"label": "X wins", "decision": "a"},
                {"label": "inconclusive", "decision": "b"}]}}
        (tmp_path / "p.json").write_text(j.dumps(doc))
        run(["decide", "--submit", "p.json"])
        binding = j.loads(run(["challenge", "--render-prompt"]).stdout
                          )["review_binding"]
        (tmp_path / "c.json").write_text(j.dumps(
            {"verdict": "upheld", "reasoning": "r",
             "_review_binding": binding}))
        run(["challenge", "--submit", "c.json"])
        run(["decide", "--lock"])
        run(["arm", "A"])
        led = Ledger(tmp_path / ".investigate")
        led.entry_add("acquisition_minutes", 10.0)  # at the ceiling
        r = run(["dispatch", "--arm", "A", "--dry-run"])
        assert r.returncode == 3 and "budget exhausted" in r.stderr


class TestHardening:
    def test_run_records_provenance(self, tmp_path, monkeypatch):
        import subprocess as sp, sys as _s
        monkeypatch.chdir(tmp_path)
        run(["init", "Q?"])
        r = sp.run([_s.executable, "-m", "investigate.cli", "run",
                    "echo", "hello", "--actor", "human"],
                   capture_output=True, text=True)
        assert r.returncode == 0
        out = json.loads(r.stdout)
        assert out["record_type"] == "direct_execution"
        assert out["actor"] == "human"
        led = json.loads(run(["ledger"]).stdout)
        assert any(e["kind"] == "direct_execution" for e in led["entries"])

    def test_receipt_persists_to_ledger(self, tmp_path, monkeypatch):
        import subprocess as sp, sys as _s
        monkeypatch.chdir(tmp_path)
        run(["init", "Q?"])
        ev = tmp_path / "ev.json"
        ev.write_text(json.dumps({"observations": [
            {"seed": 0, "dev_accuracy": 0.9, "train_seconds": 1.0}]}))
        r = sp.run([_s.executable, "-m", "investigate.cli", "receipt",
                    str(ev), "--claim", "c1",
                    "--scope", json.dumps({"method": "x"})],
                   capture_output=True, text=True)
        assert r.returncode == 0
        out = json.loads(r.stdout)
        assert "ledger_entry" in out
        led = json.loads(run(["ledger"]).stdout)
        assert any(e["kind"] == "receipt" for e in led["entries"])

    def test_hand_prompt_carries_sizing_note(self):
        from investigate.dispatch import build_hand_prompt
        p = build_hand_prompt("Q?", [{"name": "a", "description": "d"}], ["u"])
        assert "SIZING" in p and "right-sized" in p
