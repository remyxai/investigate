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


def _design_at_time(led, design_ev_ids: dict, timestamp: str,
                    iid: str) -> Optional[str]:
    """Return the LC evidence id of the committed design that was active
    at the given timestamp. The active design is the latest locked prereg
    whose locked_at ≤ timestamp. Returns None if no design was locked yet."""
    best = None
    for p in led.preregs():
        if p.get("status") != "locked":
            continue
        lock_time = p.get("locked_at") or p.get("created_at", "")
        if lock_time and lock_time <= timestamp and p["id"] in design_ev_ids:
            if best is None or lock_time > (best[1] or ""):
                best = (p["id"], lock_time)
    if best is None:
        return None
    return design_ev_ids[best[0]]


_LIFECYCLE_EDGES = ("superseded_by", "duplicate_of")


def _supersession_only_gain(existing: dict, staged: dict) -> bool:
    """lifecycle exception: the only difference is the staged record
    GAINING a superseded_by edge over a destination record that carries
    none — an observation correction or a cross-investigation supersession
    materializing over a record the destination already holds. An existing
    record that already carries a DIFFERENT edge is a competing lifecycle
    assertion, never this case, and must conflict.

    REMYX-442: the same exception covers duplicate_of — a reconciled
    duplicate capture gaining its marker over a destination copy exported
    before reconciliation. Identical semantics: audit history preserved,
    the marker is the only change, active-knowledge consumers filter."""
    for edge in _LIFECYCLE_EDGES:
        if staged.get(edge) and not existing.get(edge):
            others = [e for e in _LIFECYCLE_EDGES if e != edge]
            if any(existing.get(o) or staged.get(o) for o in others):
                return False
            a = {k: v for k, v in existing.items() if k != edge}
            b = {k: v for k, v in staged.items() if k != edge}
            return a == b
    return False


def _rewrite_record_file(directory: Path, rtype: str, updated: dict) -> None:
    """Replace exactly one record line in <rtype>s.jsonl.

    The LC store is append-only through the Contract API by design; this
    is the single narrowly-defined lifecycle mutation: an existing
    observation or knowledge_claim record gaining its superseded_by edge
    after a correction or cross-investigation supersession materializes
    post-export. Everything else about the record is byte-identical
    (validated by the caller via _supersession_only_gain) and the
    prospective gate validates the result before publication.
    """
    path = directory / f"{rtype}s.jsonl"
    lines = path.read_text().splitlines()
    out = []
    hit = 0
    for line in lines:
        if line.strip():
            rec = json.loads(line)
            if rec.get("id") == updated["id"]:
                out.append(json.dumps(updated))
                hit += 1
                continue
        out.append(line)
    if hit != 1:
        raise RuntimeError(
            f"lifecycle rewrite expected exactly one {rtype} record "
            f"{updated['id']}, found {hit}")
    path.write_text("\n".join(out) + "\n")


