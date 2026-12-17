"""Validator edge cases found in live agent passes (PR #12 verification)."""
from investigate.prereg import PreregError, validate_prereg


def _base_design() -> dict:
    return {
        "question": "q",
        "alternatives": [{"name": "a", "description": "d"}],
        "adversarial_baseline": {
            "name": "b", "description": "d", "why_strongest": "s",
            "rejected_candidates": [{"name": "r", "why_rejected": "w"}]},
        "critical_unknowns": ["u"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read dashboards", "est_cost": 0}],
        "budget": {"max_acquisition_minutes": 30, "max_wall_hours": 2},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "do it"},
            {"label": "inconclusive", "decision": "re-scope"}]},
    }


def test_est_cost_zero_is_present_not_missing():
    validate_prereg(_base_design())  # numeric 0 is a real estimate for an F0 rung


def test_est_cost_absent_still_refused():
    design = _base_design()
    del design["experiment_ladder"][0]["est_cost"]
    try:
        validate_prereg(design)
        raise AssertionError("expected PreregError")
    except PreregError as e:
        assert "needs est_cost" in e.args[0]
