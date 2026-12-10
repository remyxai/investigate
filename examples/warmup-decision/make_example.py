#!/usr/bin/env python3
"""Regenerate the example investigation deterministically through the CLI.

Run from the repository root:
    python3 examples/warmup-decision/make_example.py /tmp/warmup_example

Produces a complete investigation (prereg -> bound challenge -> lock ->
evidence -> presentation -> close), exports the portable bundle, and prints
the import command. The committed bundle/HANDOFF were generated this way.
"""
import json
import subprocess
import sys
from pathlib import Path

DEST = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/warmup_example")
ROOT = Path(__file__).resolve().parent.parent.parent


def cli(*argv, cwd):
    r = subprocess.run([sys.executable, "-m", "investigate.cli", *argv],
                       cwd=str(cwd), capture_output=True, text=True,
                       env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin",
                            "HOME": "/tmp", "LC_ALL": "C"})
    if r.returncode != 0:
        raise SystemExit(f"{argv} failed: {r.stderr[:300]}")
    return r.stdout


QUESTION = ("Does momentum beta-ramp warmup improve contaminated direction "
            "recovery over fixed beta=0.95?")

PREREG = {
    "question": QUESTION,
    "alternatives": [
        {"name": "beta-ramp warmup", "description": "ramp beta 0.50 to 0.95"},
        {"name": "fixed beta 0.95", "description": "incumbent"},
    ],
    "adversarial_baseline": {
        "name": "fixed beta 0.95, parity-matched, paired draws",
        "description": "the incumbent exactly as specified",
        "why_strongest": "any warmup benefit must survive a properly "
                         "configured, parity-matched incumbent",
        "rejected_candidates": [
            {"name": "fixed beta 0.99", "why_rejected": "not the specified incumbent"}],
    },
    "critical_unknowns": ["contamination-type dependence", "horizon sensitivity"],
    "experiment_ladder": [
        {"fidelity": 0, "description": "momentum dynamics reading", "est_cost": "5m"},
        {"fidelity": 1, "description": "deterministic direction-recovery probe",
         "est_cost": "10m"},
        {"fidelity": 2, "description": "training comparison", "est_cost": "8h"},
    ],
    "budget": {"max_acquisition_minutes": 60, "max_wall_hours": 4},
    "stopping_rule": {"outcomes": [
        {"label": "adopt", "decision": "enable warmup by default"},
        {"label": "adopt-conditional",
         "decision": "enable only where it wins"},
        {"label": "reject", "decision": "keep fixed beta"},
        {"label": "inconclusive",
         "decision": "keep fixed beta; revisit after higher-fidelity measurement"},
    ]},
}

EVIDENCE = {
    "probe": "beta-warmup direction recovery (synthetic, deterministic)",
    "config": {"T": 600, "Tw": 300, "draws": 100, "fixed_beta": 0.95,
               "pairing": "paired"},
    "median_deltas_warmup_minus_fixed": {
        "iid_sparse": -0.0054, "iid_cauchy": 0.00325, "persistent": -0.00093},
}

PRESENTATION = {
    "discoveries": [{
        "title": "Warmup is near-neutral; no case for a default change",
        "kind": "factual_finding",
        "finding": "Paired parity-matched medians (warmup minus fixed): "
                   "iid_sparse -0.0054, iid_cauchy +0.00325, persistent -0.00093. "
                   "No cell shows a consequential benefit.",
        "implication": "Keep fixed beta=0.95; revisit only with "
                       "production-horizon measurements.",
        "sources": ["evidence:warmup_probe.json"],
    }],
    "challenges": [{
        "title": "Incumbent parity", "kind": "design_decision",
        "finding": "The incumbent must run exactly as specified "
                   "(beta=0.95, matched horizon, paired draws).",
        "resolution": "Adopted as the adversarial baseline in the locked design.",
        "ref": "challenge:1",
        "sources": ["preregistration:1", "challenge:1"],
    }],
    "reused_knowledge": [],
    "decision_summary": {
        "headline": "No case for a default change",
        "one_liner": "Warmup is near-neutral across contamination cells.",
        "recommendation": "Keep fixed beta=0.95.",
        "carried_forward": "Verify comparator parity before reading comparisons.",
    },
}


def main() -> int:
    if DEST.exists():
        raise SystemExit(f"refusing existing {DEST}")
    DEST.mkdir(parents=True)
    cli("init", QUESTION, cwd=DEST)
    (DEST / "prereg.json").write_text(json.dumps(PREREG, indent=2))
    cli("decide", "--submit", "prereg.json", cwd=DEST)
    binding = json.loads(cli("challenge", "--render-prompt", cwd=DEST)
                         )["review_binding"]
    (DEST / "challenge.json").write_text(json.dumps({
        "verdict": "upheld",
        "reasoning": "the specified incumbent, parity-matched, is the "
                     "strongest simpler alternative",
        "strongest_alternative": "fixed beta 0.95, parity-matched",
        "composition_question": "tuned fixed beta is out of scope; the "
                                "incumbent must be the specified 0.95",
        "_review_binding": binding}))
    cli("challenge", "--submit", "challenge.json", cwd=DEST)
    cli("decide", "--lock", cwd=DEST)
    (DEST / "warmup_probe.json").write_text(json.dumps(EVIDENCE, indent=2))
    cli("ingest", "warmup_probe.json", "--type", "probe",
        "--provenance", "direct", cwd=DEST)
    (DEST / "presentation.json").write_text(json.dumps(PRESENTATION, indent=2))
    cli("present", "--file", "presentation.json", cwd=DEST)
    cli("close", "--outcome", "reject",
        "--rationale", "paired parity-matched medians are near-zero in every "
                       "cell; no case for changing the default",
        "--limitations", "probe fidelity only; production-horizon behavior "
                         "unmeasured", cwd=DEST)
    cli("export", cwd=DEST)
    cli("context", "--format", "markdown", "--out", "HANDOFF.md", cwd=DEST)
    print(json.dumps({
        "generated": str(DEST),
        "import_command": f"cd <empty-dir> && python3 -m investigate.cli "
                          f"import {DEST}/investigation_bundle.json",
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
