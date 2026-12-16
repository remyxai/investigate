#!/usr/bin/env python3
"""Synthetic investigation-episode generator for the PFN probe recreation.

8 known phenomena (120 scenarios for the TabPFN probe; 350 fit + 50 held-out
for novelty) and 6 unseen phenomena (120 novel scenarios). Each episode carries
the recorded 11 structured features, its resolving fidelity, and a 16-dim noisy
embedding of the phenomenon (the stand-in for question embeddings at small n).

Seeds follow the recorded protocol: 42 (known fit), 123 (held-out known),
99 (novel phenomena).
"""
from __future__ import annotations

import json
import sys
import zlib
from pathlib import Path

import numpy as np

def stable_hash(s: str) -> int:
    """Process-independent stand-in for the recorded type_hash feature."""
    return zlib.crc32(s.encode())

OUT = Path(__file__).parent / "out"

# phenomenon -> (typical resolving fidelity, spread)
PHENOMENA = {
    "diminishing_returns":  (2, 0),
    "confounding":          (1, 1),
    "proxy_failure":        (2, 0),
    "structural_invalidity": (0, 0),
    "heterogeneous_effects": (1, 1),
    "noisy_labels":         (1, 0),
    "distribution_shift":   (2, 1),
    "metric_interaction":   (0, 1),
}
UNSEEN = ["data_leakage", "regression_to_mean", "survivorship_bias",
          "feedback_loop", "instrument_drift", "selection_bias"]

FEATURES = ["n_alternatives", "n_critical_unknowns", "n_ladder_rungs",
            "max_fidelity_designed", "budget_minutes", "budget_hours",
            "challenge_rounds", "predicted_resolving_fidelity", "confidence",
            "type_hash", "verdict_hash"]


SIGNAL = 6.0  # unrecovered from the original generator; the one calibration
# parameter of this recreation: how strongly the phenomenon direction stands
# out of the recorded 0.8 noise floor.


def _embedding(phenomenon: str, dim: int = 16, noise: float = 0.8,
               seed: int = 0) -> np.ndarray:
    """16-dim noisy stand-in for question embeddings: a phenomenon direction
    plus heavy noise (the original probe's synthetic embedding scheme)."""
    rng = np.random.default_rng(seed)
    base = np.zeros(dim)
    h = stable_hash(phenomenon)
    base[h % dim] = 1.0
    base[(h * 7) % dim] += 0.5
    return (base * SIGNAL + rng.normal(0, noise, dim)).astype(np.float32)


def _episode(rng: np.random.Generator, phenomenon: str, *, novel: bool = False) -> dict:
    base_fid, spread = PHENOMENA.get(phenomenon, (2, 1))
    n_alt = int(rng.integers(2, 5))
    n_unk = int(rng.integers(1, 6))
    pred = base_fid if not novel else int(rng.integers(0, 3))
    jitter = int(rng.random() < 0.3 * spread)
    fid = min(2, base_fid + jitter) if not novel else int(rng.integers(0, 3))
    if novel:
        # a novel question type arrives without its methodology template yet:
        # under-designed, low-confidence, no accumulated challenge history
        budget_min = int(rng.integers(5, 60))
        ep = {
            "n_alternatives": int(rng.integers(0, 3)),
            "n_critical_unknowns": int(rng.integers(2, 7)),
            "n_ladder_rungs": int(rng.integers(1, 2)),
            "max_fidelity_designed": int(rng.integers(0, 2)),
            "budget_minutes": budget_min,
            "budget_hours": round(budget_min / 60, 2),
            "challenge_rounds": int(rng.integers(0, 2)),
            "predicted_resolving_fidelity": int(rng.integers(0, 2)),
            "confidence": round(float(rng.uniform(0.15, 0.5)), 3),
            "type_hash": stable_hash(phenomenon) % 100,
            "verdict_hash": int(rng.integers(0, 10)),
            "phenomenon": phenomenon,
            "resolving_fidelity": fid,
            "novel": True,
            "embedding": _embedding(phenomenon, seed=int(rng.integers(0, 2**31))).tolist(),
        }
        return ep
    budget_min = int(rng.integers(15, 180))
    episodes = {
        "n_alternatives": n_alt,
        "n_critical_unknowns": n_unk,
        "n_ladder_rungs": int(rng.integers(1, 4)),
        "max_fidelity_designed": pred,
        "budget_minutes": budget_min,
        "budget_hours": round(budget_min / 60, 2),
        "challenge_rounds": int(rng.integers(0, 4)),
        "predicted_resolving_fidelity": pred,
        "confidence": round(float(rng.uniform(0.3, 0.9)), 3),
        "type_hash": stable_hash(phenomenon) % 100,
        "verdict_hash": int(rng.integers(0, 10)),
        "phenomenon": phenomenon,
        "resolving_fidelity": fid,
        "novel": novel,
        "embedding": _embedding(phenomenon, seed=int(rng.integers(0, 2**31))).tolist(),
    }
    return episodes


def main() -> int:
    OUT.mkdir(exist_ok=True)
    fit = []
    rng = np.random.default_rng(42)
    names = list(PHENOMENA)
    fit_counts = [44] * 6 + [43] * 2      # 350 fit-known, matching the record
    for ph, n in zip(names, fit_counts):
        for _ in range(n):
            fit.append(_episode(rng, ph))
    held_known = []
    rng = np.random.default_rng(123)
    held_counts = [7] * 2 + [6] * 6       # 50 held-out known
    for ph, n in zip(names, held_counts):
        for _ in range(n):
            held_known.append(_episode(rng, ph))
    tabpfn = []
    rng = np.random.default_rng(99)
    for ph in names:
        for _ in range(15):          # 120 scenarios, 8 phenomena
            tabpfn.append(_episode(rng, ph))
    novel = []
    for ph in UNSEEN:
        r = np.random.default_rng(99 + UNSEEN.index(ph))
        for _ in range(20):          # 120 novel, 6 unseen phenomena
            novel.append(_episode(r, ph, novel=True))

    for name, data in [("scenarios_fit_known.json", fit),
                       ("scenarios_heldout_known.json", held_known),
                       ("synthetic_scenarios.json", tabpfn),
                       ("scenarios_novel.json", novel)]:
        (OUT / name).write_text(json.dumps(data, indent=1))
        print(f"{name}: {len(data)} scenarios")
    return 0


if __name__ == "__main__":
    sys.exit(main())
