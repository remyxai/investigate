#!/usr/bin/env python3
"""TabPFN cloud accuracy probe on the recreated 120-scenario set, plus the
GradientBoosting comparator. Recorded protocol: 5-fold stratified CV,
structured features vs structured+embedding. Needs TABPFN_TOKEN and
tabpfn-client; skips cleanly when either is missing (the GB half runs alone).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.model_selection import cross_val_score, StratifiedKFold

HERE = Path(__file__).parent
OUT = HERE / "out"
FEATURES = ["n_alternatives", "n_critical_unknowns", "n_ladder_rungs",
            "max_fidelity_designed", "budget_minutes", "budget_hours",
            "challenge_rounds", "predicted_resolving_fidelity", "confidence",
            "type_hash", "verdict_hash"]


def load(name: str) -> list[dict]:
    return json.loads((OUT / name).read_text())


def matrix(episodes, with_embedding=False) -> np.ndarray:
    base = np.array([[e[f] for f in FEATURES] for e in episodes], dtype=np.float32)
    if not with_embedding:
        return base
    emb = np.array([e["embedding"] for e in episodes], dtype=np.float32)
    return np.hstack([base, emb])


def cv_accuracy(model_factory, X, y, seed=42) -> tuple[float, float]:
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=seed)
    scores = cross_val_score(model_factory(), X, y, cv=cv, scoring="accuracy")
    return float(scores.mean()), float(scores.std())


def main() -> int:
    eps = load("synthetic_scenarios.json")
    y = np.array([e["resolving_fidelity"] for e in eps])
    findings = {"protocol": {"n": len(eps), "cv": "5-fold stratified",
                             "classes": 3}, "results": {}}

    mean, std = cv_accuracy(lambda: GradientBoostingClassifier(random_state=42),
                            matrix(eps), y)
    findings["results"]["GB_structured"] = f"{mean*100:.1f}%±{std*100:.1f}"
    mean, std = cv_accuracy(lambda: GradientBoostingClassifier(random_state=42),
                            matrix(eps, True), y)
    findings["results"]["GB_struct+embedding"] = f"{mean*100:.1f}%±{std*100:.1f}"

    token = os.environ.get("TABPFN_TOKEN")
    if not token:
        findings["results"]["TabPFN"] = "SKIPPED: TABPFN_TOKEN not set"
    else:
        try:
            from tabpfn_client import TabPFNClassifier, init
            init(use_server=True)
            for label, X in (("TabPFN_structured", matrix(eps)),
                             ("TabPFN_struct+embedding", matrix(eps, True))):
                mean, std = cv_accuracy(lambda: TabPFNClassifier(), X, y)
                findings["results"][label] = f"{mean*100:.1f}%±{std*100:.1f}"
        except Exception as e:
            findings["results"]["TabPFN"] = f"FAILED: {e}"

    OUT.mkdir(exist_ok=True)
    (OUT / "tabpfn_findings.json").write_text(json.dumps(findings, indent=1))
    print(json.dumps(findings, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
