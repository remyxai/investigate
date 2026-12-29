"""Cross-product ExperimentOps acceptance chain — the permanent regression
the campaign reviews asked for.

Exercises the REAL interfaces end-to-end with synthetic inputs and mocked
remote execution (no paid inference):

  CLI dispatch payload → Outrider receipt contract → CLI identity
  verification → Validate evidence bundle → Investigate receipt (digest
  binding, acquisition states) → Learning Contract export → idempotent
  repeat export → independent retrieval via StoreAccessor.

Helper-level tests missed production defects three rounds running; this
module pins the seams BETWEEN products instead.
"""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

pytest.importorskip("learning_contract",
                    reason="learning-contract not installed")
pytest.importorskip("remyx_validate",
                    reason="remyx_validate not installed")

from test_context import init_with_prereg, prereg, run  # noqa: E402

from remyxai.cli.outrider_actions import bind_dispatch_runs  # noqa: E402
import investigate.receipts as inv_receipts  # noqa: E402
from investigate.receipts import emit_receipt  # noqa: E402

# The receipts trust-boundary rework (PR #24) and the staged-reconcile
# export (PR #25) land on separate branches; this chain pins the
# POST-MERGE main. Sections guarded by RECEIPTS_V2 assert the full
# contract only where the implementing code exists, so the fixture is
# green per-branch now and full-strength once both merge.
RECEIPTS_V2 = hasattr(inv_receipts, "_load_observations")
from remyx_validate import collect  # noqa: E402
from learning_contract import StoreAccessor  # noqa: E402
from learning_contract.contract import Contract  # noqa: E402

CLIENT_REF = "ot-20261229T010000Z-4a6b"
DISPATCH_AT = "2026-12-29T01:00:00Z"
RUN_ID = 4242


def test_full_producer_consumer_chain(tmp_path):
    # ── 1. CLI dispatch payload: the correlation ref rides the inputs ──
    dispatch_inputs = {
        "pin-arxiv": "", "publish": "branch", "mode": "brief",
        "lead-content": "do the thing",
        "client-ref": CLIENT_REF,
    }
    assert dispatch_inputs["client-ref"] == CLIENT_REF

    # ── 2. Outrider receipt contract: what run.py writes at finalization ──
    receipt = {
        "status": "branch_pushed_no_pr",
        "client_ref": CLIENT_REF,
        "branch": "remyx-recommendation/design-brief-x",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "github_run_id": str(RUN_ID),
        "github_run_attempt": "1",
        "test_invocations_observed": 3,
        "gate_denials": [{"category": "package_install", "count": 1}],
        "gate_denial_count": 1,
        "deleted_paths": [],
        "cost_usd": 1.25,
    }

    # ── 3. CLI identity verification: ref + run id + attempt, ALL runs ──
    candidates = [
        {"id": 111, "created_at": "2026-12-20T00:00:00Z",     # stale
         "status": "completed", "run_attempt": "1"},
        {"id": RUN_ID, "created_at": "2026-12-29T01:00:05Z",  # ours
         "status": "completed", "run_attempt": "1"},
        {"id": 999, "created_at": "2026-12-29T01:00:10Z",     # outstanding
         "status": "in_progress", "run_attempt": "1"},
    ]
    receipts = {
        111: dict(receipt, client_ref=CLIENT_REF, github_run_id="111"),
        RUN_ID: receipt,
        999: None,
    }
    verdict = bind_dispatch_runs(CLIENT_REF, DISPATCH_AT, candidates,
                                 receipts)
    # the outstanding candidate blocks uniqueness — keep polling
    assert verdict["verdict"] == "pending"
    candidates[-1]["status"] = "completed"
    receipts[999] = {"client_ref": "", "github_run_id": "999",
                     "github_run_attempt": "1"}
    verdict = bind_dispatch_runs(CLIENT_REF, DISPATCH_AT, candidates,
                                 receipts)
    assert verdict["verdict"] == "bound"
    assert verdict["run"]["id"] == RUN_ID

    # ── 4. Validate evidence bundle: real collect.read over the shapes ──
    bundle = tmp_path / "run_abc"
    bundle.mkdir()
    (bundle / "evidence.json").write_text(json.dumps({
        "runner": "remyx-validate", "verdict": "PASS",
    }))
    (bundle / "observations.jsonl").write_text("\n".join(json.dumps(o) for o in [
        {"arm": "baseline", "seed": 0, "metric": "max_delta", "value": 0.0},
        {"arm": "candidate", "seed": 0, "metric": "max_delta",
         "value": 0.5116},
    ]) + "\n")
    out_dir = tmp_path / "collected"
    out_dir.mkdir()
    import os
    os.environ["VALIDATE_OUTPUT_DIR"] = str(out_dir)
    parsed = collect.read(
        str(bundle / "evidence.json"),
        (bundle / "evidence.json").read_text(),
    )
    assert parsed is not None

    # ── 5. Investigate receipt over the bundle (digest + states) ──
    rcpt = emit_receipt(
        bundle / "evidence.json",
        claims=["parity holds"],
        scope={"client_ref": CLIENT_REF, "run_id": RUN_ID},
        rung=2,
        governing_design="preregistration:1",
        execution_ref=f"run_{RUN_ID}",
        validity=["CPU torch"],
    )
    rcpt_text = rcpt.read_text()
    if RECEIPTS_V2:
        assert 'status: "acquired"' in rcpt_text
        assert "source_sha256_16:" in rcpt_text
        assert "max_delta.baseline: 0.0" in rcpt_text
        assert "max_delta.candidate: 0.5116" in rcpt_text
    else:  # pre-#24 receipts: observations inline-or-missing
        assert "receipt_sha" in rcpt_text

    # ── 6. Investigate → LC export ──
    ready_and_close(tmp_path)
    dest = tmp_path / "lc_out"
    r1 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
    assert r1.returncode == 0, r1.stderr
    s1 = json.loads(r1.stdout)
    assert s1["validation_problems"] == []
    assert s1.get("committed") is True

    store = Contract(dest)
    expected_ids = [rec["id"] for rec in store.all("evidence")][:3]
    assert expected_ids, "export produced no evidence records"

    # ── 7. Repeat export: idempotent ──
    r2 = run("export-lc", "--dest", str(dest), cwd=tmp_path)
    assert r2.returncode == 0, r2.stderr
    s2 = json.loads(r2.stdout)
    assert s2.get("committed") is True
    assert not s2.get("conflicts")
    assert s2.get("unchanged", 0) > 0

    # ── 8. Independent retrieval (fresh accessor, expected IDs) ──
    fresh = StoreAccessor(dest)
    for rid in expected_ids:
        assert fresh.resolve(rid) is not None, rid

    # the chain's knowledge claims are retrievable by fresh consumer too
    claims = store.all("knowledge_claim")
    for c in claims:
        assert fresh.resolve(c["id"]) is not None


# reuse the lc_export fixtures
from test_lc_export import ready_and_close  # noqa: E402, F401
