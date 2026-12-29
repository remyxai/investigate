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


def _load_observations(doc: dict, evidence_path: Path) -> tuple[list, dict]:
    """Read observations from an evidence document, preserving provenance.

    Accepts three shapes:
      * inline list of dicts (the original contract),
      * a string reference resolved relative to the evidence file
        (JSON array or JSONL),
      * — only when the ``observations`` field is ABSENT — the canonical
        sibling ``observations.jsonl`` that controlled-comparison bundles
        (remyx-validate) write next to ``evidence.json``.

    An explicitly-present-but-failed field never falls back to the sibling:
    the receipt must describe what the evidence actually said, not recover
    from it silently.

    Evidence-integrity semantics (source descriptor returned alongside the
    rows):
      * ``status`` is ``acquired`` / ``empty`` / ``missing`` / ``invalid`` —
        never an unconditional "executed". A missing or malformed
        observations file must not read as successfully acquired evidence.
      * the resolved file path and its content digest are returned so the
        receipt can bind BOTH artifacts (a digest over evidence.json alone
        does not cover the referenced measurements).
      * unresolvable references keep their pointer and failure reason —
        the receipt preserves what was pointed at and why it could not be
        read.
      * references are bundle-relative: a path that resolves outside the
        evidence file's directory is refused, so a receipt cannot silently
        reach into unrelated parts of the filesystem.

    Returns ``(rows, source)``; ``rows`` may hold the subset of lines that
    parsed when the overall status is ``invalid`` — the status is the truth
    about acquisition, the count is the truth about what was readable.
    """
    root = evidence_path.parent.resolve()

    def _descriptor(source: str, status: str, path: Optional[Path],
                    error: Optional[str], refused: bool = False) -> dict:
        d = {"source": source, "status": status,
             "count": 0, "path": None, "sha256_16": None, "error": error}
        if path is not None:
            d["path"] = str(path)
            if not refused:
                try:
                    d["sha256_16"] = digest(path)
                except OSError:
                    pass
        return d

    def _parse_text(text: str) -> tuple[list, Optional[str]]:
        """JSON array first, then JSONL. Any bad JSONL line marks the whole
        file invalid (valid lines are still returned)."""
        try:
            loaded = json.loads(text)
            if isinstance(loaded, list):
                return loaded, None
            return [], "top-level JSON is not an array"
        except json.JSONDecodeError:
            rows, bad = [], None
            for i, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError as e:
                    bad = bad or f"line {i}: {e.msg}"
            return rows, bad

    def _read_file(path: Path) -> tuple[list, Optional[str]]:
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError as e:
            return [], f"unreadable: {e}"
        return _parse_text(text)

    obs = doc.get("observations", "__absent__")

    if obs != "__absent__" and isinstance(obs, list):
        if not obs:
            return [], _descriptor("inline", "empty", None, None)
        if not any(_usable(r) for r in obs):
            # A nonempty list of unusable rows is not acquired evidence.
            return obs, _descriptor(
                "inline", "invalid", None,
                "no observation row carries a usable measurement "
                "(metric+value or an eval-style field)")
        return obs, _descriptor("inline", "acquired", None, None)

    if obs != "__absent__" and isinstance(obs, str):
        # Explicit reference: bundle-relative enforcement + preserved pointer.
        path = (evidence_path.parent / obs).resolve()
        if root != path and root not in path.parents:
            # Refused: the pointer is recorded but the external file is
            # NEVER opened — not for content, not for a digest. hashing it
            # would reach outside the bundle the receipt is supposed to
            # bound, so the descriptor is built with refused=True.
            return [], _descriptor(
                obs, "invalid", path,
                "reference escapes the evidence bundle; refused",
                refused=True)
        rows, err = _read_file(path)
        if err and "unreadable" in err:
            return [], _descriptor(obs, "missing", path, err)
        if rows and not any(_usable(r) for r in rows):
            return rows, _descriptor(
                obs, "invalid", path,
                "no observation row carries a usable measurement")
        status = ("acquired" if (rows and err is None)
                  else "invalid" if err else ("empty" if not rows else "invalid"))
        return rows, _descriptor(obs, status, path, err)

    if obs != "__absent__":
        # Neither list nor string: malformed evidence field.
        return [], _descriptor(
            "inline", "invalid", None,
            f"observations field has unsupported type {type(obs).__name__}")

    # Field absent: implicit sibling fallback (the only fallback case).
    # The sibling is containment-checked AFTER resolving: a symlink inside
    # the bundle pointing outside must not be followed into a read/hash.
    sibling_resolved = (root / "observations.jsonl").resolve()
    if (root != sibling_resolved
            and root not in sibling_resolved.parents):
        return [], _descriptor(
            "observations.jsonl", "invalid", sibling_resolved,
            "sibling observations.jsonl resolves outside the bundle "
            "(symlink?); refused", refused=True)
    sibling = sibling_resolved
    if not sibling.exists():
        return [], _descriptor(
            "observations.jsonl", "missing", sibling,
            "no inline observations and no sibling observations.jsonl")
    rows, err = _read_file(sibling)
    if rows and not any(_usable(r) for r in rows):
        return rows, _descriptor(
            "observations.jsonl", "invalid", sibling,
            "no observation row carries a usable measurement")
    status = ("acquired" if (rows and err is None)
              else "invalid" if err else "empty")
    return rows, _descriptor("observations.jsonl", status, sibling, err)


