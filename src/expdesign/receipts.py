"""Receipts — the auditable trust layer emitted by experiment runners.

A runner emits a JSON document of per-observation results (the acquire.py
contract); `emit_receipt` wraps it into a content-addressed receipt naming the
claims it bears evidence for, the scope it applies to, and the instrument
digest. Receipts answer "would this evidence still count, where, and why" —
the question plain pass/fail records cannot.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def emit_receipt(evidence_path: Path, claims: list[str], scope: dict,
                 out_path: Optional[Path] = None,
                 instrument_path: Optional[Path] = None) -> Path:
    doc = json.loads(Path(evidence_path).read_text())
    observations = doc.get("observations", [])
    values = {}
    for obs in observations:
        key = str(obs.get("seed", obs.get("name", len(values))))
        values[key] = {k: obs[k] for k in ("dev_accuracy", "value", "train_seconds",
                                           "trainable_params", "metric")
                       if k in obs}
    instrument = f"{instrument_path.name}@{digest(instrument_path)}" if instrument_path \
        else doc.get("runner", "unknown")
    receipt = {
        "claims": claims,
        "scope": scope,
        "observation": {
            "count": len(observations),
            "values": values,
            "status": "executed",
        },
        "instrument": instrument,
        "evidence_file": str(evidence_path),
        "receipt_sha": digest(evidence_path),
    }
    out = out_path or evidence_path.with_suffix(".receipt.yaml")
    # YAML via a stdlib-safe emitter (no hard dependency)
    lines = []
    def emit(obj, indent=0):
        pad = "  " * indent
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    lines.append(f"{pad}{k}:")
                    emit(v, indent + 1)
                else:
                    lines.append(f"{pad}{k}: {json.dumps(v) if isinstance(v,str) else v}")
        elif isinstance(obj, list):
            for v in obj:
                if isinstance(v, (dict, list)):
                    lines.append(f"{pad}-")
                    emit(v, indent + 1)
                else:
                    lines.append(f"{pad}- {json.dumps(v) if isinstance(v,str) else v}")
    emit(receipt)
    Path(out).write_text("\n".join(lines) + "\n")
    return Path(out)
