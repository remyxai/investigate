"""Persistent engineering objectives — S1–S3 minimal vertical slice.

An objective is a stable, versioned, digested statement of what "better"
means for a system, shared at WORKSPACE scope by every investigation in
its subtree. Successive investigations bind it explicitly; the preferred
baseline configuration advances through recorded decisions while the
objective itself only changes via explicit revision.

Three distinctions this module is built to preserve:

  * objective revision  !=  baseline advancement (adopting a better
    configuration does not change what the objective is);
  * evidence availability != consultation != application != decision
    impact (a prior finding existing says nothing about whether it
    influenced anything — that is what knowledge_application records);
  * missing evidence    !=  negative result (an unmeasured
    configuration is UNKNOWN, never inferior).

Local files, read-only reporting, no new storage backend: the objective
is a JSON document, its baseline history and opportunity register are
append-only JSONL beside it, and the report walks the investigations'
existing ledgers.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .core import InvestigateError

OBJECTIVE_FILE = "objective.json"
BASELINES_FILE = "objective_baselines.jsonl"
OPPORTUNITIES_FILE = "objective_opportunities.jsonl"

# Fields whose change between objective versions means prior decisions
# may need reassessment (as opposed to editorial corrections).
_REASSESSMENT_FIELDS = ("system_scope", "metrics", "hard_guardrails",
                        "constraints")

REQUIRED_FIELDS = (
    "objective_id", "version", "system_scope", "metrics",
    "hard_guardrails", "baseline", "owner", "validity_conditions",
)


class ObjectiveError(InvestigateError):
    """A refused or invalid objective operation. Subclasses
    InvestigateError so every existing CLI catch site reports it as a
    clean refusal with its exit code instead of a traceback."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── location & identity ───────────────────────────────────────────────────


def find_objective(start: Path) -> Optional[Path]:
    """Nearest objective.json at or above `start` (workspace scope — the
    shared authoritative reference, not per-investigation copies)."""
    cur = Path(start).resolve()
    for candidate in [cur, *cur.parents]:
        f = candidate / OBJECTIVE_FILE
        if f.is_file():
            return f
    return None


