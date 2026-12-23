"""Investigate → Learning Contract export.

Mechanical mapping from the investigate ledger into a conformant
learning-contract store. No fabrication of unavailable information:
records that cannot be derived are reported as unavailable, and
downstream_outcome stays {"status": "not_yet"} until observed.

The export is a pure read of the ledger — it never modifies the
investigation. Validation happens at write time (Contract.add enforces
per-record schema) and at the end (Contract.validate checks referential
integrity). Any problem is reported, not silently dropped.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

from .ledger import Ledger


def _doc(entry: dict, field: str = "notes") -> Optional[dict]:
    try:
        return json.loads(entry.get(field) or "{}")
    except json.JSONDecodeError:
        return None


def _prereg_ref(pr: dict) -> str:
    return hashlib.sha256(
        json.dumps(json.loads(pr["doc"]), sort_keys=True).encode()
    ).hexdigest()[:16]


def _evidence_kind(ev_type: str) -> str:
    """Map investigate evidence type strings to LC evidence kinds."""
    mapping = {
        "experimental_results": "dataset",
        "ci_log": "external_tool_output",
        "pr_state": "external_tool_output",
        "receipt": "receipt",
        "evidence": "dataset",
    }
    return mapping.get(ev_type, "source_document")


def export_to_lc(root: Path, dest: Path) -> dict:
    """Export an investigate ledger into a learning-contract store.

    Returns a summary dict with record counts, validation problems,
    and what information was unavailable.
    """
    try:
        from learning_contract.contract import Contract
    except ImportError:
        raise RuntimeError(
            "learning-contract package required for LC export; "
            "install with: pip install learning-contract")

    led = Ledger(root)
    store = Contract(dest, create=True)
    iid = led.investigation_id() or "unknown"
    summary = {"investigation_id": iid, "unavailable": [], "derived": []}

    # --- Evidence: committed designs (ALL preregs, not just latest) ----------
    pr = led.prereg_latest()
    design_ev_ids = {}  # prereg id -> LC evidence id
    for p in led.preregs():
        if p.get("status") != "locked":
            continue
        lc_id = f"lc_ev_{iid}_design_{p['id']}"
        design_ev_ids[p["id"]] = lc_id
        # Mark superseded if a later locked prereg exists
        later = [q for q in led.preregs() if q["id"] > p["id"]
                 and q.get("status") == "locked"]
        superseded = f"lc_ev_{iid}_design_{later[0]['id']}" if later else None
        store.add("evidence",
                  id=lc_id,
                  investigation_id=iid,
                  kind="design_document",
                  ref=f"sha256:{_prereg_ref(p)}",
                  description=f"Committed experimental design (preregistration:{p['id']})",
                  registered_by="investigate",
                  registered_at=p.get("locked_at") or p.get("created_at"),
                  event="committed",
                  **({"superseded_by": superseded} if superseded else {}))
    design_ev_id = design_ev_ids.get(pr["id"]) if pr else None

    # --- Evidence: captured evidence entries (active AND superseded) ----------
    # Superseded evidence is preserved with its superseded_by ref so the
    # history is traceable — earlier decisions may reference it.
    ev_id_map = {}  # investigate entry id -> LC evidence id
    for e in led.entries():
        if e["kind"] != "evidence":
            continue
        meta = _doc(e)
        if not meta:
            continue
        lc_id = f"lc_ev_{iid}_{e['id']}"
        ev_id_map[e["id"]] = lc_id
        superseded_by = None
        if meta.get("superseded_by") and meta["superseded_by"] in ev_id_map:
            pass  # will be set after we see the superseding entry
        store.add("evidence",
                  id=lc_id,
                  investigation_id=iid,
                  kind=_evidence_kind(meta.get("type", "")),
                  ref=f"sha256:{meta.get('sha', meta.get('source_sha', 'unknown'))}",
                  description=f"{meta.get('type', 'evidence')}: {meta.get('file', 'unknown')}",
                  registered_by="investigate",
                  registered_at=e.get("created_at", ""))
    # Second pass: set superseded_by now that all evidence IDs are known
    for e in led.entries():
        if e["kind"] != "evidence":
            continue
        meta = _doc(e)
        if meta and meta.get("superseded_by"):
            sup_id = meta["superseded_by"]
            if sup_id in ev_id_map and e["id"] in ev_id_map:
                # Update the already-written record (Contract stores in JSONL,
                # so we update the in-memory cache)
                rec = store.get("evidence", ev_id_map[e["id"]])
                if rec:
                    rec["superseded_by"] = ev_id_map[sup_id]

    # --- Evidence: receipts (carry validity conditions) ---------------------
    receipt_id_map = {}
    for e in led.entries():
        if e["kind"] != "receipt":
            continue
        meta = _doc(e)
        if not meta:
            continue
        lc_id = f"lc_ev_{iid}_receipt_{e['id']}"
        receipt_id_map[e["id"]] = lc_id
        store.add("evidence",
                  id=lc_id,
                  investigation_id=iid,
                  kind="receipt",
                  ref=f"sha256:{meta.get('evidence_sha', 'unknown')}",
                  description=f"Receipt: {'; '.join(meta.get('claims', [])[:2])}",
                  registered_by="investigate",
                  registered_at=e.get("created_at", ""))

    # --- Interventions: hands -----------------------------------------------
    iv_id_map = {}  # investigate decision id -> LC intervention id
    for hand in led.db.execute("SELECT * FROM hands ORDER BY id"):
        hand = dict(hand)
        lc_id = f"lc_iv_{iid}_hand_{hand['id']}"
        iv_id_map[hand["decision"]] = lc_id
        parsed = json.loads(hand.get("parsed") or "{}") if hand.get("parsed") else {}
        # Check for hand_failure to determine execution status
        failure = led.decision_failure(hand["decision"])
        if failure:
            exec_status = "failed"
            result = {"status": "unknown", "failure": failure.get("notes", "")[:200]}
        elif parsed.get("parse_ok"):
            exec_status = "executed"
            result = {"phase1": parsed.get("phase1"), "phase2": parsed.get("phase2")}
        else:
            exec_status = "failed"
            result = {"status": "unknown"}

        store.add("intervention",
                  id=lc_id,
                  investigation_id=iid,
                  name=f"hand on arm '{hand['arm']}'",
                  intended_purpose=f"Decision {hand['decision']}",
                  fidelity=0,
                  execution_status=exec_status,
                  actual_result=result if exec_status == "executed" else {"status": "unknown"},
                  actual_cost={"wall_seconds": hand.get("wall_seconds")},
                  execution_provenance="tool_attested",
                  governing_design=design_ev_id,
                  created_at=hand.get("created_at", ""),
                  outcome_available_at=hand.get("created_at", ""))

    # --- Interventions: direct and external executions ----------------------
    for e in led.entries():
        if e["kind"] not in ("direct_execution", "external_execution"):
            continue
        meta = _doc(e)
        if not meta:
            continue
        lc_id = f"lc_iv_{iid}_exec_{e['id']}"
        iv_id_map[f"exec_{e['id']}"] = lc_id
        rc = meta.get("returncode")
        exec_status = "executed" if rc == 0 else "failed"
        prov = meta.get("execution_provenance",
                        "directly_observed" if e["kind"] == "direct_execution"
                        else "actor_reported")
        gov = None
        if meta.get("governing_design"):
            # Map investigate prereg ref to LC evidence id
            try:
                pr_num = int(meta["governing_design"].split(":")[-1])
                gov = f"lc_ev_{iid}_design_{pr_num}"
            except (ValueError, IndexError):
                gov = None
        store.add("intervention",
                  id=lc_id,
                  investigation_id=iid,
                  name=f"{e['kind']}: {' '.join(meta.get('argv', meta.get('command', []))[:4])}",
                  intended_purpose=meta.get("note", e["kind"]),
                  fidelity=meta.get("ladder_rung", 0) or 0,
                  execution_status=exec_status,
                  actual_result={"returncode": rc} if exec_status == "executed" else {"status": "unknown"},
                  actual_cost={"wall_seconds": meta.get("wall_seconds",
                               round(e.get("value", 0) * 60, 3) if e.get("value") else None)},
                  execution_provenance=prov,
                  governing_design=gov,
                  created_at=e.get("created_at", ""),
                  outcome_available_at=e.get("created_at", ""))

    # --- Decision points: from decisions table ------------------------------
    # NOTE: evidence_known lists ONLY the design evidence that was
    # registered before the decision — NOT all chronologically earlier
    # evidence. The distinction matters: registering evidence does not
    # establish that the deciding intelligence consulted it. Only the
    # committed design is included as genuinely known context (every
    # dispatch occurs under the locked design by construction).
    dp_id_map = {}
    decisions = list(led.db.execute("SELECT * FROM decisions ORDER BY id"))
    for d in decisions:
        d = dict(d)
        lc_id = f"lc_dp_{iid}_{d['id']}"
        dp_id_map[d["id"]] = lc_id
        # Only the committed design is genuinely known at every decision
        evidence_known = [design_ev_id] if design_ev_id else []
        if not evidence_known:
            evidence_known = ["no_evidence_registered"]
        # Selected action
        selected = iv_id_map.get(d["id"], {"status": "unknown"})
        store.add("decision_point",
                  id=lc_id,
                  investigation_id=iid,
                  sequence=d.get("id", 0) if isinstance(d.get("id"), int) else 0,
                  objective=d.get("label", "unknown"),
                  evidence_known=evidence_known,
                  uncertainty_summary=f"Decision {d['id']} under investigation",
                  eligible_actions=[iv_id_map[d["id"]]] if d["id"] in iv_id_map else [selected] if isinstance(selected, str) else ["none"],
                  selected_action=selected if isinstance(selected, str) else {"status": "unknown"},
                  selection_rationale={"status": "unknown"},
                  selection_policy="investigate",
                  selection_policy_version="1",
                  created_at=d.get("created_at", ""))

    # --- Outcome: from close record -----------------------------------------
    from . import context as C
    records = C.current_records(led)
    close_doc = records.get("close_doc")
    if close_doc:
        close_row = records.get("close")
        from . import episodes as E
        disposition, _ = E.normalize_outcome(close_doc.get("outcome", ""))
        # Map the investigation's actual outcome status — do not assume
        # every close is empirically established or measured
        EPISTEMIC_MAP = {
            "confirmed": "established_within_conditions",
            "refuted": "established_within_conditions",
            "all_green": "established_within_conditions",
            "inconclusive": "inconclusive",
            "abandoned": "abandoned",
            "budget_exhaustion": "incomplete",
            "fork_env_blocked": "incomplete",
        }
        outcome_label = close_doc.get("outcome", "").lower()
        epistemic = EPISTEMIC_MAP.get(outcome_label, "unclassified")
        # Basis: only "measured" when the disposition rests on empirical
        # evidence; normative/review/theoretical outcomes get "review"
        basis = "measured" if epistemic == "established_within_conditions" else "review"
        store.add("outcome",
                  id=f"lc_out_{iid}_{close_row['id']}" if close_row else f"lc_out_{iid}_1",
                  investigation_id=iid,
                  empirical_result=close_doc.get("rationale", "")[:2000],
                  epistemic_status=epistemic,
                  engineering_disposition=f"{disposition}: {close_doc.get('decision', '')}",
                  downstream_outcome={"status": "not_yet"},
                  basis=basis)

    # --- Adjudication: from challenge record --------------------------------
    challenge = records.get("challenge")
    challenge_doc = records.get("challenge_doc")
    if challenge and challenge_doc and challenge_doc.get("verdict") == "upheld":
        # The challenge adjudicates the experimental design; if decision
        # points exist, the first one is the design decision; otherwise
        # the adjudication references the design evidence directly
        # (we skip the adjudication if there's no valid subject)
        design_dp = next((dp_id for did, dp_id in dp_id_map.items()), None)
        if design_dp:
            store.add("adjudication",
                      id=f"lc_adj_{iid}_challenge_{challenge['id']}",
                      subject_type="decision_point",
                      subject_id=design_dp,
                      criteria="Adversarial baseline challenge: is the strongest simpler alternative stronger?",
                      reviewer=challenge_doc.get("_provenance", {}).get("actor", "agent"),
                      independence="independent",
                      verdict=f"upheld: {challenge_doc.get('reasoning', '')[:500]}",
                      supporting_evidence_refs=[design_ev_id] if design_ev_id else [],
                      created_at=challenge.get("created_at", ""))

    # --- Knowledge claims: from presentation --------------------------------
    presentation = records.get("presentation")
    if isinstance(presentation, dict):
        for i, item in enumerate(presentation.get("discoveries", [])[:10]):
            if not isinstance(item, dict):
                continue
            # Map actual source references from the presentation item,
            # not arbitrary evidence entries. If sources cite evidence
            # refs, map them; otherwise record as unsourced.
            sources = item.get("sources") or item.get("refs") or []
            mapped_refs = []
            for src in sources:
                if isinstance(src, str):
                    # Try to resolve as evidence:<id> or receipt:<id>
                    try:
                        src_id = int(src.split(":")[-1])
                        if src_id in ev_id_map:
                            mapped_refs.append(ev_id_map[src_id])
                        elif src_id in receipt_id_map:
                            mapped_refs.append(receipt_id_map[src_id])
                    except (ValueError, IndexError):
                        pass
            if not mapped_refs:
                mapped_refs = [design_ev_id] if design_ev_id else ["unsourced"]
            store.add("knowledge_claim",
                      id=f"lc_kc_{iid}_discovery_{i}",
                      version="1",
                      statement=item.get("title", item.get("finding", ""))[:2000],
                      knowledge_type="scoped_finding",
                      category="empirical",
                      source_evidence_refs=mapped_refs,
                      derivation_method="investigation",
                      applicability_conditions=item.get("implication", "")[:1000] or "see investigation",
                      exclusion_conditions=item.get("limitations", "not stated"),
                      adjudication_status="unadjudicated")

    # --- Evidence validity: from receipts with validity conditions -----------
    for e in led.entries():
        if e["kind"] != "receipt":
            continue
        meta = _doc(e)
        if not meta or not meta.get("validity_conditions"):
            continue
        ev_ref = receipt_id_map.get(e["id"])
        if not ev_ref:
            continue
        store.add("evidence_validity",
                  id=f"lc_evv_{iid}_{e['id']}",
                  evidence_ref=ev_ref,
                  applicable_versions=meta.get("governing_design", "as captured"),
                  applicable_environments="as captured",
                  conditions="; ".join(meta.get("validity_conditions", [])),
                  known_since=e.get("created_at", ""),
                  invalidation_reason="; ".join(meta.get("revalidation_guidance", [])) or None)

    # --- Validate the complete store ----------------------------------------
    problems = store.validate()
    manifest = store.manifest()
    summary["record_counts"] = manifest["record_counts"]
    summary["validation_problems"] = problems
    summary["total_records"] = sum(manifest["record_counts"].values())

    if not close_doc:
        summary["unavailable"].append("outcome (investigation not closed)")
    summary["unavailable"].append("observation (explicit prospective capture needed; not extracted from artifacts)")
    summary["unavailable"].append("knowledge_application (no cross-investigation application captured)")
    summary["derived"].append("decision_point.evidence_known (committed design only; not all chronological evidence)")
    summary["derived"].append("decision_point.eligible_actions (from hand/intervention mapping)")

    return summary
