#!/usr/bin/env python3
"""Novelty-routing boundary: IsolationForest vs OneClassSVM on the recreated
scenarios. Reproduces the recorded protocol (IF contamination=0.25 rs=42,
fitted on 350 known scenarios; tested on held-out known + 120 novel from
6 unseen phenomena) and writes findings JSON with AUC / accuracy /
novel-caught / known-false-flagged.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.metrics import roc_auc_score
from sklearn.svm import OneClassSVM

HERE = Path(__file__).parent
OUT = HERE / "out"


def load(name: str) -> list[dict]:
    return json.loads((OUT / name).read_text())


def matrix(episodes: list[dict], with_embedding: bool = False) -> np.ndarray:
    base = np.array([[e[f] for f in
                      ("n_alternatives", "n_critical_unknowns", "n_ladder_rungs",
                       "max_fidelity_designed", "budget_minutes", "budget_hours",
                       "challenge_rounds", "predicted_resolving_fidelity",
                       "confidence", "type_hash", "verdict_hash")]
                     for e in episodes], dtype=np.float32)
    if not with_embedding:
        return base
    emb = np.array([e["embedding"] for e in episodes], dtype=np.float32)
    return np.hstack([base, emb])


def evaluate(model, X_test, y_test, label: str) -> dict:
    scores = -model.score_samples(X_test)      # higher = more anomalous
    preds = (model.predict(X_test) == -1).astype(int)   # 1 = flagged novel
    auc = float(roc_auc_score(y_test, scores))
    known, novel = preds[y_test == 0], preds[y_test == 1]
    out = {
        "model": label,
        "auc": round(auc, 3),
        "accuracy": round(float((preds == y_test).mean()), 3),
        "novel_caught": round(float(novel.mean()), 3),
        "known_false_flagged": round(float(known.mean()), 3),
        "novel_total": int((y_test == 1).sum()),
        "known_total": int((y_test == 0).sum()),
    }
    return out


def main() -> int:
    fit = load("scenarios_fit_known.json")
    held = load("scenarios_heldout_known.json")
    novel = load("scenarios_novel.json")
    X_fit = matrix(fit, with_embedding=True)
    X_test = matrix(held + novel, with_embedding=True)
    y_test = np.array([0] * len(held) + [1] * len(novel))

    findings = {"protocol": {
        "fit_known": len(fit),
        "heldout_known": len(held),
        "novel": len(novel),
        "novel_phenomena": 6,
        "features": "11 structured + 16-dim embedding",
    }, "results": []}

    iforest = IsolationForest(contamination=0.25, random_state=42).fit(X_fit)
    findings["results"].append(evaluate(iforest, X_test, y_test, "IsolationForest"))

    ocsvm = OneClassSVM(kernel="rbf", nu=0.25).fit(X_fit)
    findings["results"].append(evaluate(ocsvm, X_test, y_test, "OneClassSVM(rbf)"))

    OUT.mkdir(exist_ok=True)
    (OUT / "novelty_findings.json").write_text(json.dumps(findings, indent=1))
    print(json.dumps(findings, indent=1))

    rec = findings["results"][0]
    print(f"\nIsolationForest AUC {rec['auc']} (recorded probe: 0.925) — "
          "same protocol, regenerated scenarios: numbers differ by design.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
