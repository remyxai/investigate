"""Local knowledge registry — scan, index, and query accumulated knowledge.

No hosted service, no vector DB, no embeddings. The registry is a derived
index built by scanning explicitly authorized directories for Learning
Contract stores. It makes accumulated knowledge discoverable without
requiring engineers to remember which investigation contains a relevant
finding.

This is CANDIDATE RETRIEVAL, not validated applicability or completed
context compilation. Omission of irrelevant knowledge is a valid outcome.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Optional


LC_RECORD_TYPES = ("evidence", "observation", "intervention", "decision_point",
                   "knowledge_claim", "knowledge_application", "outcome",
                   "adjudication", "evidence_validity")


def _is_lc_store(directory: Path) -> bool:
    """Check if a directory looks like an LC store (has JSONL record files)."""
    if not directory.is_dir():
        return False
    return any((directory / f"{rt}s.jsonl").exists() for rt in LC_RECORD_TYPES)


def _load_records(directory: Path, rtype: str,
                  stats: Optional[dict] = None) -> list[dict]:
    """Load all records of a type from an LC store.

    Rejects symlinked record files that escape the store directory.
    Unparseable lines are dropped and COUNTED in ``stats['dropped']``
    when a stats dict is supplied — malformed content must never enter
    retrieval, and its removal must not be silent either."""
    path = directory / f"{rtype}s.jsonl"
    if not path.exists():
        return []
    # Reject symlinks pointing outside the store
    if path.is_symlink():
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(directory.resolve()):
                if stats is not None:
                    stats["symlinked_record_files"] = (
                        stats.get("symlinked_record_files", 0) + 1)
                return []  # symlink escape
        except (ValueError, OSError):
            return []
    records = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                if stats is not None:
                    stats["dropped"] = stats.get("dropped", 0) + 1
                continue
    return records


def _safe_path(path: Path, authorized_roots: list[Path]) -> bool:
    """Check that a path is within an authorized root and not a symlink escape."""
    resolved = path.resolve()
    # Reject symlinks that escape authorized roots
    for root in authorized_roots:
        root_resolved = root.resolve()
        if resolved == root_resolved or resolved.is_relative_to(root_resolved):
            return True
    return False


def _derive_investigation_id(rec: dict) -> str:
    """Derive the investigation_id from a record.

    Priority: (1) explicit investigation_id field, (2) parsed from the
    record's own id (lc_*_<inv_id>_<entry>), (3) 'unknown'.
    This handles records that don't carry investigation_id (e.g.
    knowledge_claim, evidence_validity in actual exports).
    """
    iid = rec.get("investigation_id")
    if iid and iid != "unknown":
        return iid
    # Parse from record ID: lc_<type>_<inv_id>_<entry_id>
    rec_id = rec.get("id", "")
    if isinstance(rec_id, str) and rec_id.startswith("lc_"):
        parts = rec_id.split("_")
        # Pattern: lc_<type>_inv_<hex>_<entry>
        # Find the 'inv_' segment
        for i, p in enumerate(parts):
            if p == "inv" and i + 1 < len(parts):
                # inv_<hex> is the investigation id
                return f"inv_{parts[i+1]}"
    return "unknown"


def index_store(store_path: Path,
                stats: Optional[dict] = None) -> list[dict]:
    """Build index entries for a single LC store.

    A combined store (containing records from multiple investigations)
    produces one entry PER originating investigation, not one entry
    for the whole store. Investigation ownership is derived from
    explicit fields or from the record ID pattern (which embeds the
    investigation_id in actual exports).
    """
    # Group all records by their investigation_id
    by_investigation: dict[str, dict] = {}
    # Also collect evidence_validity records separately for association
    ev_validity_records = _load_records(store_path, "evidence_validity", stats)
    for rtype in LC_RECORD_TYPES:
        for rec in _load_records(store_path, rtype, stats):
            iid = _derive_investigation_id(rec)
            if iid not in by_investigation:
                by_investigation[iid] = {"claims": [], "has_outcome": False,
                                         "has_claims": False, "has_interventions": False,
                                         "record_counts": {}}
            inv = by_investigation[iid]
            inv["record_counts"][rtype] = inv["record_counts"].get(rtype, 0) + 1
            if rtype == "outcome":
                inv["has_outcome"] = True
                inv.setdefault("question", rec.get("empirical_result", "")[:200])
            if rtype == "evidence" and rec.get("kind") == "design_document":
                inv.setdefault("question", rec.get("description", "")[:200])
            if rtype == "intervention":
                inv["has_interventions"] = True
            if rtype == "knowledge_claim":
                inv["has_claims"] = True
                # Preserve ALL epistemic qualifications — the whole point
                claim_entry = {
                    "id": rec.get("id", ""),
                    "version": rec.get("version", "1"),
                    "statement": rec.get("statement", "")[:200],
                    "knowledge_type": rec.get("knowledge_type"),
                    "category": rec.get("category"),
                    "authority_class": rec.get("authority_class"),
                    "authority_ref": rec.get("authority_ref"),
                    "established_scope": rec.get("established_scope"),
                    "claim_scope": rec.get("claim_scope"),
                    "applicability_conditions": rec.get("applicability_conditions"),
                    "exclusion_conditions": rec.get("exclusion_conditions"),
                    "source_evidence_refs": rec.get("source_evidence_refs", []),
                    "adjudication_status": rec.get("adjudication_status"),
                    "supersedes": rec.get("supersedes"),
                    "superseded_by": rec.get("superseded_by"),
                    # The portable lifecycle marker. The
                    # LC package owns the consumer policy (active()/
                    # is_active); the registry must PROJECT the edge so
                    # registry consumers see the same retired set a
                    # standalone contract consumer does — without it, a
                    # reconciled duplicate looked like a second live claim.
                    "duplicate_of": rec.get("duplicate_of"),
                }
                inv["claims"].append(claim_entry)

    # Associate evidence_validity conditions with their source evidence,
    # then with claims that reference that evidence
    ev_validity_by_ref = {}
    for evv in ev_validity_records:
        ref = evv.get("evidence_ref")
        if ref:
            ev_validity_by_ref.setdefault(ref, []).append({
                "conditions": evv.get("conditions"),
                "applicable_versions": evv.get("applicable_versions"),
                "applicable_environments": evv.get("applicable_environments"),
                "known_since": evv.get("known_since"),
                "invalidation_reason": evv.get("invalidation_reason"),
            })
    for _iid, inv in by_investigation.items():
        for claim in inv["claims"]:
            validity = []
            for src_ref in claim.get("source_evidence_refs", []):
                for v in ev_validity_by_ref.get(src_ref, []):
                    # evidence_ref rides along so downstream consumers can
                    # tell WHICH source a validity/invalidation covers
                    validity.append({**v, "evidence_ref": src_ref})
            if validity:
                claim["evidence_validity"] = validity

    # Build entries — one per originating investigation
    entries = []
    for iid, inv in by_investigation.items():
        if iid == "unknown":
            continue
        lifecycle = ("closed" if inv["has_outcome"] else
                     "investigating" if inv["has_claims"] else
                     "executing" if inv["has_interventions"] else
                     "gathering")
        # Deduplicate claims by (id, version) — combined stores may carry
        # the same claim from an import
        seen_claims = set()
        deduped_claims = []
        for c in inv["claims"]:
            key = (c["id"], c["version"])
            if key in seen_claims:
                continue
            seen_claims.add(key)
            deduped_claims.append(c)
        entry = {
            "path": str(store_path),
            "investigation_id": iid,
            "question": inv.get("question", "unknown"),
            "lifecycle": lifecycle,
            "claims": deduped_claims,
            "record_counts": {k: v for k, v in inv["record_counts"].items() if v},
        }
        canonical = json.dumps(entry, sort_keys=True)
        entry["digest"] = hashlib.sha256(canonical.encode()).hexdigest()[:16]
        entries.append(entry)
    return entries


def scan(search_dirs: list[Path],
         authorized_roots: Optional[list[Path]] = None,
         stats: Optional[dict] = None) -> list[dict]:
    """Scan explicitly authorized directories for LC stores.

    Only directories within authorized_roots are scanned. If not given,
    search_dirs themselves are the authorized roots. Symlinks that escape
    the authorized roots are rejected. When ``stats`` is supplied it is
    filled with drop counters (unparseable lines, escaping symlinked
    record files) — malformed content never enters retrieval, and its
    removal is reported rather than silent.
    """
    if authorized_roots is None:
        authorized_roots = [d.resolve() for d in search_dirs]
    registry = []
    seen_paths = set()

    def _try_index(path: Path):
        if not _safe_path(path, authorized_roots):
            return
        resolved = str(path.resolve())
        if resolved in seen_paths:
            return
        if _is_lc_store(path):
            seen_paths.add(resolved)
            registry.extend(index_store(path, stats))

    for search_dir in search_dirs:
        if not search_dir.is_dir():
            continue
        _try_index(search_dir)
        for child in sorted(search_dir.iterdir()):
            if not child.is_dir():
                continue
            _try_index(child)
            lc_child = child / "learning_contract"
            if lc_child.is_dir():
                _try_index(lc_child)
    # Deduplicate across stores: if the same claim (id + version) appears
    # in multiple scanned stores, keep one and report conflicts.
    # Compare the COMPLETE claim record — any field difference is a
    # conflict, with one lifecycle exception: records differing ONLY by a
    # COMPATIBLE lifecycle update (an edge materialized; no existing edge
    # changed) are the SAME claim before/after that update — the copy
    # carrying the superset of edges REPLACES the earlier copy everywhere
    # it was already appended, never reported as conflicting content.
    seen_claims: dict[tuple, dict] = {}   # (id, version) -> kept claim
    seen_where: dict[tuple, list] = {}    # (id, version) -> [(entry, idx)]
    conflicts = []
    for entry in registry:
        deduped = []
        for c in entry.get("claims", []):
            key = (c["id"], c["version"])
            if key in seen_claims:
                prior = seen_claims[key]
                if _compatible_lifecycle_update(prior, c):
                    if _edge_count(c) > _edge_count(prior):
                        # Supersede the kept copy IN PLACE wherever it was
                        # appended (review Defect A: replacing only the
                        # dict entry left the stale record in the returned
                        # registry when the stale store was scanned first).
                        # The replacement claims the existing slot — the
                        # claim stays listed ONCE, now carrying the edge.
                        seen_claims[key] = c
                        for owner, idx in seen_where[key]:
                            owner["claims"][idx] = dict(c)
                    continue
                if prior != c:
                    conflicts.append({
                        "claim_id": c["id"], "version": c["version"],
                        "detail": "conflicting content across stores"})
                continue  # skip duplicate
            seen_claims[key] = c
            deduped.append(c)
            seen_where[key] = [(entry, len(deduped) - 1)]
        entry["claims"] = deduped
    # Report conflicts on ALL entries BEFORE filtering, then exclude
    conflict_ids = {(cf["claim_id"], cf["version"]) for cf in conflicts}
    if conflicts:
        for entry in registry:
            # Attach conflict diagnostics first (while claims still present)
            entry_conflict_ids = {(c["id"], c["version"])
                                  for c in entry.get("claims", [])} & conflict_ids
            entry["conflicts"] = [cf for cf in conflicts
                                  if (cf["claim_id"], cf["version"]) in entry_conflict_ids]
            # Then exclude conflicting claims from automatic selection
            entry["claims"] = [c for c in entry["claims"]
                               if (c["id"], c["version"]) not in conflict_ids]
    return registry


# Lifecycle back-edges that retire a claim from the active set. Mirrors
# learning-contract's Contract.LIFECYCLE_EDGES so the registry view and the
# standalone-consumer view agree (the duplicate-capture contract).
_LIFECYCLE_EDGES = ("superseded_by", "duplicate_of")


def _edge_count(rec: dict) -> int:
    return sum(1 for e in _LIFECYCLE_EDGES if rec.get(e))


def _compatible_lifecycle_update(a: dict, b: dict) -> bool:
    """True when one record's lifecycle edges are a proper SUPERSET of the
    other's — same shared targets, only ADDITIONAL edges — and every other
    field is identical: the same claim after an edge materialized in one
    store. The superset copy replaces the sparser copy (richest wins,
    regardless of scan order).

    Monotonic rule (review Defect B): an EXISTING nonempty edge must never
    change silently (`superseded_by: claim-2` → `claim-3` is a COMPETING
    assertion → conflict, never deduplicated away).

    Comparability rule (review round 2): INCOMPARABLE edge sets — each
    record carrying an edge the other lacks, e.g. `superseded_by` here and
    `duplicate_of` there — are NOT compatible. Their edge counts tie, so
    accepting them would silently keep whichever copy was scanned first.
    They are competing assertions and must surface as a conflict.
    """
    a_edges = {e: a.get(e) for e in _LIFECYCLE_EDGES if a.get(e)}
    b_edges = {e: b.get(e) for e in _LIFECYCLE_EDGES if b.get(e)}
    if a_edges == b_edges:
        return False  # identical records (or same edges) -> plain dedup
    if not (a_edges.items() <= b_edges.items()
            or b_edges.items() <= a_edges.items()):
        return False  # incomparable edge sets -> competing assertions
    for edge, target in a_edges.items():
        if edge in b_edges and b_edges[edge] != target:
            return False  # existing edge changed -> competing assertion
    ka = {k: v for k, v in a.items() if k not in _LIFECYCLE_EDGES}
    kb = {k: v for k, v in b.items() if k not in _LIFECYCLE_EDGES}
    return ka == kb


def incoming_supersessions(search_dirs: list[Path],
                           own_iid: str) -> tuple[list[Path], dict, dict]:
    """Discover cross-investigation supersession edges targeting THIS
    investigation's claims .

    Scans authorized directories for LC stores whose knowledge_claim
    records carry a superseded_by link on one of this investigation's
    claim ids (a combined export performed the supersession). Returns
    (store paths holding edges, {superseded claim id -> superseding
    claim id} for UNAMBIGUOUS edges, {claim id -> [successor ids]} for
    claims superseded by DIFFERENT successors across stores). Competing
    successors are reported, never silently resolved — the caller
    surfaces them and the export's conflict gates refuse the ambiguity.
    Stores are read directly rather than through the deduplicated
    registry view because the edge may live only in the superseding
    investigation's copy of the record.
    """
    prefix = f"lc_kc_{own_iid}_"
    successors: dict[str, set[str]] = {}
    stores: set[Path] = set()
    if not own_iid or own_iid == "unknown":
        return [], {}, {}
    authorized = [d.resolve() for d in search_dirs]

    def _visit(path: Path):
        if not _safe_path(path, authorized) or not _is_lc_store(path):
            return
        for c in _load_records(path, "knowledge_claim"):
            cid = c.get("id", "")
            by = c.get("superseded_by")
            if cid.startswith(prefix) and by:
                successors.setdefault(cid, set()).add(by)
                stores.add(path.resolve())

    for search_dir in search_dirs:
        if not search_dir.is_dir():
            continue
        _visit(search_dir)
        for child in sorted(search_dir.iterdir()):
            if child.is_dir():
                _visit(child)
                if (child / "learning_contract").is_dir():
                    _visit(child / "learning_contract")
    edges = {cid: next(iter(succs)) for cid, succs in successors.items()
             if len(succs) == 1}
    competing = {cid: sorted(succs) for cid, succs in successors.items()
                 if len(succs) > 1}
    return sorted(stores), edges, competing


def _tokenize(text: str) -> list[str]:
    """Simple word tokenization for keyword matching."""
    return [w.lower() for w in re.findall(r'\w+', text) if len(w) > 2]


def _score_relevance(query_tokens: list[str], entry: dict) -> float:
    """Score an index entry's relevance to a query by keyword overlap."""
    entry_text = " ".join([
        entry.get("question", ""),
        " ".join(c.get("statement", "") for c in entry.get("claims", [])),
        " ".join(c.get("applicability_conditions", "") or ""
                 for c in entry.get("claims", [])),
    ])
    entry_tokens = set(_tokenize(entry_text))
    if not entry_tokens or not query_tokens:
        return 0.0
    overlap = sum(1 for t in query_tokens if t in entry_tokens)
    return overlap / max(len(query_tokens), 1)


