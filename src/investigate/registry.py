"""Local knowledge registry — scan, index, and query accumulated knowledge.

No hosted service, no vector DB, no embeddings. The registry is a derived
index built by scanning neighboring Learning Contract stores. It makes
accumulated knowledge discoverable without requiring engineers to remember
which investigation contains a relevant finding.

Omission of irrelevant knowledge is a valid, intended outcome.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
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


def _load_records(directory: Path, rtype: str) -> list[dict]:
    """Load all records of a type from an LC store."""
    path = directory / f"{rtype}s.jsonl"
    if not path.exists():
        return []
    records = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def _extract_question(store_path: Path) -> str:
    """Best-effort extraction of the investigation question from an LC store."""
    # Try outcomes first (they carry the disposition)
    for out in _load_records(store_path, "outcome"):
        if out.get("empirical_result"):
            return out["empirical_result"][:200]
    # Try evidence (the design document often has the question)
    for ev in _load_records(store_path, "evidence"):
        if ev.get("kind") == "design_document" and ev.get("description"):
            return ev["description"][:200]
    # Fall back to first claim
    for kc in _load_records(store_path, "knowledge_claim"):
        if kc.get("statement"):
            return kc["statement"][:200]
    return "unknown"


def _extract_investigation_id(store_path: Path) -> str:
    """Extract the investigation_id from records."""
    for rtype in ("evidence", "outcome", "intervention"):
        for rec in _load_records(store_path, rtype):
            iid = rec.get("investigation_id")
            if iid and iid != "unknown":
                return iid
    return "unknown"


def _extract_lifecycle(store_path: Path) -> str:
    """Determine lifecycle state from the records."""
    outcomes = _load_records(store_path, "outcome")
    if outcomes:
        return "closed"
    claims = _load_records(store_path, "knowledge_claim")
    if claims:
        return "investigating"
    interventions = _load_records(store_path, "intervention")
    if interventions:
        return "executing"
    return "gathering"


def index_store(store_path: Path) -> dict:
    """Build an index entry for a single LC store."""
    iid = _extract_investigation_id(store_path)
    question = _extract_question(store_path)
    lifecycle = _extract_lifecycle(store_path)

    claims = []
    for kc in _load_records(store_path, "knowledge_claim"):
        claims.append({
            "id": kc.get("id", ""),
            "version": kc.get("version", "1"),
            "statement": kc.get("statement", "")[:200],
            "category": kc.get("category"),
            "established_scope": kc.get("established_scope"),
            "applicability_conditions": kc.get("applicability_conditions"),
        })

    record_counts = {}
    for rtype in LC_RECORD_TYPES:
        count = len(_load_records(store_path, rtype))
        if count:
            record_counts[rtype] = count

    entry = {
        "path": str(store_path),
        "investigation_id": iid,
        "question": question,
        "lifecycle": lifecycle,
        "claims": claims,
        "record_counts": record_counts,
    }
    # Deterministic digest for change detection
    canonical = json.dumps(entry, sort_keys=True)
    entry["digest"] = hashlib.sha256(canonical.encode()).hexdigest()[:16]
    return entry


def scan(search_dirs: list[Path]) -> list[dict]:
    """Scan directories for LC stores and build a registry.

    Walks each search directory one level deep looking for LC stores
    (directories with *.jsonl record files). Returns a list of index
    entries, one per discovered store.
    """
    registry = []
    seen_paths = set()
    for search_dir in search_dirs:
        if not search_dir.is_dir():
            continue
        # Check the directory itself
        if _is_lc_store(search_dir) and str(search_dir) not in seen_paths:
            seen_paths.add(str(search_dir))
            registry.append(index_store(search_dir))
        # Check immediate subdirectories
        for child in sorted(search_dir.iterdir()):
            if child.is_dir() and _is_lc_store(child) and str(child) not in seen_paths:
                seen_paths.add(str(child))
                registry.append(index_store(child))
            # Also check learning_contract/ subdirectories (the export convention)
            lc_child = child / "learning_contract"
            if lc_child.is_dir() and _is_lc_store(lc_child) and str(lc_child) not in seen_paths:
                seen_paths.add(str(lc_child))
                registry.append(index_store(lc_child))
    return registry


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
    """Find registry entries relevant to a question.

    Returns up to max_results entries ranked by keyword overlap,
    filtered by min_score. Omission is a valid outcome.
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
    """Discover LC stores needed for cross-investigation ref resolution.

    Looks at knowledge_application entries for cross-investigation claim
    refs (lc_kc_<inv_id>_...) and finds the corresponding LC stores in
    the registry.
    """
    needed_inv_ids = set()
    for e in ledger_entries:
        if e.get("kind") != "knowledge_application":
            continue
        try:
            meta = json.loads(e.get("notes") or "{}")
        except json.JSONDecodeError:
            continue
        ref = meta.get("claim_ref", "")
        if isinstance(ref, str) and ref.startswith("lc_kc_"):
            # Extract investigation_id from the ref: lc_kc_<inv_id>_<entry>
            parts = ref.split("_")
            if len(parts) >= 4:
                inv_id = "_".join(parts[2:-1])  # inv_<hex>
                needed_inv_ids.add(inv_id)
    if not needed_inv_ids:
        return []
    bundles = []
    for entry in registry:
        if entry.get("investigation_id") in needed_inv_ids:
            bundles.append(Path(entry["path"]))
    return bundles
