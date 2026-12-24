#!/usr/bin/env python3
"""Two-investigation knowledge-reuse example with real measurements.

Run from the repository root:
    pip install -e ".[lc]"
    python3 examples/knowledge-reuse/make_example.py [/tmp/knowledge_reuse_demo]

Investigation A measures set vs list membership lookup performance at
n=10,000. Investigation B discovers A's finding through the registry,
applies it, then runs a targeted experiment at n=10 to test where A's
scope ends.

Each benchmark executes once through `investigate run`. Observations
are derived from that execution's actual output.

No LLM calls, no network, no credentials.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

DEST = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/knowledge_reuse_demo")
ROOT = Path(__file__).resolve().parent.parent.parent

# Benchmark script template — writes JSON results to a file so the
# caller reads from the same execution that `investigate run` recorded.
BENCH_TEMPLATE = """\
import json, timeit, random, sys, pathlib
n = {n}
iters = {iters}
rng = random.Random(42)
data = rng.sample(range(n * 10), n)
data_list, data_set = list(data), set(data)
absent_key = -1
list_t = timeit.timeit(lambda: absent_key in data_list, number=iters)
set_t = timeit.timeit(lambda: absent_key in data_set, number=iters)
list_ns = (list_t / iters) * 1e9
set_ns = (set_t / iters) * 1e9
speedup = list_ns / set_ns if set_ns > 0 else float("inf")
result = {{"list_ns": round(list_ns, 1), "set_ns": round(set_ns, 1),
           "speedup": round(speedup, 2), "n": n, "iterations": iters,
           "python": f"{{sys.version_info.major}}.{{sys.version_info.minor}}"}}
pathlib.Path("{results_file}").write_text(json.dumps(result))
print(json.dumps(result))
"""


def cli(*argv, cwd):
    """Run an investigate CLI command; raise on failure."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    r = subprocess.run(
        [sys.executable, "-m", "investigate.cli", *argv],
        cwd=str(cwd), capture_output=True, text=True, env=env,
    )
    if r.returncode != 0:
        raise SystemExit(
            f"investigate {' '.join(argv)} (cwd={cwd}) failed:\n{r.stderr[:500]}"
        )
    return r.stdout


def run_benchmark(inv_dir, script_name, n, iters):
    """Write a benchmark script, execute it via `investigate run`, and
    read the measurements from the results file that execution wrote."""
    results_file = inv_dir / f"{Path(script_name).stem}_results.json"
    script = BENCH_TEMPLATE.format(n=n, iters=iters,
                                   results_file=str(results_file))
    script_path = inv_dir / script_name
    script_path.write_text(script)

    r = cli("run", "--rung", "1", "--timeout", "30",
            sys.executable, str(script_path), cwd=inv_dir)
    run_out = json.loads(r)
    assert run_out.get("returncode") == 0, \
        f"Benchmark failed with exit code {run_out.get('returncode')}"

    # Read the measurements from the file the benchmark wrote
    assert results_file.exists(), \
        f"Benchmark did not write results to {results_file}"
    measurements = json.loads(results_file.read_text())
    return run_out["entry"], measurements


# ═══════════════════════════════════════════════════════════════════════
# Pre-registration shared shape
# ═══════════════════════════════════════════════════════════════════════

def make_prereg(question, alternatives, baseline, unknowns):
    return {
        "question": question,
        "alternatives": alternatives,
        "adversarial_baseline": baseline,
        "critical_unknowns": unknowns,
        "experiment_ladder": [
            {"fidelity": 0, "description": "analytical reading", "est_cost": "2m"},
            {"fidelity": 1, "description": "timeit measurement", "est_cost": "5m"},
        ],
        "budget": {"max_acquisition_minutes": 15, "max_wall_hours": 1},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "use the faster approach"},
            {"label": "reject", "decision": "keep the incumbent"},
            {"label": "inconclusive", "decision": "measure at higher fidelity"},
        ]},
    }


def init_locked(cwd, question, prereg):
    """Initialize, pre-register, challenge, and lock."""
    cli("init", question, cwd=cwd)
    (cwd / "prereg.json").write_text(json.dumps(prereg, indent=2))
    cli("decide", "--submit", "prereg.json", cwd=cwd)
    binding = json.loads(
        cli("challenge", "--render-prompt", cwd=cwd)
    )["review_binding"]
    (cwd / "challenge.json").write_text(json.dumps({
        "verdict": "upheld",
        "reasoning": "the incumbent is the strongest simpler alternative",
        "_review_binding": binding,
    }))
    cli("challenge", "--submit", "challenge.json", cwd=cwd)
    cli("decide", "--lock", cwd=cwd)


