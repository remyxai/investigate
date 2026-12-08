# Agent Economics — Decision Brief

**Question:** Can we cut the per-investigation cost of dispatched agent hands
by ≥50% without loss of decision reliability?

**Answer: Yes — 87–89% per hand, at identical 5/5 reliability.**
Model class is the lever; execution scope is nearly free.

## The experiment (pre-registered, challenged, locked)

4-cell replay on a ground-truthed stale-detection task (5 claims, GT
4×-independently-reproduced). All cells dispatched through the real
investigate mechanism with per-arm configs.

| Cell | Model | Scope | Cost | Wall | Board |
|---|---|---|---|---|---|
| current-sonnet (anchor) | capable | full | $1.16 | 423s | 5/5 |
| cheap-haiku | cheap | full | $0.13 | 130s | 5/5 |
| f0-readonly | capable | read-only | $1.01 | 463s | 5/5 |
| cheap-readonly | cheap | read-only | $0.13 | 84s | 5/5 |

**Zero false transfers in any cell.** Both cheap cells flagged the hidden
1&4 coupling pre-execution (phase-1). The cheapest cell was also the fastest.

## The decision

Adopt **cheap-model hands at count=1** as the default for reading-shaped
investigation work (stale-detection, code-path analysis, reuse decisions).
Reserve the capable model for execution-heavy phase-2 escalation (training
runs, benchmark sweeps). Expected saving per investigation: >90% of hand
cost (baseline investigation hands ran 540–642s each at capable-class rates).

## Limitations (stated, not buried)

- n=1 per cell, one substrate, one task class (stale-detection — exactly
  what fidelity-0 predicts reading resolves)
- Execution-heavy tasks (trainer sweeps, real training comparisons)
  remain untested and stay with capable+execution hands
- The capable-model anchor is high-variance on wall (>600s once, 423s once)
- Both "full-scope" hands had interpreters permission-denied without hurting
  reliability (every cell resolved at fidelity 0 — the scope axis may be
  untestable on reading-shaped questions)

## Elimination-with-evidence value

Any future claim that capable-class hands are *required* for code-path
stale-detection is now contradicted by measured 5/5 boards at $0.13.
This survives even if the savings number shifts with task class.

## Reproduction

The investigation is fully ledgered at ~/flagship_investigation/
(.investigate/ledger.db; `investigate verify` → ok). Evidence files are
sha-pinned via receipts. The sanitized GT substrate is at
substrate_clean/ (TASK.md commit 74a0d220).

Total investigation cost: ≈$4.30 (hands $2.43, challengers $0.74,
controls $0.15, one lost timeout attempt ≈$1). 72 wall-minutes.
