# PFN learnability probe — recreation

Recreated 2026-12-16 from the configs recorded in the REMYX-411 probe
recovery comment. The original probe artifacts live on another machine;
only the recorded configurations survived, so these scripts rebuild the
probe from them. Results here are the recreation's own numbers — same
protocol and seeds, not the original run's output.

## What it recreates

| Script | Recreates | Config (recorded) |
| --- | --- | --- |
| `generate_scenarios.py` | 120 synthetic scenarios across 8 phenomena; 350 known-fit + 50 held-out known + 120 novel (6 unseen phenomena) | seeds 42 / 123 / 99 per phase; 11 structured features + 16-dim noisy embedding (noise 0.8) |
| `eval_novelty.py` | novelty-routing boundary | IsolationForest `contamination=0.25, random_state=42` vs OneClassSVM `nu=0.25`; AUC / accuracy / novel-caught / known-false-flagged |
| `eval_tabpfn.py` | TabPFN cloud accuracy + few-shot curve | `tabpfn-client`, 5-fold stratified CV, structured vs structured+embedding; needs `TABPFN_TOKEN` |

## Deviations from the original

- The original scenario generator was not recovered verbatim; phenomenon
  distributions here follow the recorded feature list and seeds, so the
  numeric results differ from the original probe's. The recreation has one
  calibrated free parameter (`SIGNAL`, the embedding signal-to-noise) plus
  one structural choice: novel phenomena arrive under-designed (no ladder,
  low confidence, no challenge history), modeling how genuinely new question
  types actually show up.
- Recreation results (2026-12-16): IsolationForest AUC 0.83, novel caught
  83.3% (recorded: AUC 0.925, 83.3% caught); known false-flagged 32% vs the
  recorded 6% — the recreated known-set distributions are broader than the
  original's, so the contamination-0.25 boundary flags more of them.
  OneClassSVM near-chance, matching the recorded finding.
- Original `model_comparison.json` (6-model grid) is not recreated; the
  GradientBoosting comparator covers the record's decision-relevant baseline
  (recreation GB: 83.3%±4.6 structured, 86.7%±6.7 with embeddings).
- TabPFN numbers require `TABPFN_TOKEN` + `tabpfn-client` and are not part
  of this recreation's default run.

## Usage

```bash
pip install scikit-learn                # both evals need it
python eval_novelty.py                  # writes findings JSON to ./out/
TABPFN_TOKEN=... pip install tabpfn-client
TABPFN_TOKEN=... python eval_tabpfn.py  # skips cleanly without a token
```

These scripts are research tooling, deliberately outside the package:
`investigate` itself ships zero dependencies and routes with the
taxonomy + keyword heuristic (the probe's "minimal" deployment rung).