# ═══════════════════════════════════════════════════════════════════════
# Investigation A: Set vs list membership lookup at n=10,000
# ═══════════════════════════════════════════════════════════════════════

QUESTION_A = ("Is set membership lookup faster than list membership lookup "
              "for absent-key queries at n=10,000?")

PREREG_A = make_prereg(
    question=QUESTION_A,
    alternatives=[
        {"name": "set lookup", "description": "test membership with `in` on a set"},
        {"name": "list lookup", "description": "linear scan with `in` on a list"},
    ],
    baseline={
        "name": "list lookup (incumbent)",
        "description": "the simplest, most common approach",
        "why_strongest": "no conversion overhead; faster if lookups are rare",
        "rejected_candidates": [
            {"name": "dict lookup", "why_rejected": "same O(1) as set, adds unused values"}
        ],
    },
    unknowns=["absolute cost at different n", "cache effects at large n"],
)


def run_investigation_a(inv_dir, export_dir):
    """Run Investigation A: measure set vs list lookup, export to LC."""
    print(f"=== Investigation A: {QUESTION_A}")
    inv_dir.mkdir(parents=True, exist_ok=True)
    init_locked(inv_dir, QUESTION_A, PREREG_A)

    # Execute the benchmark once through investigate run
    entry, m = run_benchmark(inv_dir, "measure_lookup.py", n=10_000, iters=5000)
    list_ns, set_ns, speedup = m["list_ns"], m["set_ns"], m["speedup"]
    pyver = m["python"]
    print(f"  List: {list_ns:.0f} ns/lookup, Set: {set_ns:.0f} ns/lookup, "
          f"Speedup: {speedup:.1f}x (Python {pyver})")

    # Record observations from the execution's measurements
    r = cli("observe", f"{list_ns}",
            "--property", "list_membership_lookup_ns",
            "--conditions", f"n={m['n']}, absent key, CPython {pyver}, {m['iterations']} iterations",
            "--instrument", "timeit",
            "--scope", f"integer keys, n={m['n']}, this machine",
            "--intervention-ref", f"direct_execution:{entry}",
            cwd=inv_dir)
    obs_list = json.loads(r)

    r = cli("observe", f"{set_ns}",
            "--property", "set_membership_lookup_ns",
            "--conditions", f"n={m['n']}, absent key, CPython {pyver}, {m['iterations']} iterations",
            "--instrument", "timeit",
            "--scope", f"integer keys, n={m['n']}, this machine",
            "--intervention-ref", f"direct_execution:{entry}",
            cwd=inv_dir)
    obs_set = json.loads(r)

    # Record a scoped knowledge claim citing both observations
    cli("claim",
        f"Set membership lookup is {speedup:.0f}x faster than list membership "
        f"lookup at n={m['n']:,} ({set_ns:.0f} ns vs {list_ns:.0f} ns per absent-key query)",
        "--type", "scoped_finding",
        "--category", "empirical",
        "--sources", f"observation:{obs_list['entry']}",
        "--sources", f"observation:{obs_set['entry']}",
        "--scope", f"integer keys, n={m['n']}, absent-key query, CPython {pyver}, this machine",
        "--claim-scope", "set vs list membership lookup performance at large n",
        "--applicability", f"membership queries on pre-built collections of comparable size (n>={m['n']}) with hashable keys",
        "--exclusions", "small n where per-query cost is comparable; does not include collection construction cost",
        cwd=inv_dir)

    # Close and export
    cli("close", "--outcome", "adopt",
        "--rationale", f"set membership lookup is {speedup:.0f}x faster at n={m['n']:,}; "
                       f"adopt set for repeated membership queries at this scale",
        cwd=inv_dir)

    r = cli("export-lc", "--dest", str(export_dir), cwd=inv_dir)
    summary = json.loads(r)
    assert summary["validation_problems"] == [], \
        f"A's export has problems: {summary['validation_problems']}"

    print(f"  Exported to {export_dir}")
    print(f"  Records: {summary['record_counts']}")
    return summary


# ═══════════════════════════════════════════════════════════════════════
# Investigation B: Does A's finding hold at small n?
# ═══════════════════════════════════════════════════════════════════════

QUESTION_B = ("Does set membership lookup remain faster than list membership "
              "lookup for absent-key queries at n=10?")