def canonical(obj: dict) -> bytes:
    """Digest basis: the objective WITHOUT its own digest field, so a
    tampered edit is detectable against any recorded binding."""
    basis = {k: v for k, v in obj.items() if k != "digest"}
    return json.dumps(basis, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest_of(obj: dict) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def load_objective(path: Path, expect_digest: Optional[str] = None) -> dict:
    obj = json.loads(path.read_text())
    for field in REQUIRED_FIELDS:
        if field not in obj:
            raise ObjectiveError(
                f"objective at {path} is missing '{field}'", 2)
    actual = digest_of(obj)
    recorded = obj.get("digest")
    if recorded and recorded != actual:
        raise ObjectiveError(
            f"objective at {path} fails its own digest — the file was "
            f"edited outside the objective workflow; refusing to bind", 3)
    if expect_digest is not None and actual != expect_digest:
        raise ObjectiveError(
            f"objective digest changed since the binding was recorded "
            f"(bound {expect_digest[:16]}…, file now {actual[:16]}…) — "
            "revise explicitly; silent reinterpretation is refused", 3)
    return obj


# ── lifecycle: create / revise (the objective itself) ─────────────────────


def _validate_spec(spec: dict, *, version: int) -> dict:
    obj = dict(spec)
    obj["version"] = version
    for field in REQUIRED_FIELDS:
        if not obj.get(field) and field != "version":
            raise ObjectiveError(f"objective spec is missing '{field}'", 2)
    if not isinstance(obj["metrics"], list) or not obj["metrics"]:
        raise ObjectiveError("'metrics' must be a non-empty list", 2)
    for m in obj["metrics"]:
        for key in ("id", "unit", "direction"):
            if not m.get(key):
                raise ObjectiveError(
                    f"metric needs id/unit/direction: {m}", 2)
        if m["direction"] not in ("increase", "decrease"):
            raise ObjectiveError(
                "metric direction must be 'increase' or 'decrease': "
                f"{m['id']}", 2)
    if not isinstance(obj["hard_guardrails"], list):
        raise ObjectiveError("'hard_guardrails' must be a list", 2)
    return obj


def create_objective(directory: Path, spec: dict) -> dict:
    path = Path(directory) / OBJECTIVE_FILE
    if path.exists():
        raise ObjectiveError(
            f"an objective already exists at {path} — revise it rather "
            "than forking the reference", 3)
    obj = _validate_spec(spec, version=1)
    obj.setdefault("created_at", utc_now())
    obj["digest"] = digest_of(obj)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")
    return obj


def revise_objective(directory: Path, spec: dict,
                     note: str) -> dict:
    """New objective VERSION superseding the current one. The objective
    changes only here — never as a side effect of adopting a
    configuration. Changes to scope/metrics/guardrails/constraints flag
    `triggers_reassessment` so bound-but-open decisions surface."""
    path = Path(directory) / OBJECTIVE_FILE
    if not path.exists():
        raise ObjectiveError(f"no objective at {path}", 2)
    prior = load_objective(path)
    obj = _validate_spec({**prior, **spec},
                         version=int(prior["version"]) + 1)
    obj["supersedes"] = {"version": prior["version"],
                         "digest": digest_of(prior)}
    obj["revision_note"] = note
    obj["created_at"] = prior.get("created_at", utc_now())
    obj["revised_at"] = utc_now()
    obj["triggers_reassessment"] = any(
        prior.get(f) != obj.get(f) for f in _REASSESSMENT_FIELDS)
    obj["digest"] = digest_of(obj)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")
    return obj


# ── baseline advancement (the system state, NOT the objective) ────────────


def _append_jsonl(path: Path, record: dict) -> None:
    with path.open("a") as fh:
        fh.write(json.dumps(record, ensure_ascii=False,
                            sort_keys=True) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines()
            if l.strip()]


def advance_baseline(directory: Path, config: str,
                     evidence_refs: list[str], decision_ref: str,
                     note: str = "") -> dict:
    """Record that the preferred baseline configuration ADVANCED to
    `config` on the strength of `decision_ref` (a close/investigation
    reference). Append-only; the current baseline is the last entry; the
    objective's own version is untouched — that is the point."""
    path = Path(directory) / OBJECTIVE_FILE
    load_objective(path)  # refuse to advance against a tampered objective
    history = baseline_history(directory)
    if history and history[-1]["config"] == config:
        raise ObjectiveError(
            f"baseline is already {config!r} — a no-op advancement is "
            "not a decision", 3)
    record = {
        "seq": (history[-1]["seq"] + 1) if history else 1,
        "config": config,
        "evidence_refs": evidence_refs,
        "advancing_decision": decision_ref,
        "note": note,
        "recorded_at": utc_now(),
    }
    _append_jsonl(Path(directory) / BASELINES_FILE, record)
    return record


def baseline_history(directory: Path) -> list[dict]:
    return _read_jsonl(Path(directory) / BASELINES_FILE)


def current_baseline(directory: Path) -> Optional[dict]:
    history = baseline_history(directory)
    return history[-1] if history else None


# ── opportunity register (selection is distinct from dispatch) ────────────


def add_opportunity(directory: Path, hypothesis: str,
                    discriminator: str, est_cost: str,
                    expected_benefit: str = "unknown") -> dict:
    regs = _read_jsonl(Path(directory) / OPPORTUNITIES_FILE)
    oid = f"opp-{len(regs) + 1}"
    record = {
        "id": oid, "hypothesis": hypothesis,
        "expected_benefit": expected_benefit or "unknown",
        "discriminator": discriminator, "est_cost": est_cost,
        "status": "proposed", "rationale": "",
        "recorded_at": utc_now(),
    }
    _append_jsonl(Path(directory) / OPPORTUNITIES_FILE, record)
    return record


def set_opportunity_status(directory: Path, oid: str, status: str,
                           rationale: str = "") -> dict:
    if status not in ("proposed", "selected", "deferred", "dismissed"):
        raise ObjectiveError(
            "status must be proposed|selected|deferred|dismissed", 2)
    path = Path(directory) / OPPORTUNITIES_FILE
    regs = _read_jsonl(path)
    for r in regs:
        if r["id"] == oid:
            r["status"] = status
            r["rationale"] = rationale or r.get("rationale", "")
            path.write_text("".join(
                json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n"
                for r in regs))
            return r
    raise ObjectiveError(f"no opportunity {oid!r}", 2)


def opportunities(directory: Path) -> list[dict]:
    return _read_jsonl(Path(directory) / OPPORTUNITIES_FILE)


# ── binding investigations to the objective ───────────────────────────────


def parse_ref(ref: str) -> tuple[str, int]:
    m = re.match(r"^([A-Za-z0-9._-]+)@(\d+)$", ref.strip())
    if not m:
        raise ObjectiveError(
            f"objective reference must look like '<id>@<version>'; "
            f"got {ref!r}", 2)
    return m.group(1), int(m.group(2))


def binding_for(investigation_root: Path, ref: str) -> dict:
    """Resolve `<id>@<version>` against the workspace objective and
    return the binding recorded into the preregistration. Stale or
    mismatched digests refuse — a binding names an exact immutable
    version, never 'whatever the file says now'."""
    path = find_objective(investigation_root)
    if path is None:
        raise ObjectiveError(
            f"no {OBJECTIVE_FILE} found at or above "
            f"{investigation_root} — an objective must exist before it "
            "can bind an investigation", 2)
    obj = load_objective(path)
    want_id, want_version = parse_ref(ref)
    if obj["objective_id"] != want_id:
        raise ObjectiveError(
            f"workspace objective is {obj['objective_id']!r}, not "
            f"{want_id!r}", 3)
    if int(obj["version"]) != want_version:
        raise ObjectiveError(
            f"workspace objective is at version {obj['version']}, "
            f"binding names version {want_version} — revisions do not "
            "silently adopt; re-bind deliberately", 3)
    return {"objective_id": obj["objective_id"],
            "version": obj["version"],
            "digest": obj["digest"],
            "source": str(path)}


# ── the read-only report ──────────────────────────────────────────────────


def _ledgers_under(root: Path):
    for db in Path(root).rglob("ledger.db"):
        if db.parent.name == ".investigate":
            yield db.parent.parent, db


def _query(db_path: Path, sql: str, params=()) -> list[dict]:
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute(sql, params)]
    finally:
        db.close()