def find_relevant(question: str, registry: list[dict],
                  max_results: int = 5,
                  min_score: float = 0.1) -> list[dict]:
    """Find registry entries relevant to a question (candidate retrieval).

    Returns up to max_results entries ranked by keyword overlap,
    filtered by min_score. This is RETRIEVAL, not applicability assessment.
    Omission is a valid outcome.
    """
    tokens = _tokenize(question)
    scored = []
    for entry in registry:
        score = _score_relevance(tokens, entry)
        if score >= min_score:
            scored.append({**entry, "relevance_score": round(score, 3)})
    scored.sort(key=lambda e: e["relevance_score"], reverse=True)
    return scored[:max_results]


def auto_discover_bundles(root: Path, registry: list[dict],
                          ledger_entries: list[dict]) -> list[Path]:
    """Discover LC stores for cross-investigation reference resolution.

    Resolves by EXACT claim identity AND version: parses the claim_ref
    and version from knowledge_application entries, finds the registry
    entry containing that exact claim ID with matching version.
    """
    needed_claims: set[tuple[str, str]] = set()  # (id, version)
    for e in ledger_entries:
        if e.get("kind") != "knowledge_application":
            continue
        try:
            meta = json.loads(e.get("notes") or "{}")
        except json.JSONDecodeError:
            continue
        ref = meta.get("claim_ref", "")
        version = str(meta.get("claim_version", "1"))
        if isinstance(ref, str) and ref.startswith("lc_kc_"):
            needed_claims.add((ref, version))
    if not needed_claims:
        return []
    bundles = set()
    for entry in registry:
        entry_claims = {(c["id"], c["version"]) for c in entry.get("claims", [])}
        if needed_claims & entry_claims:
            bundles.add(Path(entry["path"]))
    return sorted(bundles)