PREREG_B = {
    "question": QUESTION_B,
    "alternatives": [
        {"name": "set lookup at small n", "description": "test membership with `in` on a set"},
        {"name": "list lookup at small n", "description": "linear scan with `in` on a list"},
    ],
    "adversarial_baseline": {
        "name": "list lookup at small n (incumbent)",
        "description": "O(n) scan is cheap when n is small",
        "why_strongest": "at n=10, linear scan may be as fast as hash lookup "
                         "due to CPU cache and constant factors",
        "rejected_candidates": [
            {"name": "sorted list + bisect",
             "why_rejected": "adds complexity for marginal gain at n=10"}
        ],
    },
    "critical_unknowns": ["whether the large-n set advantage persists at n=10"],
    "experiment_ladder": [
        {"fidelity": 0, "description": "analytical reading", "est_cost": "2m"},
        {"fidelity": 1, "description": "timeit measurement", "est_cost": "5m"},
    ],
    "budget": {"max_acquisition_minutes": 15, "max_wall_hours": 1},
    "stopping_rule": {"outcomes": [
        {"label": "adopt", "decision": "use set lookup even at small n "
                                       "(speedup > 2x)"},
        {"label": "reject", "decision": "use list lookup at small n "
                                        "(speedup <= 2x — advantage negligible)"},
        {"label": "inconclusive", "decision": "measure at higher fidelity"},
    ]},
}


def run_investigation_b(inv_dir, export_dir, lc_a_dir):
    """Run Investigation B: discover A's finding, apply it, then measure at small n."""
    from learning_contract.contract import Contract

    print(f"\n=== Investigation B: {QUESTION_B}")
    inv_dir.mkdir(parents=True, exist_ok=True)

    # --- Step 1: Discover A's knowledge via the registry BEFORE locking ---
    print("  Discovering prior knowledge from Investigation A...")
    # We query the registry before even initializing B, so discovery
    # genuinely informs the experimental design.
    r = cli("registry", "--scan-dir", str(lc_a_dir.parent),
            "--query", "set list membership lookup performance", cwd=inv_dir)
    registry_result = json.loads(r)
    results = registry_result.get("results", [])
    assert results, "Registry should find A's investigation"
    print(f"  Registry found {len(results)} relevant investigation(s)")

    # Select the claim from registry results (not from manually loading the store)
    discovered_claims = results[0].get("claims", [])
    assert discovered_claims, "Registry result should contain at least one claim"
    discovered = discovered_claims[0]
    lc_claim_id = discovered["id"]
    lc_claim_ver = str(discovered["version"])
    print(f"  Discovered: {discovered['statement'][:80]}...")
    print(f"  Scope: {discovered.get('established_scope', 'unspecified')}")
    print(f"  Excludes: {discovered.get('exclusion_conditions', 'unspecified')}")

    # --- Step 2: Initialize and lock B, informed by discovery ---
    init_locked(inv_dir, QUESTION_B, PREREG_B)

    # --- Step 3: Record the decision to apply prior knowledge ---
    r = cli("decide-apply",
            "Assess whether A's large-n set-lookup finding applies at n=10",
            cwd=inv_dir)
    decision_id = json.loads(r)["id"]

    # --- Step 4: Apply A's claim with assessed applicability ---
    r = cli("apply",
            "--claim", f"{lc_claim_id}:{lc_claim_ver}",
            "--decision", decision_id,
            "--applicability", "uncertain",
            "--rationale", "A established set advantage at n=10,000 for membership "
                           "lookup; A's exclusions note small n is untested — "
                           "targeted measurement needed at this scale",
            "--influenced", "focused B on the small-n boundary rather than "
                            "re-measuring at large n",
            "--revalidation", "on different Python version or key types",
            cwd=inv_dir)
    app_out = json.loads(r)
    assert app_out["cross_investigation"] is True
    print(f"  Applied A's claim (cross-investigation: true, applicability: uncertain)")

    # --- Step 5: Run B's targeted experiment at small n ---
    entry, m = run_benchmark(inv_dir, "measure_small_n.py", n=10, iters=50_000)
    list_ns, set_ns, speedup = m["list_ns"], m["set_ns"], m["speedup"]
    pyver = m["python"]
    print(f"  List: {list_ns:.0f} ns/lookup, Set: {set_ns:.0f} ns/lookup, "
          f"Speedup: {speedup:.2f}x (Python {pyver})")

    # Record observations from the execution's measurements
    r = cli("observe", f"{list_ns}",
            "--property", "list_membership_lookup_ns",
            "--conditions", f"n={m['n']}, absent key, CPython {pyver}, {m['iterations']} iterations",
            "--instrument", "timeit",
            "--scope", f"integer keys, n={m['n']}, this machine",
            "--intervention-ref", f"direct_execution:{entry}",
            cwd=inv_dir)
    obs_list = json.loads(r)

    r = cli("observe", f"{set_ns}",
            "--property", "set_membership_lookup_ns",
            "--conditions", f"n={m['n']}, absent key, CPython {pyver}, {m['iterations']} iterations",
            "--instrument", "timeit",
            "--scope", f"integer keys, n={m['n']}, this machine",
            "--intervention-ref", f"direct_execution:{entry}",
            cwd=inv_dir)
    obs_set = json.loads(r)

    # Record complementary finding
    if speedup > 2:
        finding = (f"Set membership lookup is still {speedup:.1f}x faster than list "
                   f"at n={m['n']}, but the absolute difference is small "
                   f"({list_ns:.0f} vs {set_ns:.0f} ns per query)")
        outcome_label = "adopt"
        outcome_rationale = (f"set advantage persists at n={m['n']} but absolute "
                             f"savings are small ({list_ns - set_ns:.0f} ns)")
    else:
        finding = (f"At n={m['n']}, set and list membership lookup performance is "
                   f"comparable ({speedup:.2f}x, {list_ns:.0f} vs {set_ns:.0f} ns); "
                   f"A's large-n finding does not transfer to this scale")
        outcome_label = "reject"
        outcome_rationale = (f"set advantage negligible at n={m['n']}; "
                             f"A's finding is scale-dependent as its exclusions indicated")

    cli("claim", finding,
        "--type", "scoped_finding",
        "--category", "empirical",
        "--sources", f"observation:{obs_list['entry']}",
        "--sources", f"observation:{obs_set['entry']}",
        "--scope", f"integer keys, n={m['n']}, absent-key query, CPython {pyver}, this machine",
        "--claim-scope", "set vs list membership lookup performance at small n",
        "--applicability", f"membership queries on pre-built collections of size n<={m['n']} with hashable integer keys",
        "--exclusions", "larger n where A's finding applies; does not include collection construction cost",
        cwd=inv_dir)

    # Close
    cli("close", "--outcome", outcome_label,
        "--rationale", outcome_rationale,
        cwd=inv_dir)

    # Export with A's bundle for cross-reference resolution
    r = cli("export-lc", "--dest", str(export_dir),
            "--include-bundle", str(lc_a_dir), cwd=inv_dir)
    summary = json.loads(r)
    assert summary["validation_problems"] == [], \
        f"B's export has problems: {summary['validation_problems']}"
    assert summary.get("imported_external_records", 0) > 0, \
        "B should import A's records"

    # Verify both claims survive in the combined store
    store_b = Contract(export_dir)
    all_claims = store_b.all("knowledge_claim")
    assert len(all_claims) >= 2, \
        f"Combined store should have claims from both A and B, got {len(all_claims)}"
    apps = store_b.all("knowledge_application")
    assert len(apps) >= 1, "B should have recorded a knowledge application"
    assert apps[0]["knowledge_claim_id"] == lc_claim_id
    problems = store_b.validate()
    assert problems == [], f"Combined store integrity: {problems}"

    print(f"  Exported to {export_dir}")
    print(f"  Records: {summary['record_counts']}")
    print(f"  Imported from A: {summary['imported_external_records']} records")
    print(f"  Combined store claims: {len(all_claims)}, applications: {len(apps)}")
    print(f"  Referential integrity: {'OK' if not problems else problems}")
    return summary