def _prereg_rows(db_path: Path) -> list[dict]:
    # The prereg table has been `prereg` since the first public release;
    # `preregistration` is accepted defensively so a renamed future
    # schema still reports instead of silently matching zero rows.
    for table in ("prereg", "preregistration"):
        try:
            return _query(db_path,
                          f"select id, doc, status, created_at from {table}")
        except sqlite3.OperationalError:
            continue
    return []


def _bound_investigations(root: Path, objective_id: str) -> list[dict]:
    """Investigations whose preregistration binds this objective.
    Read-only over their existing ledgers."""
    out = []
    for inv_root, db in _ledgers_under(root):
        preregs = _prereg_rows(db)
        for pr in preregs:
            try:
                doc = json.loads(pr["doc"])
            except (json.JSONDecodeError, TypeError):
                continue
            b = doc.get("_objective_binding") or {}
            if b.get("objective_id") != objective_id:
                continue
            closes = _query(
                db, "select id, notes, created_at from entries "
                    "where kind='close' order by id")
            close = closes[-1] if closes else None
            close_notes = (json.loads(close["notes"])
                           if close and close.get("notes") else {})
            out.append({
                "investigation_id": close_notes.get(
                    "investigation_id") or inv_root.name,
                "root": str(inv_root),
                "db": str(db),
                "objective_binding": b,
                "prereg_id": pr["id"],
                "prereg_text": pr["doc"],
                "prereg_status": pr["status"],
                "created_at": pr["created_at"],
                "close": ({**close_notes,
                           "entry": f"close:{close['id']}",
                           "closed_at": close["created_at"]}
                          if close else None),
                "knowledge_applications": [
                    json.loads(e["notes"]) if e.get("notes") else {}
                    for e in _query(
                        db, "select id, notes, created_at from entries "
                            "where kind='knowledge_application' order by id")],
                "claims": [
                    {"ref": f"knowledge_claim:{e['id']}",
                     "recorded_at": e["created_at"],
                     **(json.loads(e["notes"]) if e.get("notes") else {})}
                    for e in _query(
                        db, "select id, notes, created_at from entries "
                            "where kind='knowledge_claim' order by id")],
            })
    out.sort(key=lambda d: (d["created_at"] or "", d["investigation_id"]))
    return out


def _observed_outcome(inv_root: Path, adopted_at: str) -> dict:
    """Post-adoption observations in a bound investigation's ledger.
    Reports what was recorded after adoption WITHOUT claiming causal
    attribution, and 'unknown' — never a negative result — when nothing
    was recorded."""
    rows = _query(
        Path(inv_root), "select id, created_at from entries "
                        "where kind='observation' order by id")
    after = [f"observation:{r['id']}" for r in rows
             if (r.get("created_at") or "") > adopted_at]
    if not after:
        return {"status": "unknown",
                "note": "no observation recorded after adoption; "
                        "unknown is not negative"}
    return {"status": "observed", "observations": after}