def export_to_lc(root: Path, dest: Path,
                 include_bundles: Optional[list[Path]] = None) -> dict:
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
    # Stage the export in a throwaway store, then reconcile into the
    # destination only when the result is conflict-free. Staging preserves
    # the exporter's intra-export read-after-write behavior exactly (it
    # always sees a fresh store, same as a first export), while the
    # destination is never partially mutated by a conflicting run.
    import tempfile
    _stage_dir = Path(tempfile.mkdtemp(prefix="lc_export_stage_"))
    store = Contract(_stage_dir, create=True)
    _dest_store = Contract(dest, create=True)
    iid = led.investigation_id() or "unknown"
    summary = {"investigation_id": iid, "unavailable": [], "derived": []}

    def _add(rtype: str, **fields) -> Optional[str]:
        nonlocal store
        rid = fields.get("id")
        existing = store.get(rtype, rid) if rid else None
        if existing is not None:
            # Stage-side idempotence: an auto-discovered bundle can import
            # THIS investigation's own exported records (e.g. an
            # application referencing one of this store's claims), which
            # then collide with the ledger-derived records. Identical
            # content is one record, not a duplicate; divergence is a
            # conflict recorded for the reconcile gate.
            if existing == {"record_type": rtype, **fields}:
                return rid
            # Lifecycle exception, stage-side: the imported copy predates a
            # supersession the ledger has since recorded (a corrected claim
            # superseding its own superseding version — the W#3 v1->v2->v3
            # correction chain). The only difference may be the ledger-
            # derived record GAINING a superseded_by edge; the ledger is
            # the authoritative lifecycle state, so it replaces the staged
            # import in the throwaway staging store. Anything else still
            # conflicts. Symmetric with the destination-side carve-out in
            # the reconcile block below.
            if (rtype in ("observation", "knowledge_claim")
                    and _supersession_only_gain(
                        {k: v for k, v in existing.items()
                         if k != "record_type"}, fields)):
                _rewrite_record_file(_stage_dir, rtype,
                                     {"record_type": rtype, **fields})
                store = Contract(_stage_dir, create=True)
                summary.setdefault("applied_supersessions", []).append(
                    f"{rid} -> {fields['superseded_by']}")
                return rid
            summary.setdefault("conflicts", []).append(
                f"{rtype}/{rid}: two different records under one id during "
                "staging")
            return rid
        store.add(rtype, **{k: v for k, v in fields.items()})
        return rid

    # --- Import referenced knowledge from external bundles ------------------
    # When include_bundles is supplied, records from those LC stores are
    # copied into the destination store BEFORE this investigation's records.
    # This resolves cross-investigation claim refs: investigation B's
    # application can reference investigation A's exact claim version, and
    # the combined store validates cleanly without suppressing dangling refs.
    #
    # Cross-investigation supersession : a ledger claim may
    # supersede an external claim by stable LC id. The edge is applied to
    # the IMPORTED copy of the predecessor during import — a narrowly
    # defined lifecycle operation, validated below. The source bundle on
    # disk is never modified; general conflict protection (#25) is not
    # relaxed: an imported predecessor already superseded by a DIFFERENT
    # claim is an import error, not an overwrite.
    ext_supersedes = {}  # external claim id -> this investigation's claim id
    for e in led.entries():
        if e["kind"] != "knowledge_claim":
            continue
        meta = _doc(e)
        sup = meta.get("supersedes") if meta else None
        if isinstance(sup, str) and sup.startswith("lc_kc_"):
            ext_supersedes[sup] = f"lc_kc_{iid}_{e['id']}"
    imported_records = 0
    for bundle_path in (include_bundles or []):
        try:
            ext_store = Contract(bundle_path)
            for rtype in ("evidence", "observation", "intervention",
                          "decision_point", "knowledge_claim",
                          "knowledge_application", "outcome",
                          "adjudication", "evidence_validity"):
                for rec in ext_store.all(rtype):
                    if rtype == "knowledge_claim" \
                            and rec["id"] in ext_supersedes:
                        by_lc = ext_supersedes[rec["id"]]
                        prior_by = rec.get("superseded_by")
                        if prior_by and prior_by != by_lc:
                            summary.setdefault("import_errors", []).append(
                                f"knowledge_claim/{rec['id']}: source bundle "
                                f"already supersedes it with {prior_by}; "
                                f"refusing to overwrite with {by_lc}")
                            continue
                        if prior_by != by_lc:
                            rec = {**rec, "superseded_by": by_lc}
                            summary.setdefault(
                                "applied_supersessions", []).append(
                                f"{rec['id']} -> {by_lc}")
                    existing = store.get(rtype, rec["id"])
                    if existing is not None:
                        # Compare contents: identical = skip; conflicting = error
                        if existing == rec:
                            continue
                        summary.setdefault("import_errors", []).append(
                            f"{rtype}/{rec['id']}: conflicting record with "
                            f"same ID already exists in the store")
                        continue
                    try:
                        _add(rtype, **{k: v for k, v in rec.items()
                                            if k != "record_type"})
                        imported_records += 1
                    except Exception as e:
                        summary.setdefault("import_errors", []).append(
                            f"{rtype}/{rec.get('id')}: {str(e)[:120]}")
                        pass  # duplicate IDs from re-import are silently skipped
        except Exception as e:
            summary.setdefault("import_errors", []).append(str(e)[:200])
    if imported_records:
        summary["imported_external_records"] = imported_records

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
        _add("evidence",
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
    # Now write with superseded_by already resolved (all IDs are known)
    for e in led.entries():
        if e["kind"] != "evidence":
            continue
        meta = _doc(e)
        if not meta:
            continue
        lc_id = ev_id_map[e["id"]]
        sup_id = meta.get("superseded_by")
        superseded_lc = ev_id_map.get(sup_id) if sup_id else None
        _add("evidence",
                  id=lc_id,
                  investigation_id=iid,
                  kind=_evidence_kind(meta.get("type", "")),
                  ref=f"sha256:{meta.get('sha', meta.get('source_sha', 'unknown'))}",
                  description=f"{meta.get('type', 'evidence')}: {meta.get('file', 'unknown')}",
                  registered_by="investigate",
                  registered_at=e.get("created_at", ""),
                  **({"superseded_by": superseded_lc} if superseded_lc else {}))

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
        _add("evidence",
                  id=lc_id,
                  investigation_id=iid,
                  kind="receipt",
                  ref=f"sha256:{meta.get('evidence_sha', 'unknown')}",
                  description=f"Receipt: {'; '.join(meta.get('claims', [])[:2])}",
                  registered_by="investigate",
                  registered_at=e.get("created_at", ""))

    # --- Interventions: hands -----------------------------------------------
    # Historical design binding: prefer the RECORDED binding (from the
    # dispatch_started entry's notes) over timestamp inference. The
    # dispatch_started marker carries the governing design that was
    # active when the dispatch was initiated.
    iv_id_map = {}
    for hand in led.db.execute("SELECT * FROM hands ORDER BY id"):
        hand = dict(hand)
        lc_id = f"lc_iv_{iid}_hand_{hand['id']}"
        iv_id_map[hand["decision"]] = lc_id
        parsed = json.loads(hand.get("parsed") or "{}") if hand.get("parsed") else {}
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
        # Look for a recorded design binding on the dispatch marker
        hand_time = hand.get("created_at", "")
        gov_design = None
        for entry in led.entries():
            if entry["kind"] == "dispatch_started" and entry.get("decision") == hand["decision"]:
                marker = _doc(entry)
                if marker and marker.get("governing_design"):
                    try:
                        pr_num = int(marker["governing_design"].split(":")[-1])
                        gov_design = design_ev_ids.get(pr_num)
                    except (ValueError, IndexError):
                        pass
                break
        # Fall back to timestamp-based resolution
        if not gov_design:
            gov_design = _design_at_time(led, design_ev_ids, hand_time, iid)
        _add("intervention",
                  id=lc_id,
                  investigation_id=iid,
                  name=f"hand on arm '{hand['arm']}'",
                  intended_purpose=f"Decision {hand['decision']}",
                  fidelity=0,
                  execution_status=exec_status,
                  actual_result=result if exec_status == "executed" else {"status": "unknown"},
                  actual_cost={"wall_seconds": hand.get("wall_seconds")},
                  execution_provenance="tool_attested",
                  governing_design=gov_design,
                  created_at=hand_time,
                  outcome_available_at=hand_time)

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
        _add("intervention",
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
        # Only the committed design ACTIVE AT THIS DECISION'S TIME is
        # genuinely known context — not the latest design overall
        d_time = d.get("created_at", "")
        gov_at_time = _design_at_time(led, design_ev_ids, d_time, iid)
        evidence_known = [gov_at_time] if gov_at_time else []
        if not evidence_known:
            # No committed design existed at decision time. A bare
            # placeholder STRING dangles in reference validation; an
            # empty list violates the contract's required-and-non-empty
            # rule. The LC-idiomatic form is the unknown marker (same
            # convention as downstream_outcome's not_yet): required-
            # satisfying, and skipped by reference checks.
            evidence_known = [{"status": "no_evidence_registered"}]
        # Eligible actions: preserve what was actually recorded.
        # For dispatched decisions, the hand's intervention is the action.
        # For decide-apply decisions (knowledge application), no eligible
        # actions were formally proposed — the decision was about whether
        # to APPLY prior knowledge, not about which intervention to run.
        # We record evidence_known as the decision context. The contract
        # requires a non-empty list; the design evidence is the genuine
        # context under which the application decision was made.
        if d["id"] in iv_id_map:
            eligible = [iv_id_map[d["id"]]]
        else:
            # Decide-apply: no intervention was formally proposed.
            # Use the unknown marker (LC spec now permits this).
            eligible = {"status": "not_exposed"}
        selected = iv_id_map.get(d["id"], {"status": "unknown"})
        _add("decision_point",
                  id=lc_id,
                  investigation_id=iid,
                  sequence=d.get("id", 0) if isinstance(d.get("id"), int) else 0,
                  objective=d.get("label", "unknown"),
                  evidence_known=evidence_known,
                  uncertainty_summary=f"Decision {d['id']} under investigation",
                  eligible_actions=eligible,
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
        # Map outcome status honestly — the close label alone does not
        # establish HOW the conclusion was reached. Only preserve what
        # the close record actually states.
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
        # Basis: preserve only what the close record actually states.
        # "measured" requires the close to carry evidence AND no
        # evidence_warning. Otherwise the basis is honestly unknown —
        # the disposition label alone doesn't establish how the
        # conclusion was reached.
        evidence_basis = close_doc.get("evidence_basis", "")
        has_evidence = (evidence_basis and "0 active" not in evidence_basis)
        if close_doc.get("evidence_warning"):
            basis = "review"
        elif has_evidence:
            basis = "measured"
        else:
            basis = "undetermined"  # honestly undetermined — not "measured"
        _add("outcome",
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
            _add("adjudication",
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
            # preserving typed references (evidence:<id>, receipt:<id>).
            # Unresolved refs are reported, never substituted.
            sources = item.get("sources") or item.get("refs") or []
            mapped_refs = []
            unresolved = []
            for src in sources:
                if isinstance(src, str) and ":" in src:
                    kind_prefix, _, num = src.partition(":")
                    try:
                        src_id = int(num)
                        if kind_prefix in ("evidence",) and src_id in ev_id_map:
                            mapped_refs.append(ev_id_map[src_id])
                        elif kind_prefix in ("receipt",) and src_id in receipt_id_map:
                            mapped_refs.append(receipt_id_map[src_id])
                        else:
                            unresolved.append(src)
                    except ValueError:
                        unresolved.append(src)
                elif isinstance(src, str):
                    unresolved.append(src)
            if unresolved:
                summary.setdefault("unresolved_refs", []).extend(unresolved)
            if not mapped_refs:
                # Honestly report as unsourced — do NOT substitute the
                # design evidence for missing finding support
                summary.setdefault("unsourced_claims", []).append(
                    item.get("title", "untitled")[:80])
                continue  # skip this claim rather than fabricate a ref
            _add("knowledge_claim",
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
        _add("evidence_validity",
                  id=f"lc_evv_{iid}_{e['id']}",
                  evidence_ref=ev_ref,
                  applicable_versions=meta.get("governing_design", "as captured"),
                  applicable_environments="as captured",
                  conditions="; ".join(meta.get("validity_conditions", [])),
                  known_since=e.get("created_at", ""),
                  invalidation_reason="; ".join(meta.get("revalidation_guidance", [])) or None)

    # --- Observations: explicitly captured measurements ----------------------
    obs_entries = [e for e in led.entries() if e["kind"] == "observation"]
    obs_id_map = {}
    # Two passes: superseded_by must resolve to the replacement's LC id,
    # which is only knowable after every observation id is assigned.
    for e in obs_entries:
        if _doc(e):
            obs_id_map[e["id"]] = f"lc_obs_{iid}_{e['id']}"
    for e in obs_entries:
        meta = _doc(e)
        if not meta:
            continue
        lc_id = obs_id_map[e["id"]]
        # Map intervention_ref to LC intervention id
        iv_ref = meta.get("intervention_ref")
        lc_iv = None
        if iv_ref:
            try:
                ref_parts = iv_ref.split(":")
                ref_id = int(ref_parts[-1])
                lc_iv = iv_id_map.get(f"exec_{ref_id}") or iv_id_map.get(ref_id)
            except (ValueError, IndexError):
                pass
        # Correction lifecycle : a superseded observation is
        # preserved with its forward link — the LC accessor excludes it
        # from the active evidence set (filter include_superseded=False)
        # while historical support/replay still reaches it.
        sup_ref = meta.get("superseded_by")
        sup_lc = None
        if sup_ref:
            _kind, _, _num = str(sup_ref).rpartition(":")
            if _num.isdigit() and int(_num) in obs_id_map:
                sup_lc = obs_id_map[int(_num)]
        _add("observation",
                  id=lc_id,
                  investigation_id=iid,
                  intervention_id=lc_iv or {"status": "unknown"},
                  measured_property=meta.get("measured_property", "unknown"),
                  value=meta.get("value"),
                  conditions=meta.get("conditions", ""),
                  instrument=meta.get("instrument", "unknown"),
                  provenance=meta.get("provenance", "directly_observed"),
                  created_at=e.get("created_at", ""),
                  **({"established_scope": meta["established_scope"]}
                     if meta.get("established_scope") else {}),
                  **({"superseded_by": sup_lc} if sup_lc else {}))
        # Void lifecycle : the voided observation stays exported
        # (claims may cite it historically; dropping it would dangle their
        # source refs) and the invalidation rides the existing
        # evidence_validity semantics. The LC-side active filter does not
        # exclude void-marked observations — investigate enforces the
        # active set at claim capture; the LC gap is documented on
        #pending a schema decision.
        if meta.get("voided_by"):
            # Temporal integrity: known_since is when the INVALIDATION
            # became known — the observation_void event's timestamp, NOT
            # the original observation's creation time. Using the latter
            # would let historical replay see an invalidation before the
            # void existed.
            voided_at = e.get("created_at", "")
            vb_kind, _, vb_num = str(meta["voided_by"]).rpartition(":")
            if vb_kind == "observation_void" and vb_num.isdigit():
                void_entry = led.entry_get(int(vb_num))
                if void_entry is not None:
                    voided_at = void_entry.get("created_at", voided_at)
            _add("evidence_validity",
                      id=f"lc_evv_{iid}_{e['id']}v",
                      evidence_ref=lc_id,
                      applicable_versions="as captured",
                      applicable_environments="as captured",
                      conditions=f"voided: {meta.get('void_reason', '')}",
                      known_since=voided_at,
                      invalidation_reason=meta.get("void_reason", "voided"))

    # --- Knowledge claims: explicitly captured findings ----------------------
    claim_id_map = {}
    for e in led.entries():
        if e["kind"] != "knowledge_claim":
            continue
        meta = _doc(e)
        if not meta:
            continue
        lc_id = f"lc_kc_{iid}_{e['id']}"
        claim_id_map[e["id"]] = lc_id
    # Two-pass for supersession (collect all IDs first)
    for e in led.entries():
        if e["kind"] != "knowledge_claim":
            continue
        meta = _doc(e)
        if not meta:
            continue
        lc_id = claim_id_map[e["id"]]
        sup = meta.get("superseded_by")
        sup_lc = claim_id_map.get(sup) if sup else None
        # Cross-investigation edge adoption : when this
        # investigation's claim is itself superseded in another
        # investigation's combined export (an imported copy carrying
        # superseded_by), a re-export here must not resurrect it as
        # active. The staged imported record wins — validated add-only:
        # a ledger-recorded superseded_by of its own that DIFFERS from
        # the imported one falls through to _add's conflict gate.
        if sup_lc is None:
            staged = store.get("knowledge_claim", lc_id)
            if staged is not None and staged.get("superseded_by"):
                sup_lc = staged["superseded_by"]
        # Map source refs to LC ids
        source_lc = []
        for ref in meta.get("source_refs", []):
            if isinstance(ref, str) and ":" in ref:
                kind_prefix, _, num = ref.partition(":")
                try:
                    ref_id = int(num)
                    if kind_prefix == "observation" and ref_id in obs_id_map:
                        source_lc.append(obs_id_map[ref_id])
                    elif kind_prefix == "evidence" and ref_id in ev_id_map:
                        source_lc.append(ev_id_map[ref_id])
                    elif kind_prefix == "receipt" and ref_id in receipt_id_map:
                        source_lc.append(receipt_id_map[ref_id])
                    else:
                        source_lc.append(ref)
                except ValueError:
                    source_lc.append(ref)
            elif isinstance(ref, int):
                if ref in obs_id_map:
                    source_lc.append(obs_id_map[ref])
                elif ref in ev_id_map:
                    source_lc.append(ev_id_map[ref])
        if not source_lc:
            summary.setdefault("unsourced_claims", []).append(
                meta.get("statement", "")[:60])
            continue
        _add("knowledge_claim",
                  id=lc_id,
                  version=str(meta.get("version", 1)),
                  statement=meta.get("statement", "")[:2000],
                  knowledge_type=meta.get("knowledge_type", "scoped_finding"),
                  source_evidence_refs=source_lc,
                  derivation_method="investigation",
                  applicability_conditions=meta.get("applicability_conditions", ""),
                  exclusion_conditions=meta.get("exclusion_conditions", ""),
                  adjudication_status=meta.get("adjudication_status", "unadjudicated"),
                  **({"category": meta["category"]} if meta.get("category") else {}),
                  **({"authority_class": meta["authority_class"]} if meta.get("authority_class") else {}),
                  **({"authority_ref": meta["authority_ref"]} if meta.get("authority_ref") else {}),
                  **({"established_scope": meta["established_scope"]} if meta.get("established_scope") else {}),
                  **({"claim_scope": meta["claim_scope"]} if meta.get("claim_scope") else {}),
                  **({"duplicate_of": claim_id_map.get(meta["duplicate_of"])}
                     if meta.get("duplicate_of") else {}),
                  # local supersedes resolves to this export's claim id;
                  # external supersedes is the stable LC identity verbatim
                  # (resolved by include-bundles; unresolved targets are
                  # reported after emission)
                  **({"supersedes": claim_id_map[meta["supersedes"]]}
                     if meta.get("supersedes") and meta["supersedes"] in claim_id_map else {}),
                  **({"supersedes": meta["supersedes"]}
                     if isinstance(meta.get("supersedes"), str)
                     and meta["supersedes"].startswith("lc_kc_") else {}),
                  **({"superseded_by": sup_lc} if sup_lc else {}))

    # External supersedes that resolved nowhere: the predecessor is in
    # neither this export nor any include-bundle. Publication is blocked
    # by the contract's dangling-supersedes validation (exit 3); this
    # diagnostic names the fix for the operator.
    for ext_id, by_lc in ext_supersedes.items():
        if store.get("knowledge_claim", ext_id) is None:
            summary.setdefault("unresolved_supersessions", []).append(
                f"{by_lc}: supersedes {ext_id}, which is not present in "
                f"this export or any include-bundle; pass the predecessor "
                f"investigation's store via --include-bundle")

    # --- Knowledge applications: which claim influenced which decision -------
    for e in led.entries():
        if e["kind"] != "knowledge_application":
            continue
        meta = _doc(e)
        if not meta:
            continue
        # Resolve claim ref: local entry ID or stable LC identity
        claim_ref = meta.get("claim_ref") or meta.get("claim_entry")
        claim_lc = None
        if isinstance(claim_ref, int) or (isinstance(claim_ref, str) and claim_ref.isdigit()):
            claim_lc = claim_id_map.get(int(claim_ref))
        elif isinstance(claim_ref, str) and claim_ref.startswith("lc_"):
            # Cross-investigation: the ref IS already a stable LC identity
            claim_lc = claim_ref
        # Resolve target decision: local or LC identity
        target = meta.get("target_decision", "")
        target_dp = dp_id_map.get(target)
        if not target_dp and target.startswith("lc_"):
            target_dp = target
        if not target_dp:
            # No local or external DP resolves — report the gap honestly
            summary.setdefault("unresolved_applications", []).append(
                f"application {e['id']}: decision {target!r} not resolvable "
                f"(record the decision explicitly with 'investigate apply')")
            continue
        # For cross-investigation claims, the ref is external — we record
        # it verbatim in the application record. The contract's validation
        # will flag it as dangling within THIS store, which is expected
        # and correct (the claim lives in another store). We suppress
        # this specific validation failure in the summary.
        is_cross = meta.get("cross_investigation", False)
        if not claim_lc:
            summary.setdefault("unresolved_applications", []).append(
                f"application {e['id']}: claim ref {claim_ref!r} not resolved")
            continue
        _add("knowledge_application",
                  id=f"lc_ka_{iid}_{e['id']}",
                  knowledge_claim_id=claim_lc,
                  knowledge_claim_version=str(meta.get("claim_version", 1)),
                  target_decision_id=target_dp,
                  applicability_assessment=meta.get("applicability_assessment", "uncertain"),
                  applicability_rationale=meta.get("applicability_rationale", ""),
                  action_influenced=meta.get("action_influenced", {"status": "unknown"}),
                  revalidation_required=meta.get("revalidation_required", ""))

    # --- Validate the staged store (field-level problems surface early) -----
    # NOTE: the authoritative validation is the prospective COMBINED
    # destination check at reconcile time; these staged-store problems are
    # reported for diagnosis but do not double-count (the reconcile gate
    # re-reports on the combined view).
    problems = store.validate()
    manifest = store.manifest()
    # Staged-store diagnostics are RETAINED SEPARATELY and are NOT
    # authoritative: a staged record may reference a historical record
    # that exists only in the destination, so standalone validation can
    # legitimately fail on an export that the COMBINED view proves fine.
    # summary["validation_problems"] is written once, by the prospective
    # combined check at reconcile time (the store we would actually
    # publish), and is what drives the nonzero exit.
    summary["staged_validation_problems"] = problems
    summary["staged_record_counts"] = manifest["record_counts"]
    summary["total_records"] = sum(manifest["record_counts"].values())

    if not close_doc:
        summary["unavailable"].append("outcome (investigation not closed)")
    # Report what's genuinely unavailable vs captured
    obs_count = sum(1 for e in led.entries() if e["kind"] == "observation")
    claim_count = sum(
        1 for e in led.entries()
        if e["kind"] == "knowledge_claim"
        and not (_doc(e) or {}).get("duplicate_of"))
    app_count = sum(1 for e in led.entries() if e["kind"] == "knowledge_application")
    if obs_count == 0:
        summary["unavailable"].append("observation (none captured — use 'investigate observe')")
    if claim_count == 0 and not any(isinstance(presentation, dict) and presentation.get("discoveries") for _ in [None]):
        summary["unavailable"].append("knowledge_claim (none captured — use 'investigate claim')")
    if app_count == 0:
        summary["unavailable"].append("knowledge_application (none captured — use 'investigate apply')")
    summary["derived"].append("decision_point.evidence_known (committed design only; not all chronological evidence)")
    summary["derived"].append("decision_point.eligible_actions (from hand/intervention mapping)")

    # Reconcile stage → destination. A same-id record whose content
    # diverged means the ledger changed under a stable id; committing new
    # records that REFERENCE the preserved old content would publish a
    # claim over the wrong measurement (structural validation can't catch
    # that). Conflict => the destination is left untouched and the export
    # reports status "conflict" (the CLI exits nonzero).
    _LC_RECORD_TYPES = ("evidence", "observation", "intervention",
                        "decision_point", "knowledge_claim",
                        "knowledge_application", "outcome", "adjudication",
                        "evidence_validity")
    conflict_free = True
    if summary.get("import_errors"):
        # External-bundle import failures mean the staged store is missing
        # records the export's own references may point at — publishing
        # over that hole would harden a gap into the knowledge store.
        conflict_free = False
    # Lifecycle updates: a destination observation or
    # knowledge_claim whose ONLY difference is gaining a superseded_by
    # edge (a correction captured after export, or a cross-investigation
    # supersession materializing) is a lifecycle update, not a content
    # conflict. Collected here and applied to the PROSPECTIVE copy below —
    # the real destination is never touched unless the prospective store
    # validates clean.
    lifecycle_updates: list[tuple[str, dict]] = []
    for rtype in _LC_RECORD_TYPES:
        for rec in store.all(rtype):
            existing = _dest_store.get(rtype, rec["id"])
            if existing is None:
                continue  # appended below, after the full scan
            if existing == rec:
                summary["unchanged"] = summary.get("unchanged", 0) + 1
            elif (rtype in ("observation", "knowledge_claim")
                    and _supersession_only_gain(existing, rec)):
                lifecycle_updates.append((rtype, rec))
            else:
                summary.setdefault("conflicts", []).append(
                    f"{rtype}/{rec['id']}: exported content differs from "
                    "the existing record with the same id; existing record "
                    "preserved")
                conflict_free = False
    # Stage-side conflicts (two different records under one id during
    # staging) are recorded by the _add gate before this scan; they must
    # drive the same nonzero-exit conflict status — an export that could
    # not publish cleanly must never report success.
    if summary.get("conflicts"):
        conflict_free = False
    if lifecycle_updates:
        summary["lifecycle_updates"] = [r["id"] for _t, r in lifecycle_updates]
    # Normative gate BEFORE commit — against the PROSPECTIVE COMBINED
    # destination, not the staged store alone. A staged record may
    # legitimately reference an existing destination record (historical
    # references), and staged records may resolve dangling refs in
    # destination records; validating either side alone would lie in both
    # directions. Implementation: copy the destination, apply any
    # lifecycle updates TO THE COPY, append the pending records, validate
    # the copy. (No transaction framework — just validate the store we
    # would actually publish; the destination stays untouched until the
    # copy proves clean, so a conflicting or invalid run leaves it
    # byte-identical.)
    prospective_dir = None
    try:
        import shutil as _sh
        if any(_dest_store.all(t) for t in _LC_RECORD_TYPES):
            prospective_dir = Path(tempfile.mkdtemp(prefix="lc_prospective_"))
            for rtype in _LC_RECORD_TYPES:
                src_file = Path(dest) / _dest_store._path(rtype).name
                if src_file.exists():
                    (prospective_dir / src_file.name).write_text(
                        src_file.read_text())
            if lifecycle_updates:
                # lifecycle updates are validated against the prospective
                # copy FIRST; publication applies them to the real
                # destination only after the gate below passes
                for rtype, rec in lifecycle_updates:
                    existing = _dest_store.get(rtype, rec["id"])
                    edge = next(e for e in _LIFECYCLE_EDGES if rec.get(e))
                    _rewrite_record_file(
                        prospective_dir, rtype,
                        {**existing, edge: rec[edge]})
            prospective = Contract(prospective_dir)
        else:
            prospective = store  # fresh destination == staged store
        if prospective is not store:
            for rtype in _LC_RECORD_TYPES:
                for rec in store.all(rtype):
                    if _dest_store.get(rtype, rec["id"]) is None:
                        prospective.add(rtype, **{k: v for k, v in rec.items()
                                                  if k != "record_type"})
        stage_problems = prospective.validate()
    finally:
        if prospective_dir is not None:
            _sh.rmtree(prospective_dir, ignore_errors=True)
    # AUTHORITATIVE: the combined-destination view is the only writer of
    # summary["validation_problems"] (empty list = the published store is
    # clean) — resolved historical references must not produce a nonzero
    # exit after a successful combined commit.
    summary["validation_problems"] = stage_problems
    if stage_problems:
        conflict_free = False
    if conflict_free:
        # Publish: lifecycle updates land on the real destination ONLY
        # now — after the prospective store validated clean. Any earlier
        # exit path (conflict, import error, validation problem) leaves
        # the destination byte-identical.
        if lifecycle_updates:
            for rtype, rec in lifecycle_updates:
                existing = _dest_store.get(rtype, rec["id"])
                edge = next(e for e in _LIFECYCLE_EDGES if rec.get(e))
                _rewrite_record_file(
                    dest, rtype,
                    {**existing, edge: rec[edge]})
            # the destination files changed under the store handle
            _dest_store = Contract(dest, create=True)
        for rtype in _LC_RECORD_TYPES:
            for rec in store.all(rtype):
                if _dest_store.get(rtype, rec["id"]) is None:
                    _dest_store.add(rtype, **{k: v for k, v in rec.items()
                                              if k != "record_type"})
        summary["committed"] = True
        summary["status"] = "ok"
    else:
        summary["committed"] = False
        summary["status"] = "conflict"
    # The counts that matter are the DESTINATION's (what a consumer will
    # actually see), not the staged projection.
    dest_manifest = _dest_store.manifest()
    summary["record_counts"] = dest_manifest["record_counts"]
    summary["total_records"] = sum(dest_manifest["record_counts"].values())
    import shutil
    shutil.rmtree(_stage_dir, ignore_errors=True)

    return summary