# ═══════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════

def main() -> int:
    if DEST.exists():
        raise SystemExit(f"Refusing to overwrite existing {DEST}")

    try:
        from learning_contract.contract import Contract  # noqa: F401
    except ImportError:
        raise SystemExit(
            "learning-contract is required: pip install investigate-cli[lc]"
        )

    DEST.mkdir(parents=True)
    inv_a = DEST / "inv_a"
    inv_b = DEST / "inv_b"
    lc_a = DEST / "lc_a"
    lc_b = DEST / "lc_b"

    run_investigation_a(inv_a, lc_a)
    run_investigation_b(inv_b, lc_b, lc_a)

    for name, inv in [("A", inv_a), ("B", inv_b)]:
        cli("context", "--format", "markdown",
            "--out", f"HANDOFF_{name}.md", cwd=inv)

    print(f"\n=== Done")
    print(f"Output: {DEST}")
    print(f"  inv_a/  — Investigation A: set vs list at n=10,000 (real measurements)")
    print(f"  inv_b/  — Investigation B: set vs list at n=10 (informed by A)")
    print(f"  lc_a/   — A's Learning Contract export")
    print(f"  lc_b/   — B's combined export (includes A's records)")
    print(f"\nTo explore:")
    print(f"  cd {inv_a} && investigate context")
    print(f"  cd {inv_b} && investigate context")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
