"""Receipt-to-execution reconciliation — the one authority for what a
recorded execution establishes.

Used by BOTH the live grounding derivation (context) and the close-time
capture audit (core), so the two can never disagree about completion
semantics. Three execution states are kept distinct throughout:

  ATTEMPTED  a dispatch or execution was recorded (any return code)
  COMPLETED  the execution finished successfully (return code 0)
  SATISFIED  a receipt with claims reconciles — by typed reference, matching
             design binding, and compatible rung — to a COMPLETED execution

A receipt satisfies its rung only through the third level. Historical
evidence (bound to a superseded design) requires explicit reassessment
before it can satisfy a new requirement; it never does so silently.
"""
from __future__ import annotations

import json
from typing import Optional

EXECUTION_KINDS = ("direct_execution", "external_execution")


def _meta(entry: dict) -> dict:
    try:
        return json.loads(entry["notes"] or "{}")
    except json.JSONDecodeError:
        return {}


def completed_execution_ids(entries: list[dict]) -> set[int]:
    """Entry ids of recorded executions that COMPLETED (return code 0).
    Attempts — failed, timed out, errored — are excluded by construction."""
    out = set()
    for e in entries:
        if e["kind"] in EXECUTION_KINDS and _meta(e).get("returncode") == 0:
            out.add(e["id"])
    return out


def rung_binding_check(meta: dict, kind: str,
                       active_ref: Optional[str]) -> Optional[tuple[str, str]]:
    """Design-binding gate for a rung-tagged record.

    Returns a (gap_kind, ref) pair when grounding must be withheld, else
    None. Unbound tags and tags bound to a superseded design version both
    fail closed — a rung number alone establishes nothing about which
    requirement it served.
    """
    rung = meta.get("ladder_rung")
    if rung is None:
        return None
    ref = f"{kind}:{meta.get('entry_id')}"
    if not meta.get("governing_design"):
        return ("capture_unbound_rung_record",
                f"{kind} {meta.get('entry_id')} carries ladder_rung {rung} "
                "but names no governing design — rung tagging without a "
                "design binding cannot ground the ladder")
    if active_ref and meta["governing_design"] != active_ref:
        return ("capture_stale_design_binding",
                f"{kind} {meta.get('entry_id')} is bound to "
                f"{meta['governing_design']}, not the active committed "
                f"design {active_ref} — historical rung tags do not "
                "satisfy amended requirements")
    return None


def receipt_execution_check(ledger, receipt_meta: dict,
                            active_ref: Optional[str]
                            ) -> tuple[bool, Optional[dict],
                                       Optional[tuple[str, str]]]:
    """Validate the COMPLETE receipt-to-execution relationship.

    Checks, in order — each failure is a named gap, never a silent pass:
      1. the reference is a typed execution reference (direct_execution:<id>
         or external_execution:<id>), not a bare number or wrong kind
      2. the referenced entry exists and is of the declared kind
      3. the execution COMPLETED (return code 0)
      4. the execution's governing design matches the receipt's binding
         (a current-design receipt cannot inherit a historical execution)
      5. the execution's rung tag, when present, matches the receipt's rung

    Returns (ok, exec_meta, (gap_kind, ref)). ok=True means the receipt
    may mark its rung done.
    """
    rid = receipt_meta.get("entry_id")
    ref = f"receipt:{rid}"
    exec_ref = receipt_meta.get("execution_ref")
    if not exec_ref:
        return False, None, (
            "receipt_without_execution",
            f"receipt {rid} names no execution — the work that produced it "
            "is not reconciled, so it cannot mark the rung done")
    text = str(exec_ref)
    if ":" not in text:
        return False, None, (
            "receipt_execution_unresolved",
            f"receipt {rid} cites execution {text!r}, which is not a typed "
            "execution reference (direct_execution:<id> or "
            "external_execution:<id>)")
    kind, _, value = text.partition(":")
    if kind not in EXECUTION_KINDS or not value.isdigit():
        return False, None, (
            "receipt_execution_unresolved",
            f"receipt {rid} cites {text!r} — not a typed execution "
            "reference")
    entry = ledger.entry_get(int(value))
    if entry is None or entry["kind"] != kind:
        # wrong kind (e.g. a receipt citing receipt:N) is a type error,
        # not a missing record
        detail = (f"which is a {entry['kind']} record, not a {kind}"
                  if entry is not None else "which does not exist")
        return False, None, (
            "receipt_execution_unresolved",
            f"receipt {rid} cites {text!r}, {detail}")
    meta = _meta(entry)
    meta["entry_id"] = entry["id"]
    if meta.get("returncode") != 0:
        return False, meta, (
            "receipt_execution_unresolved",
            f"receipt {rid} cites {text!r}, which did not complete "
            f"(returncode {meta.get('returncode')}) — an attempt, not a "
            "completion")
    receipt_design = receipt_meta.get("governing_design")
    exec_design = meta.get("governing_design")
    if receipt_design and exec_design != receipt_design:
        return False, meta, (
            "receipt_execution_design_mismatch",
            f"receipt {rid} (bound to {receipt_design}) cites {text!r} "
            f"(bound to {exec_design!r}) — a current-design receipt cannot "
            "inherit an unbound or historical execution; reassess explicitly")
    if receipt_design and active_ref and receipt_design != active_ref:
        return False, meta, (
            "capture_stale_design_binding",
            f"receipt {rid} is bound to {receipt_design}, not the active "
            f"committed design {active_ref}")
    exec_rung = meta.get("ladder_rung")
    receipt_rung = receipt_meta.get("ladder_rung")
    if receipt_rung is not None:
        # rung compatibility, fail-closed: an execution that does not
        # explicitly carry the receipt's rung — untagged included — does
        # not correspond to the rung it is asked to ground
        if exec_rung is None or int(exec_rung) != int(receipt_rung):
            shown = exec_rung if exec_rung is not None else "no rung tag"
            return False, meta, (
                "receipt_execution_rung_mismatch",
                f"receipt {rid} grounds rung {receipt_rung} but cites "
                f"{text!r}, which carries {shown} — the execution does "
                "not correspond to the rung it is asked to ground")
    return True, meta, None
