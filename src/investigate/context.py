"""Deterministic, metadata-only continuation context for an investigation."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePath, PurePosixPath
from typing import Any, Optional

from . import prereg as P
from .ledger import Ledger, canonical_design_json

CONTEXT_FORMAT = "investigate-context/v1"
REF_FORMAT = "investigate-ref/v1"

_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|password|secret)"
    r"\s*[:=]\s*([^\s,;]+)"
)
_SECRET_VALUE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,}|"
    r"sk[-_][A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b"
)
_ABSOLUTE_PATH = re.compile(
    r"(?<![A-Za-z0-9_.-])/(?:home|Users|tmp|var|etc|opt|root)/[^\s,;)]*"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: Any, limit: int = 4000) -> str:
    """Normalize untrusted prose and redact common secret/path shapes."""
    text = "" if value is None else str(value)
    text = _CONTROL.sub(" ", text)
    text = _SECRET_ASSIGNMENT.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
    text = _SECRET_VALUE.sub("[REDACTED]", text)
    text = _ABSOLUTE_PATH.sub("[PATH]", text)
    text = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    return text[:limit]


def _safe_filename(value: Any) -> str:
    name = PurePath(str(value or "").replace("\\", "/")).name
    return clean_text(name, 240)


def _doc(row: Optional[dict], field: str = "doc") -> Optional[dict]:
    if not row:
        return None
    value = row.get(field)
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _prereg_ref(prereg: Optional[dict]) -> Optional[str]:
    return f"preregistration:{prereg['id']}" if prereg else None


def _design_digest(prereg: Optional[dict]) -> Optional[dict]:
    """The canonical design digest of the active pre-registration, published
    on the context so out-of-band verification never has to guess the
    recipe (see ledger.DESIGN_DIGEST_RECIPE)."""
    if not prereg:
        return None
    import json as _json
    doc = _json.loads(prereg["doc"])
    return {
        "prereg_ref": f"preregistration:{prereg['id']}",
        "sha256": hashlib.sha256(
            canonical_design_json(doc).encode()).hexdigest(),
        "algorithm": "sha256(compact-json): see DESIGN_DIGEST_RECIPE",
    }


def select_challenge(ledger: Ledger, prereg: Optional[dict]) -> tuple:
    """Return the challenge for prereg and its binding quality."""
    if not prereg:
        return None, None, "none"
    wanted = _prereg_ref(prereg)
    exact = []
    legacy = []
    for row in ledger.challenges():
        doc = _doc(row)
        if not doc:
            continue
        bound = doc.get("_prereg_ref")
        if bound == wanted:
            exact.append((row, doc))
        elif not bound and row.get("created_at", "") >= prereg.get("created_at", ""):
            legacy.append((row, doc))
    if exact:
        row, doc = exact[-1]
        return row, doc, "explicit"
    if legacy:
        row, doc = legacy[-1]
        return row, doc, "legacy_inferred"
    return None, None, "none"


def select_presentation(ledger: Ledger, prereg: Optional[dict]) -> tuple:
    raw = ledger.meta("presentation")
    if not raw or not prereg:
        return None, "none"
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError:
        return None, "malformed"
    if not isinstance(doc, dict):
        return None, "malformed"
    wanted = _prereg_ref(prereg)
    bound = doc.get("_prereg_ref")
    if bound == wanted:
        # An explicit design binding is necessary but not sufficient: the
        # recommendation must also match the authoritative close and the
        # evidence it was authored against. A new close under the same design
        # (or corrected evidence) makes the stored summary stale.
        bound_close = doc.get("_close_ref")
        if bound_close:
            close_row, _, _ = select_close(ledger, prereg)
            current_close = f"close:{close_row['id']}" if close_row else None
            if current_close != bound_close:
                return None, "stale_close"
        evidence_binding = doc.get("_evidence_binding")
        if isinstance(evidence_binding, dict) and evidence_binding:
            for ref, digest in evidence_binding.items():
                info = classify_source(ledger, str(ref))
                if (info["status"] != "active"
                        or (info["digest"] and digest
                            and info["digest"] != digest)):
                    return None, "stale_evidence"
        return doc, "explicit"
    if bound:
        return None, "stale"
    rows = [e for e in ledger.entries() if e["kind"] == "presentation"]
    if not rows or rows[-1].get("created_at", "") >= prereg.get("created_at", ""):
        return doc, "legacy_inferred"
    return None, "stale"


def select_close(ledger: Ledger, prereg: Optional[dict]) -> tuple:
    """Return the active close for prereg and its binding quality."""
    if not prereg:
        return None, None, "none"
    wanted = _prereg_ref(prereg)
    exact = []
    legacy = []
    for row in ledger.entries():
        if row["kind"] != "close":
            continue
        doc = _doc(row, "notes")
        if not doc or doc.get("superseded_by"):
            continue
        bound = doc.get("prereg_ref")
        if bound == wanted:
            exact.append((row, doc))
        elif not bound and row.get("created_at", "") >= prereg.get("created_at", ""):
            legacy.append((row, doc))
    if exact:
        row, doc = exact[-1]
        return row, doc, "explicit"
    if legacy:
        row, doc = legacy[-1]
        return row, doc, "legacy_inferred"
    return None, None, "none"


def current_records(ledger: Ledger) -> dict:
    prereg = ledger.prereg_latest()
    challenge_row, challenge_doc, challenge_binding = select_challenge(ledger, prereg)
    close_row, close_doc, close_binding = select_close(ledger, prereg)
    presentation, presentation_binding = select_presentation(ledger, prereg)
    return {
        "prereg": prereg,
        "prereg_doc": _doc(prereg),
        "challenge": challenge_row,
        "challenge_doc": challenge_doc,
        "challenge_binding": challenge_binding,
        "close": close_row,
        "close_doc": close_doc,
        "close_binding": close_binding,
        "presentation": presentation,
        "presentation_binding": presentation_binding,
    }


def _budget_state(ledger: Ledger, prereg_doc: Optional[dict]) -> tuple:
    if not prereg_doc:
        return 0.0, 0.0, False
    ceiling = float(
        (prereg_doc.get("budget") or {}).get("max_acquisition_minutes", 0) or 0
    )
    spent = sum(
        float(e.get("value") or 0)
        for e in ledger.entries()
        if e["kind"] == "acquisition_minutes"
    )
    return spent, ceiling, bool(ceiling and spent >= ceiling)


def dispatch_blocker(ledger: Ledger, records: Optional[dict] = None) -> Optional[str]:
    records = records or current_records(ledger)
    close = records["close_doc"]
    if close:
        return f"investigation closed under '{clean_text(close.get('outcome'), 120)}'"
    pr = records["prereg"]
    reason = P.lock_check(
        records["prereg_doc"], records["challenge_doc"],
        pr["status"] if pr else None,
    )
    if reason:
        return reason
    open_gates = ledger.gate_open()
    if open_gates:
        return f"{len(open_gates)} open gate condition(s) before execution"
    _, _, exhausted = _budget_state(ledger, records["prereg_doc"])
    if exhausted:
        return "acquisition budget exhausted"
    return None


def _evidence_identity(meta: dict) -> str:
    """Portable identity for evidence deduplication: use the full relative
    path when available (new records), fall back to basename for legacy
    records. Two files with the same basename in different directories have
    different identities (D3 fix for projection)."""
    raw = meta.get("file", "")
    if "/" in raw or "\\" in raw:
        return raw  # new-style: full relative path is the identity
    return _safe_filename(raw)  # legacy: bare basename


def _active_evidence(ledger: Ledger, gaps: list) -> list:
    active = {}
    malformed = []
    duplicates = set()
    for entry in ledger.entries():
        if entry["kind"] != "evidence":
            continue
        meta = _doc(entry, "notes")
        if meta is None:
            malformed.append(entry["id"])
            continue
        if meta.get("superseded_by"):
            continue
        key = (entry.get("decision") or "", entry.get("arm") or "",
               _evidence_identity(meta))
        if key in active:
            duplicates.add(key)
        active[key] = (entry, meta)
    for entry_id in malformed:
        gaps.append({
            "kind": "malformed_evidence",
            "summary": f"Evidence entry {entry_id} has malformed metadata.",
            "ref": f"evidence:{entry_id}",
        })
    for key in sorted(duplicates):
        gaps.append({
            "kind": "duplicate_active_evidence",
            "summary": f"Multiple active records share evidence identity {key[2]}.",
            "ref": "ledger",
        })
    result = []
    for entry, meta in sorted(active.values(), key=lambda item: item[0]["id"]):
        digest = clean_text(meta.get("source_sha") or meta.get("sha"), 128)
        raw_file = clean_text(meta.get("file"), 240)
        name = _safe_filename(raw_file)
        # Recorded metadata is retained even when the payload file is absent,
        # but availability is reported so consumers never treat a recorded
        # citation as an integrity-verified one. Evidence materializes
        # relative to the investigation root (or an arms/ subdirectory); the
        # projection itself never reads evidence bodies.
        available = False
        if raw_file and not raw_file.startswith(("/", "\\")):
            candidate = PurePosixPath(raw_file.replace("\\", "/"))
            if ".." not in candidate.parts:
                resolved = (ledger.root.parent / candidate).resolve()
                base = ledger.root.parent.resolve()
                available = resolved.is_file() and (
                    resolved == base or resolved.is_relative_to(base)
                )
        item = {
            "ref": f"evidence:{entry['id']}",
            "file": clean_text(raw_file, 240),  # portable relative path
            "available": available,
            "digest": digest or None,
            "type": clean_text(meta.get("type") or "evidence", 120),
            "provenance": clean_text(meta.get("provenance") or "recorded", 500),
        }
        if entry.get("decision"):
            item["decision"] = clean_text(entry["decision"], 120)
        if entry.get("arm"):
            item["arm"] = clean_text(entry["arm"], 120)
        result.append(item)
    return result


def _safe_sources(item: dict) -> list:
    values = item.get("sources") or item.get("refs") or []
    if isinstance(values, str):
        values = [values]
    return [clean_text(v, 240) for v in values if clean_text(v, 240)][:12]


def _evidence_index(ledger: Ledger) -> tuple:
    """Index every evidence entry: id -> (meta, superseded), filename -> ids."""
    index = {}
    by_file = {}
    for entry in ledger.entries():
        if entry["kind"] != "evidence":
            continue
        meta = _doc(entry, "notes")
        if meta is None:
            continue
        index[entry["id"]] = (meta, bool(meta.get("superseded_by")))
        name = _safe_filename(meta.get("file"))
        if name:
            by_file.setdefault(name, []).append(entry["id"])
    return index, by_file


def _evidence_digest(meta: dict) -> Optional[str]:
    return clean_text(meta.get("source_sha") or meta.get("sha"), 128) or None


def classify_source(ledger: Ledger, ref: str) -> dict:
    """One authoritative resolver: active, historical, ambiguous, or missing.

    Filename-based evidence citations are canonicalized to ``evidence:<id>``
    when exactly one record matches; ambiguity is reported, never guessed.
    """
    ref = clean_text(ref, 240)
    if not ref:
        return {"status": "missing", "ref": ref, "digest": None}
    if ref == "presentation":
        doc, binding = select_presentation(ledger, ledger.prereg_latest())
        status = "active" if doc and binding not in ("stale", "malformed") else "missing"
        return {"status": status, "ref": ref, "digest": None}
    if ":" not in ref:
        return {"status": "missing", "ref": ref, "digest": None}
    kind, value = ref.split(":", 1)
    digit = value.isdigit()
    if kind == "preregistration" and digit:
        row = ledger.prereg_get(int(value))
        if row:
            latest = ledger.prereg_latest()
            status = "active" if latest and row["id"] == latest["id"] else "historical"
            return {"status": status, "ref": ref, "digest": None}
    elif kind == "challenge" and digit:
        row = ledger.challenge_get(int(value))
        if row:
            current, _, _ = select_challenge(ledger, ledger.prereg_latest())
            status = "active" if current and row["id"] == current["id"] else "historical"
            return {"status": status, "ref": ref, "digest": None}
    elif kind in {"gathered", "gate"} and digit:
        rows = ledger.gather_all() if kind == "gathered" else ledger.gate_all()
        if any(r["id"] == int(value) for r in rows):
            return {"status": "active", "ref": ref, "digest": None}
    elif kind in {"close", "direct_execution", "external_execution",
                  "receipt"} and digit:
        row = ledger.entry_get(int(value))
        if row and row["kind"] == kind:
            doc = _doc(row, "notes") or {}
            status = "historical" if doc.get("superseded_by") else "active"
            return {"status": status, "ref": ref, "digest": None}
    elif kind == "evidence":
        index, by_file = _evidence_index(ledger)
        if digit and int(value) in index:
            meta, superseded = index[int(value)]
            return {"status": "historical" if superseded else "active",
                    "ref": f"evidence:{int(value)}", "digest": _evidence_digest(meta)}
        name = _safe_filename(value)
        if name:
            ids = by_file.get(name, [])
            active = [i for i in ids if not index[i][1]]
            if len(active) == 1:
                meta, _ = index[active[0]]
                return {"status": "active", "ref": f"evidence:{active[0]}",
                        "digest": _evidence_digest(meta)}
            if len(active) > 1:
                return {"status": "ambiguous", "ref": ref, "digest": None}
            if ids:
                return {"status": "historical", "ref": f"evidence:{ids[-1]}",
                        "digest": _evidence_digest(index[ids[-1]][0])}
    return {"status": "missing", "ref": ref, "digest": None}


def _receipt_records(ledger: Ledger) -> list[dict]:
    """Parsed receipt metadata from ledger entries, in entry order.

    Receipts record claims, and (since capture grounding) the ladder rung
    they ground, the conditions the claims hold under, what would warrant
    revalidation, the committed design they were produced under, and the
    execution that produced them. The entry carries the semantics so
    derivation never needs to read the artifact.
    """
    out = []
    for e in ledger.entries():
        if e["kind"] != "receipt":
            continue
        try:
            meta = json.loads(e["notes"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        meta["entry_id"] = e["id"]
        out.append(meta)
    return out


def _external_executions(ledger: Ledger) -> list[dict]:
    """Parsed external-execution metadata, in entry order: full argv,
    actor, return code, rung tag, provenance vocabulary, design binding."""
    out = []
    for e in ledger.entries():
        if e["kind"] != "external_execution":
            continue
        try:
            meta = json.loads(e["notes"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        meta["entry_id"] = e["id"]
        out.append(meta)
    return out


def _grounding(ledger: Ledger, prereg: Optional[dict],
               presentation: Optional[dict], gaps: list) -> dict:
    """Derive ladder grounding from captured records — mechanically, with
    the three execution states kept distinct.

    ATTEMPTED (any recorded execution) < COMPLETED (return code 0) <
    SATISFIED (a receipt with claims reconciles — by typed reference,
    matching design binding, and compatible rung — to a completed
    execution). A rung is ``done`` only at the third level. Design
    binding is checked against the ACTIVE committed design: a rung tag
    from a superseded design version, or with no binding at all, never
    grounds anything — it raises a gap so the operator can re-bind
    deliberately. Receipt-to-execution validation is the shared
    reconciliation module (used identically by the close-time audit), so
    the projection and the audit cannot disagree about completion.
    """
    from . import reconciliation as R
    active_ref = (f"preregistration:{prereg['id']}"
                  if prereg and prereg.get("id") is not None else None)
    receipts = _receipt_records(ledger)
    execs = _external_executions(ledger)

    states: dict[int, dict] = {}

    def bind_check(meta: dict, kind: str) -> Optional[str]:
        """Design binding gate via the shared module; appends the gap and
        returns the verdict string if grounding must be withheld."""
        binding = R.rung_binding_check(meta, kind, active_ref)
        if binding:
            gaps.append({
                "kind": binding[0],
                "summary": binding[1],
                "ref": f"{kind}:{meta['entry_id']}",
            })
            return binding[0]
        return None

    # receipts first: they carry the claims (the SATISFIED level)
    for r in receipts:
        rung = r.get("ladder_rung")
        if rung is None:
            continue
        verdict = bind_check(r, "receipt")
        if verdict:
            continue
        ok, _exec, failure = R.receipt_execution_check(ledger, r, active_ref)
        if ok:
            exec_ref = r.get("execution_ref")
            states[rung] = {"state": "done",
                            "note": f"grounded by receipt:{r['entry_id']} "
                                    f"(execution {exec_ref})"}
        elif failure:
            gaps.append({
                "kind": failure[0],
                "summary": failure[1],
                "ref": f"receipt:{r['entry_id']}",
            })

    # external executions: COMPLETED work, one level short of satisfied
    rungs_with_receipts = {r.get("ladder_rung") for r in receipts
                           if r.get("ladder_rung") is not None}
    for m in execs:
        rung = m.get("ladder_rung")
        if rung is None:
            continue
        verdict = bind_check(m, "external_execution")
        if verdict:
            continue
        if m.get("returncode") != 0:
            gaps.append({
                "kind": "rung_attempt_failed",
                "summary": f"external execution {m['entry_id']} tagged "
                           f"rung {rung} exited {m.get('returncode')} — "
                           "an attempt, not a completion; the rung stays "
                           "open",
                "ref": f"external_execution:{m['entry_id']}",
            })
            continue
        if rung not in states:
            states[rung] = {"state": "executed",
                            "note": f"completed by "
                                    f"external_execution:{m['entry_id']} "
                                    f"(rc=0); no receipt reconciles its "
                                    f"evidence yet"}
        if rung not in rungs_with_receipts:
            gaps.append({
                "kind": "rung_executed_without_evidence",
                "summary": f"rung {rung} was completed (execution "
                           f"{m['entry_id']}, rc=0) but no receipt or "
                           "evidence record captures what it established "
                           "— the evidence obligation is still open",
                "ref": f"external_execution:{m['entry_id']}",
            })
    # validity conditions are part of the claim: a receipt that states
    # claims without them is flagged live, not only at close
    for r in receipts:
        if r.get("claims") and not r.get("validity_conditions"):
            gaps.append({
                "kind": "claims_without_validity",
                "summary": f"receipt {r['entry_id']} records claims with "
                           "no validity conditions — the conditions under "
                           "which they hold are part of the claim",
                "ref": f"receipt:{r['entry_id']}",
            })
    return states


def _knowledge_claims(ledger: Ledger) -> list:
    """The investigation's own recorded knowledge claims, active versions.

    This is the fresh-session recovery surface: a cold agent reading only
    the continuation context must be able to learn what this investigation
    established — statement, applicability and exclusion conditions, and
    the evidence refs each claim cites — without file access. Superseded
    versions are listed by their replacement (supersedes link), never
    dropped silently.
    """
    out = []
    for e in ledger.entries():
        if e["kind"] != "knowledge_claim":
            continue
        meta = _doc(e, "notes") or {}
        if meta.get("superseded_by"):
            continue
        if meta.get("duplicate_of"):
            # REMYX-442: a reconciled duplicate is audit evidence, not
            # active knowledge — listing it here would double-count the
            # same finding for a fresh session.
            continue
        out.append({
            "ref": f"knowledge_claim:{e['id']}",
            "version": meta.get("version"),
            "knowledge_type": clean_text(meta.get("knowledge_type"), 80),
            "category": clean_text(meta.get("category"), 80) or None,
            "statement": clean_text(meta.get("statement"), 2000),
            "applicability_conditions":
                clean_text(meta.get("applicability_conditions"), 1000) or None,
            "exclusion_conditions":
                clean_text(meta.get("exclusion_conditions"), 1000) or None,
            "established_scope":
                clean_text(meta.get("established_scope"), 1000) or None,
            "authority_class": clean_text(meta.get("authority_class"), 80) or None,
            "sources": [clean_text(str(s), 240)
                        for s in meta.get("source_refs", [])],
            "supersedes": clean_text(str(meta.get("supersedes")), 240) or None,
        })
    return out


def _reusable_findings(ledger: Ledger, presentation: Optional[dict],
                       gaps: list) -> list:
    if not presentation and not _receipt_records(ledger):
        return []
    findings = []

    def classified_sources(item: dict, where: str) -> tuple:
        """Classify every citation; partial grounding is flagged, never silent."""
        sources = _safe_sources(item)
        resolved = []
        invalid = []
        for source in sources:
            info = classify_source(ledger, source)
            if info["status"] in ("active", "historical"):
                resolved.append(info["ref"])
            else:
                invalid.append(source)
        if invalid or not resolved:
            label = item.get("title") or item.get("learned") or "untitled"
            detail = "; ".join(f"'{clean_text(s, 120)}' is "
                               f"{classify_source(ledger, s)['status']}"
                               for s in invalid) or "no resolvable sources"
            gaps.append({
                "kind": "ungrounded_presentation_item",
                "summary": clean_text(
                    f"{where} '{label}' has invalid citations: {detail}.",
                    1000),
                "ref": "presentation",
            })
        return resolved, invalid

    for item in (presentation or {}).get("discoveries", []):
        if not isinstance(item, dict):
            continue
        sources, invalid = classified_sources(item, "Presentation item")
        if not sources:
            continue
        finding = {
            "kind": clean_text(item.get("kind") or "finding", 80),
            "title": clean_text(item.get("title") or "Finding", 300),
            "finding": clean_text(item.get("finding"), 3000),
            "implication": clean_text(item.get("implication"), 1500),
            "sources": sources,
        }
        if invalid:
            finding["flagged"] = "partial_citations"
            finding["invalid_sources"] = invalid
        findings.append(finding)
    for item in (presentation or {}).get("reused_knowledge", []):
        if not isinstance(item, dict):
            continue
        sources, invalid = classified_sources(item, "Reused knowledge")
        if not sources:
            continue
        finding = {
            "kind": "reused_knowledge",
            "title": clean_text(item.get("learned") or "Reused knowledge", 300),
            "finding": clean_text(item.get("learned"), 3000),
            "implication": clean_text(item.get("applied"), 1500),
            "sources": sources,
        }
        if invalid:
            finding["flagged"] = "partial_citations"
            finding["invalid_sources"] = invalid
        findings.append(finding)
    # Receipt-derived findings: claims recorded at capture time, routed
    # through the SAME source-classification logic as presentation items
    # (availability, digest, supersession) — receipt findings do not get a
    # trust bypass. Citations are typed: the receipt cites as receipt:<id>,
    # any execution source as external_execution:<id>. Validity conditions
    # and revalidation guidance are assessed independently — a receipt can
    # state one without the other, and each absence is flagged on its own.
    for r in _receipt_records(ledger):
        claims = r.get("claims") or []
        if not claims:
            continue
        typed_ref = f"receipt:{r['entry_id']}"
        info = classify_source(ledger, typed_ref)
        sources, invalid = [], []
        if info["status"] in ("active", "historical"):
            sources.append(info["ref"])
        else:
            invalid.append(typed_ref)
        exec_ref = r.get("execution_ref")
        if exec_ref:
            exec_info = classify_source(ledger, exec_ref)
            if exec_info["status"] in ("active", "historical"):
                sources.append(exec_info["ref"])
            else:
                invalid.append(exec_ref)
        finding = {
            "kind": "receipt_finding",
            "title": clean_text(claims[0], 300),
            "finding": clean_text(" ".join(claims), 3000),
            "sources": sources,
        }
        if r.get("validity_conditions"):
            finding["validity_conditions"] = [
                clean_text(c, 1000) for c in r["validity_conditions"] if c]
        if r.get("revalidation_guidance"):
            finding["revalidation_guidance"] = [
                clean_text(c, 1000) for c in r["revalidation_guidance"] if c]
        # independent flags: neither implies the other
        if not finding.get("validity_conditions"):
            finding["flagged"] = "no_validity_conditions"
        if not finding.get("revalidation_guidance"):
            finding["flagged"] = (
                "no_validity_conditions_and_no_revalidation_guidance"
                if finding.get("flagged")
                else "no_revalidation_guidance")
        if invalid:
            finding["flagged"] = "partial_citations"
            finding["invalid_sources"] = invalid
            gaps.append({
                "kind": "ungrounded_presentation_item",
                "summary": clean_text(
                    f"Receipt finding '{finding['title']}' has invalid "
                    f"record citations: {', '.join(invalid)}.", 1000),
                "ref": typed_ref,
            })
        findings.append(finding)
    return findings[:16]


def _not_executed(prereg_doc: Optional[dict], presentation: Optional[dict],
                  grounded_states: dict, has_close: bool, gaps: list) -> list:
    if not prereg_doc:
        return []
    statuses = {}
    for status in (presentation or {}).get("ladder_status", []):
        if not isinstance(status, dict) or "fidelity" not in status:
            continue
        statuses[status["fidelity"]] = status
    # Mechanical grounding supplies statuses only where the presentation
    # is silent (explicit presentation statuses keep priority), and only
    # for records that passed the design-binding and completion gates.
    for rung, info in grounded_states.items():
        if not statuses.get(rung) or not statuses[rung].get("state"):
            statuses[rung] = dict(info)
    ladder = prereg_doc.get("experiment_ladder") or []
    valid_fidelities = {step.get("fidelity") for step in ladder
                        if isinstance(step, dict)}
    for fidelity in sorted(set(statuses) - valid_fidelities, key=str):
        gaps.append({
            "kind": "ungrounded_ladder_status",
            "summary": f"Presentation names fidelity {fidelity} outside the active ladder.",
            "ref": "presentation",
        })
    if has_close:
        # At close the capture state is final: a rung still ungrounded is
        # either unexecuted or executed outside the recorded channels — an
        # honest unknown, exposed rather than resolved.
        ungrounded = [s["fidelity"] for s in ladder if isinstance(s, dict)
                      and s.get("fidelity") not in statuses]
        if ungrounded:
            gaps.append({
                "kind": "capture_ungrounded_rungs",
                "summary": f"Ladder rung(s) {ungrounded} have no grounding "
                           f"record at close — unexecuted, or executed "
                           f"outside the recorded channels.",
                "ref": None,
            })
    pending = []
    for step in ladder:
        if not isinstance(step, dict):
            continue
        fidelity = step.get("fidelity")
        status = statuses.get(fidelity, {})
        state = clean_text(status.get("state") or "unknown", 80).lower()
        if state == "done":
            continue
        item = {
            "fidelity": fidelity,
            "description": clean_text(step.get("description"), 4000),
            "est_cost": clean_text(step.get("est_cost"), 240),
            "state": state,
        }
        note = status.get("note") or status.get("blocked_by")
        if note:
            item["note"] = clean_text(note, 1000)
        pending.append(item)
    return pending


def _presentation_summary(presentation: Optional[dict]) -> Optional[dict]:
    summary = (presentation or {}).get("decision_summary")
    if not isinstance(summary, dict):
        return None
    result = {}
    for key in ("headline", "one_liner", "recommendation", "carried_forward"):
        if summary.get(key):
            result[key] = clean_text(summary[key], 2000)
    return result or None


def _revision(ledger: Ledger) -> dict:
    def high(table: str) -> int:
        row = ledger.db.execute(f"SELECT COALESCE(MAX(id), 0) n FROM {table}").fetchone()
        return int(row["n"])
    return {
        "preregistration": high("prereg"),
        "challenge": high("challenges"),
        "gathered": high("gather"),
        "gate": high("gate"),
        "entry": high("entries"),
        "hand": high("hands"),
    }


def build_context(ledger: Ledger) -> dict:
    """Build the read-only, deterministic continuation projection."""
    records = current_records(ledger)
    prereg = records["prereg"]
    prereg_doc = records["prereg_doc"]
    presentation = records["presentation"]
    gaps = []

    for kind in ("challenge", "close", "presentation"):
        binding = records[f"{kind}_binding"]
        if binding == "legacy_inferred":
            gaps.append({
                "kind": "legacy_binding",
                "summary": f"Current {kind} predates explicit pre-registration binding.",
                "ref": kind if kind == "presentation" else None,
            })
        elif binding == "malformed" or binding.startswith("stale"):
            detail = {
                "stale": "not bound to the active pre-registration",
                "stale_close": "authored against a superseded close record",
                "stale_evidence": "cited evidence changed after authoring",
            }.get(binding, binding)
            gaps.append({
                "kind": f"{binding}_{kind}",
                "summary": f"The stored {kind} is {detail}.",
                "ref": kind,
            })

    for gate in ledger.gate_open():
        gaps.append({
            "kind": "open_gate",
            "summary": clean_text(gate["text"], 1000),
            "ref": f"gate:{gate['id']}",
        })

    close_row = records["close"]
    close_doc = records["close_doc"]
    if close_doc and close_doc.get("limitations"):
        gaps.append({
            "kind": "close_limitation",
            "summary": clean_text(close_doc["limitations"], 4000),
            "ref": f"close:{close_row['id']}",
        })

    evidence = _active_evidence(ledger, gaps)
    grounded_states = _grounding(ledger, prereg, presentation, gaps)
    # Close-time capture gaps recorded by the shared-core audit surface in
    # every later projection (missing capture must be visible, never
    # silently absent). The audit and live grounding share one gap
    # taxonomy, so propagation dedupes by (kind, ref) — the audit's record
    # is historical, the live derivation is current, and a gap appears once.
    existing = {(g["kind"], g.get("ref")) for g in gaps}
    for gap in (close_doc or {}).get("capture_audit", {}).get("gaps", []):
        if isinstance(gap, dict) and gap.get("kind"):
            # dedupe on the audit gap's own record ref — the live
            # derivation carries the same (kind, ref) pairs
            key = (gap["kind"], gap.get("ref"))
            if key in existing:
                continue
            existing.add(key)
            gaps.append({
                "kind": gap["kind"],
                "summary": clean_text(gap.get("summary"), 1000),
                "ref": gap.get("ref"),
                "recorded_at": f"close:{close_row['id']}" if close_row else None,
            })
    not_executed = _not_executed(prereg_doc, presentation, grounded_states,
                                 bool(close_doc), gaps)
    blocker = dispatch_blocker(ledger, records)
    challenge_doc = records["challenge_doc"]
    if not prereg:
        lifecycle = "gathering"
    elif challenge_doc and challenge_doc.get("verdict") == "overturned":
        lifecycle = "redesign_required"
    elif close_doc:
        lifecycle = "closed"
    elif prereg["status"] != "locked" or not challenge_doc:
        lifecycle = "designing"
    elif ledger.gate_open():
        lifecycle = "locked_gated"
    else:
        executed = bool(ledger.db.execute(
            "SELECT 1 FROM hands WHERE created_at>=? LIMIT 1", (prereg["created_at"],)
        ).fetchone()) or any(
            e["kind"] in {"evidence", "direct_execution",
                          "external_execution", "score"}
            and e.get("created_at", "") >= prereg.get("created_at", "")
            for e in ledger.entries()
        )
        lifecycle = "investigating" if executed else "ready_to_execute"

    current_decision = None
    if close_doc:
        current_decision = {
            "ref": f"close:{close_row['id']}",
            "outcome": clean_text(close_doc.get("outcome"), 240),
            "decision": clean_text(close_doc.get("decision"), 3000),
            "rationale": clean_text(close_doc.get("rationale"), 6000),
            "limitations": clean_text(close_doc.get("limitations"), 4000),
            "binding": records["close_binding"],
        }

    next_experiment = None
    candidate = (presentation or {}).get("next_experiment")
    if isinstance(candidate, dict):
        next_experiment = {
            key: clean_text(candidate[key], 1500)
            for key in ("title", "rung", "est_cost", "precondition")
            if candidate.get(key) is not None
        }

    challenge_ref = (f"challenge:{records['challenge']['id']}"
                     if records["challenge"] else None)
    prereg_ref = _prereg_ref(prereg)
    close_ref = current_decision["ref"] if current_decision else None
    presentation_ref = "presentation" if presentation else None
    knowledge_claims = _knowledge_claims(ledger)
    read_first = [ref for ref in (close_ref, presentation_ref, prereg_ref, challenge_ref)
                  if ref]
    read_first.extend(item["ref"] for item in evidence[:4])
    read_first.extend(item["ref"] for item in knowledge_claims)
    read_on_demand = [f"gathered:{g['id']}" for g in ledger.gather_all()]
    read_on_demand.extend(f"gate:{g['id']}" for g in ledger.gate_all())
    read_on_demand.extend(item["ref"] for item in evidence[4:])

    spent, ceiling, exhausted = _budget_state(ledger, prereg_doc)
    reusable_findings = _reusable_findings(ledger, presentation, gaps)
    context = {
        "format": CONTEXT_FORMAT,
        "source": {
            "revision": _revision(ledger),
            "digest": None,
        },
        "investigation": {
            "investigation_id": ledger.investigation_id(),
            "schema_version": ledger.schema_version(),
            "question": clean_text(ledger.meta("question"), 2000),
            "active_preregistration": prereg_ref,
            "design_digest": _design_digest(prereg),
            "active_challenge": challenge_ref,
            "challenge_binding": records["challenge_binding"],
            "presentation_binding": records["presentation_binding"],
        },
        "lifecycle": {
            "state": lifecycle,
            "cleared_to_dispatch": blocker is None,
            "blocker": clean_text(blocker, 1000) if blocker else None,
        },
        "current_decision": current_decision,
        "presentation_summary": _presentation_summary(presentation),
        "active_evidence": evidence,
        "validation_gaps": [
            {k: v for k, v in gap.items() if v is not None} for gap in gaps
        ],
        "not_executed": not_executed,
        "next_experiment": next_experiment,
        "reusable_findings": reusable_findings,
        "knowledge_claims": knowledge_claims,
        "read_first": read_first,
        "read_on_demand": read_on_demand,
        "counts": {
            "gathered": len(ledger.gather_all()),
            "arms": len(ledger.arms()),
            "hands": ledger.db.execute("SELECT COUNT(*) c FROM hands").fetchone()["c"],
            "entries": len(ledger.entries()),
            "active_evidence": len(evidence),
            "open_gates": len(ledger.gate_open()),
            "knowledge_claims": len(knowledge_claims),
        },
        "budget": {
            "recorded_acquisition_minutes": spent,
            "max_acquisition_minutes": ceiling or None,
            "exhausted": exhausted,
        },
    }
    # Use the shared recompute_digest for idempotent hashing
    recompute_digest(context)
    return context


def recompute_digest(context: dict) -> None:
    """Recompute the canonical digest after modifying the context.

    Resets the digest field to None before hashing so that the same
    context always produces the same digest (idempotent). Uses the
    SAME serialization rules as build_context().
    """
    context["source"]["digest"] = None  # reset before hashing
    canonical = json.dumps(context, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    context["source"]["digest"] = hashlib.sha256(canonical.encode()).hexdigest()


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return json.dumps(str(value), ensure_ascii=False)


def render_yaml(value: Any) -> str:
    """Emit the JSON-compatible context as deterministic YAML 1.2."""
    lines = []

    def emit(obj: Any, indent: int) -> None:
        pad = "  " * indent
        if isinstance(obj, dict):
            if not obj:
                lines.append(pad + "{}")
                return
            for key, item in obj.items():
                if isinstance(item, (dict, list)):
                    if not item:
                        lines.append(f"{pad}{key}: {'{}' if isinstance(item, dict) else '[]'}")
                    else:
                        lines.append(f"{pad}{key}:")
                        emit(item, indent + 1)
                else:
                    lines.append(f"{pad}{key}: {_yaml_scalar(item)}")
        elif isinstance(obj, list):
            if not obj:
                lines.append(pad + "[]")
                return
            for item in obj:
                if isinstance(item, (dict, list)):
                    lines.append(pad + "-")
                    emit(item, indent + 1)
                else:
                    lines.append(f"{pad}- {_yaml_scalar(item)}")
        else:
            lines.append(pad + _yaml_scalar(obj))

    emit(value, 0)
    return "\n".join(lines) + "\n"


def _md(value: Any) -> str:
    text = clean_text(value).replace("\n", " ")
    text = text.replace("\\", "\\\\").replace("`", "'")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for char in "[]()#*_!|":
        text = text.replace(char, "\\" + char)
    return text


def render_markdown(context: dict) -> str:
    """Render a compact agent entry point from the context model."""
    digest = context["source"]["digest"]
    revision = json.dumps(context["source"]["revision"], sort_keys=True,
                          separators=(",", ":"))
    lines = [
        f"<!-- {CONTEXT_FORMAT} digest={digest} revision={revision} -->",
        "# Investigation handoff",
        "",
        f"**Question:** {_md(context['investigation']['question'])}",
        f"**State:** `{_md(context['lifecycle']['state'])}`",
    ]
    blocker = context["lifecycle"].get("blocker")
    if blocker:
        lines.append(f"**Dispatch:** blocked — {_md(blocker)}")
    else:
        lines.append("**Dispatch:** cleared")

    lines += [
        "",
        "## Investigation metadata",
        f"- **Active pre-registration:** `{_md(context['investigation'].get('active_preregistration') or 'none')}`",
        f"- **Active challenge:** `{_md(context['investigation'].get('active_challenge') or 'none')}`",
        f"- **Challenge binding:** {_md(context['investigation']['challenge_binding'])}",
        f"- **Presentation binding:** {_md(context['investigation']['presentation_binding'])}",
        "- **Counts:** " + ", ".join(
            f"{_md(key)}={_md(context['counts'][key])}"
            for key in ("gathered", "arms", "hands", "entries",
                        "active_evidence", "open_gates")
        ),
        "- **Budget:** "
        f"{_md(context['budget']['recorded_acquisition_minutes'])} recorded acquisition-minutes / "
        f"{_md(context['budget']['max_acquisition_minutes'] or 'unbounded')} maximum; "
        f"exhausted={_md(context['budget']['exhausted'])}",
    ]

    decision = context.get("current_decision")
    lines += ["", "## Current decision"]
    if decision:
        lines += [
            f"- **Outcome:** {_md(decision['outcome'])}",
            f"- **Decision:** {_md(decision['decision'])}",
            f"- **Rationale:** {_md(decision['rationale'])}",
        ]
        if decision.get("limitations"):
            lines.append(f"- **Limitations:** {_md(decision['limitations'])}")
        lines.append(f"- **Authority:** `{_md(decision['ref'])}` ({_md(decision['binding'])})")
    else:
        lines.append("No pre-committed close decision has been recorded.")

    summary = context.get("presentation_summary")
    if summary:
        lines += ["", "## Decision summary"]
        for key in ("headline", "one_liner", "recommendation", "carried_forward"):
            if summary.get(key):
                lines.append(f"- **{key.replace('_', ' ').title()}:** {_md(summary[key])}")

    lines += ["", "## Active evidence"]
    if context["active_evidence"]:
        for item in context["active_evidence"]:
            digest_text = f", digest `{_md(item['digest'])}`" if item.get("digest") else ""
            missing = "" if item.get("available", True) else " — ⚠ file not present (recorded only)"
            lines.append(
                f"- `{_md(item['ref'])}` — {_md(item['file'])} "
                f"({_md(item['type'])}, {_md(item['provenance'])}{digest_text}){missing}"
            )
    else:
        lines.append("No active evidence is recorded.")

    lines += ["", "## Reusable findings"]
    FLAG_LABELS = {
        "partial_citations": "partial citations",
        "no_validity_conditions": "no validity conditions stated",
        "no_revalidation_guidance": "no revalidation guidance stated",
        "no_validity_conditions_and_no_revalidation_guidance":
            "no validity conditions or revalidation guidance stated",
    }
    if context["reusable_findings"]:
        for item in context["reusable_findings"]:
            refs = ", ".join(f"`{_md(ref)}`" for ref in item["sources"])
            flag = (f" ⚠ {FLAG_LABELS[item['flagged']]}"
                    if item.get("flagged") in FLAG_LABELS else "")
            lines.append(f"- **{_md(item['title'])}:** {_md(item['finding'])}{flag}")
            if item.get("implication"):
                lines.append(f"  - Implication: {_md(item['implication'])}")
            if item.get("validity_conditions"):
                lines.append("  - Holds when: " + "; ".join(
                    _md(c) for c in item["validity_conditions"]))
            if item.get("revalidation_guidance"):
                lines.append("  - Revalidate when: " + "; ".join(
                    _md(c) for c in item["revalidation_guidance"]))
            lines.append(f"  - Sources: {refs}")
    else:
        lines.append("No grounded reusable findings are recorded.")

    lines += ["", "## Validation gaps"]
    if context["validation_gaps"]:
        for gap in context["validation_gaps"]:
            ref = f" (`{_md(gap['ref'])}`)" if gap.get("ref") else ""
            lines.append(f"- **{_md(gap['kind'])}:** {_md(gap['summary'])}{ref}")
    else:
        lines.append("No validation gaps are recorded.")

    lines += ["", "## Work not executed"]
    if context["not_executed"]:
        for item in context["not_executed"]:
            note = f" — {_md(item['note'])}" if item.get("note") else ""
            lines.append(
                f"- Fidelity `{_md(item['fidelity'])}` — **{_md(item['state'])}:** "
                f"{_md(item['description'])} (cost: {_md(item['est_cost'])}){note}"
            )
    else:
        lines.append("No unexecuted ladder work is recorded.")

    if context.get("next_experiment"):
        lines += ["", "## Next experiment"]
        for key, value in context["next_experiment"].items():
            lines.append(f"- **{key.replace('_', ' ').title()}:** {_md(value)}")

    lines += ["", "## Reading order"]
    lines.append("Read first: " + ", ".join(
        f"`{_md(ref)}`" for ref in context["read_first"]
    ))
    if context["read_on_demand"]:
        lines.append("Read on demand: " + ", ".join(
            f"`{_md(ref)}`" for ref in context["read_on_demand"]
        ))
    # Compiled prior knowledge (when the compiler has been invoked)
    if context.get("prior_knowledge"):
        from .compiler import render_compiled_markdown
        lines.append(render_compiled_markdown(context["prior_knowledge"]).rstrip())

    lines += [
        "",
        "Resolve a stable reference with `investigate context --ref <ref>`. "
        "This file is generated; the ledger remains authoritative.",
    ]
    return "\n".join(lines) + "\n"


def render_context(context: dict, format_name: str) -> str:
    if format_name == "json":
        return json.dumps(context, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if format_name == "yaml":
        return render_yaml(context)
    if format_name == "markdown":
        return render_markdown(context)
    raise ValueError(f"unsupported context format: {format_name}")


def resolve_ref(ledger: Ledger, ref: str) -> dict:
    """Resolve one stable ref through an explicit metadata allowlist."""
    context = build_context(ledger)
    record = None
    if ref == "ledger":
        record = {"counts": context["counts"], "source": context["source"]}
    elif ref == "presentation":
        record = {
            "summary": context.get("presentation_summary"),
            "reusable_findings": context["reusable_findings"],
            "not_executed": context["not_executed"],
            "next_experiment": context.get("next_experiment"),
        }
    elif ":" in ref:
        kind, value = ref.split(":", 1)
        if kind == "preregistration" and value.isdigit():
            row = ledger.prereg_get(int(value))
            doc = _doc(row)
            if row and doc:
                record = {
                    "status": row["status"],
                    "question": clean_text(doc.get("question"), 2000),
                    "alternatives": [
                        {"name": clean_text(a.get("name"), 240),
                         "description": clean_text(a.get("description"), 1000)}
                        for a in doc.get("alternatives", []) if isinstance(a, dict)
                    ],
                    "critical_unknowns": [clean_text(v, 1000)
                                          for v in doc.get("critical_unknowns", [])],
                    "experiment_ladder": [
                        {k: clean_text(step.get(k), 1000) if k != "fidelity"
                         else step.get(k)
                         for k in ("fidelity", "description", "est_cost")}
                        for step in doc.get("experiment_ladder", [])
                        if isinstance(step, dict)
                    ],
                    "budget": {
                        key: doc.get("budget", {}).get(key)
                        for key in ("max_acquisition_minutes", "max_wall_hours")
                        if isinstance(doc.get("budget"), dict)
                        and isinstance(doc["budget"].get(key), (int, float))
                    },
                    "stopping_outcomes": [
                        {"label": clean_text(o.get("label"), 240),
                         "decision": clean_text(o.get("decision"), 2000)}
                        for o in (doc.get("stopping_rule") or {}).get("outcomes", [])
                        if isinstance(o, dict)
                    ],
                }
        elif kind == "challenge" and value.isdigit():
            row = ledger.challenge_get(int(value))
            doc = _doc(row)
            if row and doc:
                record = {
                    key: clean_text(doc[key], 4000)
                    for key in ("verdict", "reasoning", "composition_question",
                                "strongest_alternative", "_prereg_ref")
                    if doc.get(key) is not None
                }
        elif kind == "gathered" and value.isdigit():
            row = next((g for g in ledger.gather_all() if g["id"] == int(value)), None)
            if row:
                record = {"kind": clean_text(row["kind"], 120),
                          "ref": clean_text(row["ref"], 1000),
                          "note": clean_text(row.get("note"), 3000)}
        elif kind == "gate" and value.isdigit():
            row = next((g for g in ledger.gate_all() if g["id"] == int(value)), None)
            if row:
                record = {"text": clean_text(row["text"], 2000),
                          "source": clean_text(row.get("source"), 240),
                          "resolved": bool(row["resolved"]),
                          "resolution_note": clean_text(row.get("resolution_note"), 2000)}
        elif kind == "close" and value.isdigit():
            row = ledger.entry_get(int(value))
            doc = _doc(row, "notes") if row and row["kind"] == "close" else None
            if doc:
                record = {key: clean_text(doc[key], 6000)
                          for key in ("outcome", "decision", "rationale", "limitations",
                                      "prereg_ref", "superseded_by")
                          if doc.get(key) is not None}
        elif kind == "knowledge_claim" and value.isdigit():
            # The citation graph behind a close must resolve: a claim cited
            # by an outcome is reachable metadata, not a high-risk record.
            row = ledger.entry_get(int(value))
            doc = _doc(row, "notes") if row and row["kind"] == "knowledge_claim" else None
            if doc:
                record = {
                    "version": doc.get("version"),
                    "knowledge_type": clean_text(doc.get("knowledge_type"), 80),
                    "statement": clean_text(doc.get("statement"), 4000),
                    "applicability_conditions":
                        clean_text(doc.get("applicability_conditions"), 2000) or None,
                    "exclusion_conditions":
                        clean_text(doc.get("exclusion_conditions"), 2000) or None,
                    "established_scope":
                        clean_text(doc.get("established_scope"), 2000) or None,
                    "sources": [clean_text(str(s), 240)
                                for s in doc.get("source_refs", [])],
                    "superseded_by": clean_text(str(doc.get("superseded_by")), 240)
                                     or None,
                    "supersedes": clean_text(str(doc.get("supersedes")), 240) or None,
                }
        elif kind == "observation" and value.isdigit():
            # Measurement metadata only (property, value, conditions,
            # instrument, provenance, intervention ref) — no bodies, no
            # commands; the same contract as the rest of context output.
            row = ledger.entry_get(int(value))
            doc = _doc(row, "notes") if row and row["kind"] == "observation" else None
            if doc:
                state = ("voided (" + clean_text(doc.get("void_reason"), 500) + ")"
                         if doc.get("voided_by")
                         else "superseded by " + clean_text(
                             str(doc.get("superseded_by")), 240)
                         if doc.get("superseded_by") else "active")
                record = {
                    "measured_property": clean_text(doc.get("measured_property"), 500),
                    "value": doc.get("value"),
                    "conditions": clean_text(doc.get("conditions"), 2000),
                    "instrument": clean_text(doc.get("instrument"), 1000),
                    "provenance": clean_text(doc.get("provenance"), 500),
                    "established_scope":
                        clean_text(doc.get("established_scope"), 2000) or None,
                    "intervention_ref":
                        clean_text(doc.get("intervention_ref"), 240) or None,
                    "supersedes": clean_text(str(doc.get("supersedes")), 240) or None,
                    "state": state,
                }
        elif kind == "evidence":
            index, _ = _evidence_index(ledger)
            entry_id = int(value) if value.isdigit() else None
            if entry_id is None:
                info = classify_source(ledger, ref)
                entry_id = (int(info["ref"].split(":", 1)[1])
                            if info["status"] in ("active", "historical") else None)
            if entry_id in index:
                meta, superseded = index[entry_id]
                record = {
                    "ref": f"evidence:{entry_id}",
                    "file": _safe_filename(meta.get("file")),
                    "digest": _evidence_digest(meta),
                    "type": clean_text(meta.get("type") or "evidence", 120),
                    "provenance": clean_text(meta.get("provenance") or "recorded", 500),
                    "superseded": superseded,
                }
            elif not value.isdigit():
                return {"format": REF_FORMAT, "ref": clean_text(ref, 240),
                        "omitted": True,
                        "reason": "ambiguous or unknown evidence filename; use evidence:<entry-id>"}
    if record is None:
        return {"format": REF_FORMAT, "ref": clean_text(ref, 240),
                "omitted": True,
                "reason": "unsupported, missing, or high-risk reference"}
    return {"format": REF_FORMAT, "ref": clean_text(ref, 240), "record": record}