def objective_report(root: Path) -> dict:
    """Deterministic, read-only report over existing records.

    Honesty rules: incomparable measurements are not ranked; unmeasured
    configurations are UNKNOWN, never negative; recommended adoption,
    actual adoption and observed outcomes are distinct fields.
    """
    path = find_objective(Path(root))
    if path is None:
        raise ObjectiveError(f"no {OBJECTIVE_FILE} at or above {root}", 2)
    obj = load_objective(path)
    obj_dir = path.parent
    history = baseline_history(obj_dir)
    invs = _bound_investigations(obj_dir, obj["objective_id"])

    decisions = []
    for inv in invs:
        close = inv["close"]
        advancing = next(
            (h for h in reversed(history)
             if inv["investigation_id"] in h["advancing_decision"]
             or str(inv["prereg_id"]) in h["advancing_decision"]),
            None)
        decisions.append({
            "investigation_id": inv["investigation_id"],
            "objective_version": inv["objective_binding"]["version"],
            "prereg": f"prereg:{inv['prereg_id']}",
            "verdict": close["outcome"] if close else "open",
            "recommended": (
                {"decision": close.get("decision"),
                 "rationale": (close.get("rationale") or "")[:400]}
                if close else None),
            "actual_adoption": (
                {"config": advancing["config"],
                 "advanced_at": advancing["recorded_at"]}
                if advancing else None),
            "observed_outcome": (
                _observed_outcome(Path(inv["db"]), advancing["recorded_at"])
                if advancing else
                {"status": "unknown",
                 "note": "no baseline adopted on this decision yet; "
                         "unknown is not negative"}),
        })

    # Knowledge reuse — availability != consultation != application !=
    # decision impact, each a separate event with its own evidence.
    # Claims carry no id inside their notes; their address is the ledger
    # entry ref. A claim is CONSULTED when a later bound investigation's
    # preregistration names that ref (or quotes its statement).
    claims = [{"inv": inv["investigation_id"],
               "ref": c["ref"],
               "recorded_at": c.get("recorded_at"),
               "statement": c.get("statement", "")}
              for inv in invs for c in inv["claims"]]
    reuse = {
        "available_prior_findings": [
            {"claim_ref": c["ref"], "recorded_at": c["recorded_at"]}
            for c in claims],
        "consulted": [],
        "applied": [],
        "impact": [],
        "note": "availability is not application: a finding that exists "
                "influenced nothing until a knowledge_application says so",
    }
    for inv in invs:
        body = inv["prereg_text"]
        close = inv["close"]
        if close:
            body += json.dumps(close)
        for c in claims:
            if c["inv"] == inv["investigation_id"]:
                continue  # only PRIOR findings count as reuse
            if (c["recorded_at"] and c["recorded_at"] > (inv["created_at"] or "")):
                continue
            if c["ref"] in body or (c["statement"][:48]
                                    and c["statement"][:48] in body):
                reuse["consulted"].append({
                    "claim_ref": c["ref"],
                    "consulted_by": inv["investigation_id"],
                    "where": "preregistration" if c["ref"] in inv["prereg_text"]
                             else "close rationale"})
        for app in inv["knowledge_applications"]:
            reuse["applied"].append({
                "investigation_id": inv["investigation_id"],
                "claim_ref": app.get("claim_ref"),
            })
            reuse["impact"].append({
                "investigation_id": inv["investigation_id"],
                "claim_ref": app.get("claim_ref"),
                "action_influenced": app.get("action_influenced"),
                "applicability": app.get("applicability_assessment"),
            })

    regs = opportunities(obj_dir)
    return {
        "record_type": "objective_report",
        "objective": {
            "objective_id": obj["objective_id"],
            "version": obj["version"],
            "digest": obj["digest"],
            "system_scope": obj["system_scope"],
            "metrics": obj["metrics"],
            "hard_guardrails": obj["hard_guardrails"],
            "triggers_reassessment": obj.get("triggers_reassessment",
                                             False),
        },
        "baseline_history": history,
        "current_baseline": (current_baseline(obj_dir) or {
            "config": (obj["baseline"].get("config")
                       if isinstance(obj["baseline"], dict)
                       else obj["baseline"]),
            "note": "initial baseline from the objective spec; no "
                    "advancement recorded yet",
        }),
        "decisions": decisions,
        "knowledge_reuse": reuse,
        "opportunities": regs,
        "unknowns": {
            "never_measured": [r["id"] for r in regs
                               if r["status"] in ("proposed", "deferred")],
            "statement": "unknown is not negative: these configurations "
                         "are unmeasured or incomparable, not inferior",
        },
        "comparability": "incomparable measurements are listed, not "
                         "ranked; no aggregate score is computed",
    }