_EVAL_STYLE_KEYS = ("dev_accuracy", "value", "train_seconds",
                    "trainable_params")


def _usable(row) -> bool:
    """Does this observation row carry a usable measurement?"""
    if not isinstance(row, dict):
        return False
    if "metric" in row and "value" in row:
        return True
    return any(k in row for k in _EVAL_STYLE_KEYS)


def _slot_put(slot: dict, name: str, value) -> None:
    """Store one reading under ``name``, never silently overwriting.

    Repeated measurement identities (same arm/metric read twice, two
    eval-style records for one seed) get a deterministic ``#2``/``#3``
    suffix — every observation keeps its identity and value.
    """
    if name not in slot:
        slot[name] = value
        return
    n = 2
    while f"{name}#{n}" in slot:
        n += 1
    slot[f"{name}#{n}"] = value


def _bundle_receipt_path(evidence_path: Path) -> Path:
    """Sidecar location for the receipt.

    Writing into a checksummed evidence bundle mutates evidence a verifier
    may re-hash, so bundle-shaped evidence (checksums.json sibling — the
    remyx-validate layout) gets its receipt as a SIBLING of the bundle
    directory. Plain evidence files keep the beside-the-file default.
    """
    if (evidence_path.parent / "checksums.json").exists():
        return evidence_path.parent.parent / (
            evidence_path.parent.name + ".receipt.yaml")
    return evidence_path.with_suffix(".receipt.yaml")


def emit_receipt(evidence_path: Path, claims: list[str], scope: dict,
                 out_path: Optional[Path] = None,
                 instrument_path: Optional[Path] = None,
                 rung: Optional[int] = None,
                 validity: Optional[list[str]] = None,
                 revalidate: Optional[list[str]] = None,
                 governing_design: Optional[str] = None,
                 execution_ref: Optional[str] = None) -> Path:
    doc = json.loads(Path(evidence_path).read_text())
    observations, source = _load_observations(doc, evidence_path)
    values: dict = {}
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        key = str(obs.get("seed", obs.get("name", len(values))))
        slot = values.setdefault(key, {})
        # Generic (metric, value) rows (the shape controlled-comparison
        # harnesses emit) contribute one entry each, arm-qualified;
        # eval-style rows (dev_accuracy / train_seconds / ...) keep their
        # per-field shape. Both go through _slot_put so repeated
        # measurement identities are suffixed, never overwritten.
        if "metric" in obs and "value" in obs:
            name = str(obs["metric"])
            if obs.get("arm"):
                name = f"{name}.{obs['arm']}"
            _slot_put(slot, name, obs["value"])
        for k in _EVAL_STYLE_KEYS:
            if k in obs:
                _slot_put(slot, k, obs[k])
    instrument = f"{instrument_path.name}@{digest(instrument_path)}" if instrument_path \
        else doc.get("runner", "unknown")
    receipt = {
        "claims": claims,
        "scope": scope,
        "observation": {
            "count": len(observations),
            "status": source["status"],
            "source": source["source"],
            "source_path": source["path"],
            # Digest binding: the evidence doc digest alone does not cover
            # referenced measurement files; both artifacts are bound so
            # modifying observations.jsonl is detectable in the receipt.
            "source_sha256_16": source["sha256_16"],
            **({"source_error": source["error"]} if source["error"] else {}),
            "values": values,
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
    out = out_path or _bundle_receipt_path(evidence_path)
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
