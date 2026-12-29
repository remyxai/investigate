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


def _load_observations(doc: dict, evidence_path: Path) -> list:
    """Accept observations inline (list of dicts) or by reference.

    Controlled-comparison harnesses (e.g. remyx-validate evidence.json)
    keep observations in a sibling file and reference it by name, to keep
    the evidence doc small. A string ``observations`` is resolved relative
    to the evidence file: JSON array or JSONL, both accepted. Unresolvable
    references yield [] — the receipt records the pointer in
    ``observation.source`` either way, never a fabricated count.
    """
    obs = doc.get("observations", [])
    source = "inline"
    if isinstance(obs, str):
        source = obs
        path = (evidence_path.parent / obs).resolve()
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            return []
        try:
            loaded = json.loads(text)
            obs = loaded if isinstance(loaded, list) else []
        except json.JSONDecodeError:
            obs = [
                json.loads(line) for line in text.splitlines() if line.strip()
            ]
    elif not isinstance(obs, list):
        obs = []
    if not obs:
        # Controlled-comparison bundles (remyx-validate) keep observations
        # in a sibling observations.jsonl rather than inlining them in the
        # evidence doc. Fall back to that canonical sibling, recording the
        # pointer so the receipt never presents someone else's numbers as
        # inline ones.
        sibling = (evidence_path.parent / "observations.jsonl").resolve()
        try:
            text = sibling.read_text(encoding="utf-8").strip()
            obs = [
                json.loads(line) for line in text.splitlines() if line.strip()
            ]
            source = "observations.jsonl"
        except OSError:
            pass
    doc["_observation_source"] = source
    return obs if isinstance(obs, list) else []


def emit_receipt(evidence_path: Path, claims: list[str], scope: dict,
                 out_path: Optional[Path] = None,
                 instrument_path: Optional[Path] = None,
                 rung: Optional[int] = None,
                 validity: Optional[list[str]] = None,
                 revalidate: Optional[list[str]] = None,
                 governing_design: Optional[str] = None,
                 execution_ref: Optional[str] = None) -> Path:
    doc = json.loads(Path(evidence_path).read_text())
    observations = _load_observations(doc, evidence_path)
    values = {}
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        key = str(obs.get("seed", obs.get("name", len(values))))
        slot = values.setdefault(key, {})
        # Generic (metric, value) rows (the shape controlled-comparison
        # harnesses emit) contribute one entry each; eval-style rows
        # (dev_accuracy / train_seconds / ...) keep their per-field shape.
        # Both may coexist on one key; a metric colliding with an
        # eval-style field name is suffixed to avoid a silent overwrite.
        if "metric" in obs and "value" in obs:
            name = str(obs["metric"])
            if name in slot:
                name = f"{name}.{obs.get('arm', len(slot))}"
            slot[name] = obs["value"]
        for k in ("dev_accuracy", "value", "train_seconds",
                  "trainable_params"):
            if k in obs and k not in slot:
                slot[k] = obs[k]
    instrument = f"{instrument_path.name}@{digest(instrument_path)}" if instrument_path \
        else doc.get("runner", "unknown")
    receipt = {
        "claims": claims,
        "scope": scope,
        "observation": {
            "count": len(observations),
            "source": doc.get("_observation_source", "inline"),
            "values": values,
            "status": "executed",
        },
        "instrument": instrument,
        "evidence_file": str(evidence_path),
        "receipt_sha": digest(evidence_path),
    }
    # Capture-side epistemic semantics, authored by the capturing agent
    # (semantic judgment at capture time; storage here is mechanical):
    #   ladder_rung       — which rung of the committed design this grounds
    #   validity_conditions — the conditions under which the claims hold
    #   revalidation_guidance — what would warrant re-doing this work
    #   governing_design  — the committed design version (preregistration:<id>)
    #                       the work was performed under; rung tags without
    #                       this binding cannot ground the ladder
    #   execution_ref     — the ledger execution (direct_execution:<id> or
    #                       external_execution:<id>) that produced the
    #                       evidence, so the audit reconciles per receipt
    # Omitted fields stay omitted — the projection reports their absence,
    # never invents them.
    if rung is not None:
        receipt["ladder_rung"] = rung
    if validity:
        receipt["validity_conditions"] = validity
    if revalidate:
        receipt["revalidation_guidance"] = revalidate
    if governing_design:
        receipt["governing_design"] = governing_design
    if execution_ref:
        receipt["execution_ref"] = execution_ref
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
