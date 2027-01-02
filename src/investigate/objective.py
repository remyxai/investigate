"""Persistent engineering objectives — S1–S3 vertical slice.

An objective is a stable, versioned, digested statement of what "better"
means for a system, shared at WORKSPACE scope by every investigation in
its subtree. Successive investigations bind it explicitly; the preferred
baseline configuration advances through recorded decisions while the
objective itself only changes via explicit revision.

Distinctions this module exists to preserve:

  * objective revision  !=  baseline advancement (adopting a better
    configuration does not change what the objective is);
  * evidence availability != consultation != application != reported
    influence != demonstrated impact (a prior finding existing says
    nothing about whether it influenced anything — each level requires
    its own structured evidence);
  * missing evidence    !=  negative result (an unmeasured
    configuration is UNKNOWN, never inferior).

Measurement integrity rules (review round 1):

  * every objective VERSION is preserved in full, so a historical
    decision can be reconstructed against the metrics and guardrails it
    was actually judged under — a superseded digest alone cannot do that;
  * baseline advancement requires exact, workspace-resolvable identities
    (investigation + close entry) and is refused when they do not
    resolve, unless recorded explicitly as operator-reported;
  * knowledge reuse consumes the EXISTING identity machinery (ledger
    capture identities, LC claim ids, registry active projections) —
    never text-fragment matching and never unqualified local entry ids,
    which collide across investigations;
  * an observation recorded after adoption is not thereby an outcome;
    attribution requires a structured reference.

Local files, read-only reporting, no new storage backend: the objective
is a JSON document, its version history / baseline history / opportunity
register are append-only JSONL beside it, and the report walks the
investigations' existing ledgers (and, when present, their exported LC
stores through the registry).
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
VERSIONS_FILE = "objective_versions.jsonl"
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

# Structured prior-findings reference: an INVESTIGATION-QUALIFIED claim
# capture identity. The producer's capture hash covers content plus
# source refs, but source refs are investigation-local (observation:2 in
# two ledgers is two different observations), so identical content with
# same-shaped local refs collides across investigations. Qualifying by
# the originating investigation preserves distinct provenance — exactly
# the distinction the Learning Contract work protects.
_PRIOR_REF_RE = re.compile(
    r"^([A-Za-z0-9._-]+):([0-9a-f]{32})(?::(\d+))?$")
_PRIOR_BARE_RE = re.compile(r"^([0-9a-f]{32})(?::(\d+))?$")

# Ledger entry kinds that can be referenced as decision/evidence refs.
_ENTRY_REF_RE = re.compile(r"^([a-z_]+):(\d+)$")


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


def load_objective(path: Path) -> dict:
    obj = json.loads(path.read_text())
    for field in REQUIRED_FIELDS:
        if field not in obj:
            raise ObjectiveError(
                f"objective at {path} is missing '{field}'", 2)
    actual = digest_of(obj)
    recorded = obj.get("digest")
    if not recorded:
        # A digest that is merely correct-when-supplied would let an
        # undigested file masquerade as an objective.
        raise ObjectiveError(
            f"objective at {path} carries no digest — it was written "
            "outside the objective workflow; refusing", 3)
    if recorded != actual:
        raise ObjectiveError(
            f"objective at {path} fails its own digest — the file was "
            f"edited outside the objective workflow; refusing", 3)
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


def _append_jsonl(path: Path, record: dict) -> None:
    with path.open("a") as fh:
        fh.write(json.dumps(record, ensure_ascii=False,
                            sort_keys=True) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines()
            if l.strip()]


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text("".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n"
        for r in records))


def _record_version(directory: Path, obj: dict) -> None:
    """Every version is preserved IN FULL: a future consumer must be able
    to recover the metrics, constraints and guardrails under which an
    earlier decision was made. A superseded digest identifies prior
    content; it cannot reconstruct it."""
    _append_jsonl(Path(directory) / VERSIONS_FILE,
                  {"recorded_at": utc_now(), "objective": obj})


def version_history(directory: Path) -> list[dict]:
    return [r["objective"] for r in _read_jsonl(
        Path(directory) / VERSIONS_FILE)]


def resolve_version(directory: Path, version: int,
                    digest: Optional[str] = None) -> Optional[dict]:
    """Recover a historical objective version by number (+digest check).
    None when the history does not carry it."""
    for obj in version_history(directory):
        if int(obj.get("version", 0)) == version:
            if digest and obj.get("digest") != digest:
                return None
            return obj
    return None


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
    _record_version(directory, obj)
    return obj


def revise_objective(directory: Path, spec: dict,
                     note: str) -> dict:
    """New objective VERSION superseding the current one. The objective
    changes only here — never as a side effect of adopting a
    configuration. Changes to scope/metrics/guardrails/constraints flag
    `triggers_reassessment` so bound-but-open decisions surface. The
    prior version remains fully recoverable from the version history."""
    path = Path(directory) / OBJECTIVE_FILE
    if not path.exists():
        raise ObjectiveError(f"no objective at {path}", 2)
    prior = load_objective(path)
    if spec.get("objective_id") and spec["objective_id"] != prior["objective_id"]:
        # The objective_id is the stable key every binding names; a
        # revision that changed it would orphan them all.
        raise ObjectiveError(
            "refused: objective_id is immutable across revisions — start "
            "a new objective instead of relabeling this one", 3)
    spec = {k: v for k, v in spec.items() if k != "objective_id"}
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
    _record_version(directory, obj)
    return obj


# ── baseline advancement (the system state, NOT the objective) ────────────


def _ledger_of(obj_dir: Path, investigation: str) -> Optional[Path]:
    db = obj_dir / investigation / ".investigate" / "ledger.db"
    return db if db.is_file() else None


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


def _investigation_identity(db_path: Path, dir_name: str) -> str:
    try:
        rows = _query(db_path, "select value from meta "
                               "where key='investigation_id'")
        if rows and rows[0]["value"]:
            return str(rows[0]["value"])
    except sqlite3.DatabaseError:
        pass
    return dir_name


def _resolve_decision_ref(obj_dir: Path, investigation: str,
                          decision_ref: str) -> Optional[dict]:
    """Resolve `close:<n>` to the exact close entry in the named
    investigation's ledger, carrying the preregistration it closes."""
    m = re.match(r"^close:(\d+)$", decision_ref.strip())
    if not m:
        return None
    db = _ledger_of(obj_dir, investigation)
    if db is None:
        return None
    rows = _query(db, "select id, notes, created_at from entries "
                      "where kind='close' and id=?", (int(m.group(1)),))
    if not rows:
        return None
    notes = json.loads(rows[0]["notes"]) if rows[0]["notes"] else {}
    return {"close_ref": decision_ref,
            "investigation_dir": investigation,
            "investigation_id": _investigation_identity(db, investigation),
            "prereg_ref": notes.get("prereg_ref"),
            "closed_at": rows[0]["created_at"]}


def advance_baseline(directory: Path, config: str,
                     investigation: str, decision_ref: str,
                     evidence: Optional[list[str]] = None,
                     note: str = "",
                     operator_reported: bool = False) -> dict:
    """Record that the preferred baseline configuration ADVANCED to
    `config` on the strength of a decision.

    The decision must resolve EXACTLY: `--investigation` names an
    investigation directory under the workspace and `--decision` is its
    `close:<n>` entry, whose preregistration binds this objective. An
    unresolvable reference is refused; passing --operator-reported
    records the adoption explicitly as unverified (the report keeps it
    distinct from decision-resolved adoption and attributes it to nothing).

    Evidence refs of ledger-entry form (`<kind>:<id>`) must resolve in
    the same investigation's ledger; other strings are recorded as
    external references."""
    path = Path(directory) / OBJECTIVE_FILE
    obj = load_objective(path)
    evidence = evidence or []

    advancing = _resolve_decision_ref(directory, investigation, decision_ref)
    resolved_evidence: list[str] = []
    unresolved: list[str] = []
    external: list[str] = []

    if advancing is not None:
        # the adopting decision must belong to a design bound to THIS objective
        db = _ledger_of(directory, investigation)
        preregs = {f"preregistration:{p['id']}": p for p in _prereg_rows(db)}
        preregs.update({f"prereg:{p['id']}": p for p in preregs.values()})
        bound = False
        if advancing["prereg_ref"] in preregs:
            try:
                doc = json.loads(preregs[advancing["prereg_ref"]]["doc"])
                bound = (doc.get("_objective_binding", {})
                         .get("objective_id") == obj["objective_id"])
            except (json.JSONDecodeError, TypeError):
                bound = False
        if not bound:
            if not operator_reported:
                raise ObjectiveError(
                    f"refused: {decision_ref} in {investigation} closes a "
                    "preregistration that does not bind objective "
                    f"{obj['objective_id']} — an advancement must rest on a "
                    "decision made under this objective (or pass "
                    "--operator-reported to record it explicitly unverified)",
                    3)
            advancing = None  # verified path failed; falls back below

    if advancing is not None:
        db = _ledger_of(directory, investigation)
        for ref in evidence:
            m = _ENTRY_REF_RE.match(ref.strip())
            if not m:
                external.append(ref)
                continue
            rows = _query(db, "select id from entries where kind=? and id=?",
                          (m.group(1), int(m.group(2))))
            (resolved_evidence if rows else unresolved).append(ref)
        if unresolved and not operator_reported:
            raise ObjectiveError(
                f"refused: evidence reference(s) {unresolved} do not resolve "
                f"in {investigation}'s ledger — fix them or pass "
                "--operator-reported", 3)
    else:
        if not operator_reported:
            known = sorted(p.name for p in Path(directory).iterdir()
                           if (p / ".investigate" / "ledger.db").is_file()) \
                if Path(directory).is_dir() else []
            raise ObjectiveError(
                f"refused: decision {decision_ref!r} does not resolve in "
                f"investigation {investigation!r} under this workspace"
                + (f" (known: {', '.join(known)})" if known else "")
                + " — pass --operator-reported to record an explicitly "
                "unverified adoption", 3)
        unresolved = list(evidence)

    history = baseline_history(directory)
    if history and history[-1]["config"] == config:
        raise ObjectiveError(
            f"baseline is already {config!r} — a no-op advancement is "
            "not a decision", 3)
    record = {
        "seq": (history[-1]["seq"] + 1) if history else 1,
        "config": config,
        "evidence_refs": {"resolved": resolved_evidence,
                          "external": external,
                          "unresolved": unresolved},
        "advancing_decision": (advancing if advancing is not None else {
            "investigation_dir": investigation,
            "close_ref": decision_ref,
            "resolution": "unresolved"}),
        # Resolving the decision establishes decision IDENTITY — that
        # the close exists and its preregistration binds this objective.
        # It does NOT establish that the configuration was merged,
        # deployed or otherwise adopted; actual adoption stays
        # operator-reported unless separately evidenced.
        "adoption_status": ("decision_resolved" if advancing is not None
                            else "operator_reported"),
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
            _write_jsonl(path, regs)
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


def validate_binding(binding: dict, investigation_root: Path) -> dict:
    """Authoritative validation of a binding already present on a
    submitted design (e.g. an amendment carrying the prior binding).
    Same rules as binding_for: exact id, version and digest against the
    CURRENT workspace objective — anything else must re-bind."""
    path = find_objective(investigation_root)
    if path is None:
        raise ObjectiveError(
            "design carries an objective binding but no workspace "
            f"{OBJECTIVE_FILE} exists — cannot validate; remove the "
            "binding or restore the objective", 3)
    obj = load_objective(path)
    if binding.get("objective_id") != obj["objective_id"]:
        raise ObjectiveError(
            f"refused: design binds objective "
            f"{binding.get('objective_id')!r} but the workspace "
            f"objective is {obj['objective_id']!r}", 3)
    if binding.get("version") != obj["version"] or \
            binding.get("digest") != obj["digest"]:
        raise ObjectiveError(
            f"refused: design binds {binding.get('objective_id')}@v"
            f"{binding.get('version')} but the workspace objective is "
            f"@v{obj['version']} with a different digest — revisions do "
            "not silently adopt; re-bind deliberately", 3)
    return binding


# ── prior-findings references (structured consultation) ───────────────────


def workspace_claims(obj_dir: Path) -> list[dict]:
    """All knowledge claims in workspace ledgers, identity-qualified.

    Uses the capture identity already recorded by the claim producer,
    qualified by the originating investigation: the producer's hash
    includes source refs, which are investigation-local, so the bare
    hash is only unique WITHIN one ledger. Cross-investigation
    resolution always carries provenance; independently acquired
    findings with identical content never merge silently (declaring
    them the same finding is what the duplicate lifecycle is for)."""
    out = []
    for db in sorted(Path(obj_dir).rglob("ledger.db")):
        if db.parent.name != ".investigate":
            continue
        inv_dir = db.parent.parent
        try:
            rows = _query(db, "select id, notes, created_at from entries "
                              "where kind='knowledge_claim' order by id")
        except sqlite3.DatabaseError:
            continue
        for r in rows:
            notes = json.loads(r["notes"]) if r["notes"] else {}
            out.append({
                "investigation_dir": inv_dir.name,
                "investigation_id": _investigation_identity(db, inv_dir.name),
                "local_ref": f"knowledge_claim:{r['id']}",
                "capture_identity": notes.get("capture_identity"),
                "qualified_identity": (
                    f"{inv_dir.name}:{notes['capture_identity']}"
                    if notes.get("capture_identity") else None),
                "version": notes.get("version"),
                "retired_by": (notes.get("duplicate_of")
                               or notes.get("superseded_by")),
                "recorded_at": r["created_at"],
                "statement": notes.get("statement", ""),
            })
    return out


def _active_claims(claims: list[dict], before: str) -> tuple:
    """(active, revision_retired, lifecycle_retired, unidentified).

    Retirement follows the EXISTING ledger lifecycle semantics: claims
    marked duplicate_of / superseded_by are retired (preserved as audit
    evidence, excluded from active knowledge); among surviving claims
    sharing a capture identity WITHIN one investigation, the latest
    version is active and earlier versions retire by revision. Across
    investigations the identity is qualified — two investigations that
    independently establish the same finding remain two findings with
    distinct provenance; declaring them the same is the duplicate
    lifecycle's job, not a hash collision's. Claims without a capture
    identity cannot be identified across investigations — they stay
    visible but unidentified."""
    active, rev_retired, life_retired, unidentified = [], [], [], []
    by_identity: dict[tuple, list[dict]] = {}
    for c in claims:
        if not c["capture_identity"]:
            unidentified.append(c)
        elif c.get("retired_by"):
            life_retired.append(c)
        elif (c["recorded_at"] or "") <= before:
            by_identity.setdefault(
                (c["investigation_id"], c["capture_identity"]), []).append(c)
    for ident, group in by_identity.items():
        group.sort(key=lambda c: (c["recorded_at"] or "",
                                  int(str(c["version"] or 0))))
        active.append(group[-1])
        rev_retired.extend(group[:-1])
    return active, rev_retired, life_retired, unidentified


def validate_prior_findings(investigation_root: Path,
                            refs: list) -> None:
    """Refuse prior_findings that do not resolve to an available claim.
    A structured reference that cannot be resolved is a defect at
    submit time, not a silent zero in a later report."""
    path = find_objective(investigation_root)
    if path is None:
        raise ObjectiveError(
            "prior_findings given but no workspace objective exists", 2)
    claims = workspace_claims(path.parent)
    now = utc_now()
    active, _rev, _life, _unident = _active_claims(claims, now)
    by_qualified = {c["qualified_identity"]: c for c in active}
    versions = {c["qualified_identity"]: str(c["version"]) for c in active}
    for ref in refs:
        m = _PRIOR_REF_RE.match(str(ref).strip())
        if not m:
            if _PRIOR_BARE_RE.match(str(ref).strip()):
                # the bare producer hash is only unique within one
                # ledger; citing it cross-investigation is ambiguous
                raise ObjectiveError(
                    f"prior_findings entry {str(ref)[:20]}… is an "
                    "unqualified capture identity: the same content hash "
                    "can exist in several investigations with distinct "
                    "provenance. Qualify it as "
                    "<investigation-dir>:<identity> (:version to pin)",
                    2)
            raise ObjectiveError(
                f"prior_findings entries must be investigation-qualified "
                f"claim identities (<investigation-dir>:<32-hex>, optional "
                f":version); got {ref!r}", 2)
        qualified = f"{m.group(1)}:{m.group(2)}"
        if qualified not in by_qualified:
            raise ObjectiveError(
                f"prior_findings references {qualified[:34]}… which does "
                "not resolve to an available workspace claim — "
                "consultation must reference a finding that exists at "
                "decision time, with its provenance", 2)
        if m.group(3) and versions[qualified] != m.group(3):
            raise ObjectiveError(
                f"prior_findings pins {qualified[:34]}… to version "
                f"{m.group(3)} but the available version is "
                f"{versions[qualified]}", 2)


# ── the read-only report ──────────────────────────────────────────────────


def _ledgers_under(root: Path):
    for db in Path(root).rglob("ledger.db"):
        if db.parent.name == ".investigate":
            yield db.parent.parent, db


def _bound_investigations(root: Path, objective_id: str) -> list[dict]:
    """Per-INVESTIGATION view: every preregistration binding the
    objective (each associated with the close that names it exactly, via
    the close's prereg_ref), plus claims/applications collected once per
    ledger — an amended design is another row in `bindings`, never a
    second copy of the investigation's conclusions."""
    out = []
    for inv_root, db in sorted(_ledgers_under(root)):
        preregs = _prereg_rows(db)
        bound = []
        for pr in preregs:
            try:
                doc = json.loads(pr["doc"])
            except (json.JSONDecodeError, TypeError):
                continue
            b = doc.get("_objective_binding") or {}
            if b.get("objective_id") != objective_id:
                continue
            bound.append({
                "prereg_id": pr["id"],
                "status": pr["status"],
                "created_at": pr["created_at"],
                "prior_findings": doc.get("prior_findings") or [],
                "binding": b,
                "close_id": None,
            })
        if not bound:
            continue
        closes = []
        for r in _query(db, "select id, notes, created_at from entries "
                            "where kind='close' order by id"):
            notes = json.loads(r["notes"]) if r["notes"] else {}
            closes.append({"id": r["id"], "notes": notes,
                           "created_at": r["created_at"]})
        # exact association: a close belongs to the prereg its notes name
        by_prereg_ref: dict[str, dict] = {}
        for c in closes:
            ref = str(c["notes"].get("prereg_ref") or "")
            m = re.match(r"^prereg(?:istration)?:(\d+)$", ref)
            if m:
                by_prereg_ref.setdefault(int(m.group(1)), c)
        for b in bound:
            c = by_prereg_ref.get(b["prereg_id"])
            if c is not None:
                b["close_id"] = c["id"]
        observations = _query(
            db, "select id, notes, created_at from entries "
                "where kind='observation' order by id")
        out.append({
            "investigation_dir": inv_root.name,
            "investigation_id": _investigation_identity(db, inv_root.name),
            "db": str(db),
            "bindings": bound,
            "closes": {c["id"]: c for c in closes},
            "claims": [
                {"local_ref": f"knowledge_claim:{e['id']}",
                 "recorded_at": e["created_at"],
                 **(json.loads(e["notes"]) if e["notes"] else {})}
                for e in _query(
                    db, "select id, notes, created_at from entries "
                        "where kind='knowledge_claim' order by id")],
            "applications": [
                json.loads(e["notes"]) if e["notes"] else {}
                for e in _query(
                    db, "select id, notes, created_at from entries "
                        "where kind='knowledge_application' order by id")],
            "observations": [
                {"id": e["id"], "created_at": e["created_at"],
                 "notes": json.loads(e["notes"]) if e["notes"] else {}}
                for e in observations],
        })
    out.sort(key=lambda d: (d["bindings"][0]["created_at"] or "",
                            d["investigation_dir"]))
    return out


def _observed_outcome(invs: list[dict], adopting_dir: str,
                      adopting_close_id: Optional[int],
                      baseline_seq: Optional[int],
                      after: Optional[str]) -> dict:
    """Outcome attribution.

    An observation is DECISION-LINKED only through a structured
    reference naming this decision: the bare form `close:<id>` is local
    to the adopting investigation (it must never match another
    investigation's same-numbered close), and the workspace-qualified
    form `<dir>:close:<id>` links from any investigation.

    Without an adoption record, decision-linked observations are
    reported separately — they speak to the decision, not to a
    post-adoption outcome. With one, only observations recorded AFTER
    adoption count as outcome evidence; a later timestamp alone, or an
    unlinked observation, establishes nothing."""
    decision_linked, unattributed, post_adoption = [], [], []
    for inv in invs:
        for ob in inv["observations"]:
            notes = ob["notes"]
            refs = notes.get("decision_refs") or []
            linked = False
            if adopting_close_id is not None:
                same_inv = inv["investigation_dir"] == adopting_dir
                if same_inv and f"close:{adopting_close_id}" in refs:
                    linked = True  # bare ref: valid only where it lives
                if f"{adopting_dir}:close:{adopting_close_id}" in refs:
                    linked = True  # qualified ref: valid from anywhere
            if baseline_seq is not None and \
                    str(notes.get("baseline_ref", "")) == str(baseline_seq):
                linked = True
            if not linked:
                if after and (ob["created_at"] or "") > after:
                    unattributed.append(
                        {"ref": f"observation:{ob['id']}",
                         "in_investigation": inv["investigation_id"]})
                continue
            entry = {"ref": f"observation:{ob['id']}",
                     "in_investigation": inv["investigation_id"]}
            decision_linked.append(entry)
            if after and (ob["created_at"] or "") > after:
                post_adoption.append(entry)

    out = {"subsequent_observations_unattributed": len(unattributed)}
    if after is None:
        # no adoption record: linked observations speak to the decision,
        # not to an outcome of an adoption that is not recorded
        out.update({
            "status": "unknown",
            "note": "no adoption recorded for this decision; linked "
                    "observations are reported separately and unknown is "
                    "not negative",
            "decision_linked_observations": decision_linked,
        })
        return out
    if not post_adoption:
        out.update({
            "status": "unknown",
            "note": "no observation linked to this adoption; unknown is "
                    "not negative",
            "decision_linked_observations": decision_linked,
        })
        return out
    out.update({"status": "observed",
                "observations": post_adoption,
                "decision_linked_observations": decision_linked})
    return out


def objective_report(root: Path) -> dict:
    """Deterministic, read-only report over existing records.

    Honesty rules: incomparable measurements are not ranked; unmeasured
    configurations are UNKNOWN, never negative; recommended adoption,
    actual adoption and observed outcomes are distinct fields;
    availability / consultation / application / reported influence /
    demonstrated impact are separate evidence levels.
    """
    path = find_objective(Path(root))
    if path is None:
        raise ObjectiveError(f"no {OBJECTIVE_FILE} at or above {root}", 2)
    obj = load_objective(path)
    obj_dir = path.parent
    history = baseline_history(obj_dir)
    versions = version_history(obj_dir)
    invs = _bound_investigations(obj_dir, obj["objective_id"])

    decisions = []
    for inv in invs:
        for b in inv["bindings"]:
            if b["close_id"] is None:
                continue  # superseded draft or open design — not a decision
            close = inv["closes"][b["close_id"]]
            notes = close["notes"]
            # exact adoption match: stable investigation id AND close ref
            advancing = next(
                (h for h in reversed(history)
                 if h.get("advancing_decision", {}).get("investigation_id")
                 == inv["investigation_id"]
                 and h.get("advancing_decision", {}).get("close_ref")
                 == f"close:{close['id']}"), None)
            decisions.append({
                "investigation_id": inv["investigation_id"],
                "investigation_dir": inv["investigation_dir"],
                "objective_version": b["binding"]["version"],
                "prereg": f"preregistration:{b['prereg_id']}",
                "verdict": notes.get("outcome"),
                "recommended": {
                    "decision": notes.get("decision"),
                    "rationale": (notes.get("rationale") or "")[:400]},
                "actual_adoption": (
                    {"config": advancing["config"],
                     "adoption_status": advancing["adoption_status"],
                     "advanced_at": advancing["recorded_at"]}
                    if advancing else None),
                "observed_outcome": _observed_outcome(
                    invs, inv["investigation_dir"], close["id"],
                    advancing["seq"] if advancing else None,
                    advancing["recorded_at"] if advancing else None),
            })
    decisions.sort(key=lambda d: (d["prereg"],))

    # ── knowledge reuse: five evidence levels, structurally established ──
    all_claims = workspace_claims(obj_dir)
    consulted = []
    applied_resolved = []
    applied_unresolved = []
    reported_influence = []
    demonstrated_impact = []

    # Availability at the DECISION POINT is enforced where it is
    # load-bearing: prior_findings are validated against claims that
    # exist at submit time. This summary reports active knowledge as of
    # the report itself, stamped explicitly.
    active, rev_retired, life_retired, unidentified = _active_claims(
        all_claims, utc_now())
    by_qualified = {c["qualified_identity"]: c for c in all_claims
                    if c["qualified_identity"]}
    # bare capture identity -> claims carrying it, across investigations
    # (more than one = independently acquired findings, NOT the same one)
    by_bare: dict[str, list[dict]] = {}
    for c in all_claims:
        if c["capture_identity"]:
            by_bare.setdefault(c["capture_identity"], []).append(c)

    for inv in invs:
        seen_consulted: set = set()
        for b in inv["bindings"]:
            for ref in b["prior_findings"]:
                m = _PRIOR_REF_RE.match(str(ref).strip())
                if not m:
                    continue  # validated at submit; skip defensively
                qualified = f"{m.group(1)}:{m.group(2)}"
                c = by_qualified.get(qualified)
                if c is None:
                    continue
                if c["investigation_id"] == inv["investigation_id"]:
                    continue  # only PRIOR findings count as reuse
                key = (qualified, inv["investigation_id"])
                if key in seen_consulted:
                    # an amended design re-citing the same finding is
                    # the same consultation event, not a second one —
                    # keep the earliest citing design
                    continue
                seen_consulted.add(key)
                consulted.append({
                    "claim": qualified,
                    "consulted_by": inv["investigation_id"],
                    "in_preregistration": b["prereg_id"]})
        for app in inv["applications"]:
            ref = str(app.get("claim_ref", ""))
            entry = {
                "investigation_id": inv["investigation_id"],
                "claim_ref": ref,
                "applicability": app.get("applicability_assessment"),
            }
            resolved = None
            ambiguity = None
            if ref.isdigit():
                # local entry id: valid ONLY within this investigation
                match = next((c for c in inv["claims"]
                              if c["local_ref"] == f"knowledge_claim:{int(ref)}"),
                             None)
                resolved = (match or {}).get("qualified_identity")
            elif ref in by_qualified:
                resolved = ref  # already investigation-qualified
            elif ref in by_bare:
                holders = by_bare[ref]
                if len({h["investigation_id"] for h in holders}) == 1:
                    # one holder: the bare hash points there — but only
                    # within its own investigation is it unambiguous
                    holder = holders[0]
                    if holder["investigation_id"] == inv["investigation_id"]:
                        resolved = holder["qualified_identity"]
                    else:
                        # cited cross-investigation without qualification:
                        # resolvable today, one holder, provenance still
                        # recoverable — resolve WITH the qualification
                        resolved = holder["qualified_identity"]
                else:
                    ambiguity = (f"ambiguous: capture identity independently "
                                 f"acquired in {len({h['investigation_id'] for h in holders})} "
                                 f"investigations; provenance cannot be chosen")
            elif ref.startswith("lc_"):
                ambiguity = "pending (LC store identity; no exported store scanned)"
            if resolved:
                entry["claim"] = resolved
                applied_resolved.append(entry)
                if app.get("action_influenced"):
                    reported_influence.append({
                        **entry,
                        "action_influenced": app.get("action_influenced"),
                        "basis": "actor-reported"})
            else:
                entry["resolution"] = ambiguity or "unresolved"
                applied_unresolved.append(entry)

    reuse = {
        "levels": {
            "available": {
                "as_of": utc_now(),
                "count": len(active),
                "claims": [{"claim": c["qualified_identity"],
                            "version": c["version"],
                            "from_investigation": c["investigation_id"]}
                           for c in active],
                "retired_by_revision": len(rev_retired),
                "retired_by_lifecycle": len(life_retired),
                "unidentified_local": len(unidentified),
                "note": "active = investigation-qualified claims with the "
                        "ledger lifecycle respected (duplicates and "
                        "superseded findings retired, preserved as audit "
                        "evidence). Identities are qualified because the "
                        "producer's capture hash covers investigation-"
                        "local source refs: identical content acquired "
                        "independently in two investigations stays two "
                        "findings with distinct provenance — declaring "
                        "them the same is the duplicate lifecycle's job. "
                        "Availability at a specific decision point is "
                        "enforced when that decision cites a finding "
                        "(prior_findings resolve against claims existing "
                        "at submit time)",
            },
            "consulted": consulted,
            "applied": applied_resolved,
            "applied_unresolved": applied_unresolved,
            "reported_influence": reported_influence,
            "demonstrated_impact": demonstrated_impact,
        },
        "basis": ("investigation-qualified capture identities recorded by "
                  "the claim producer (ledger); LC lifecycle edges and "
                  "store aliases resolve through the registry at export "
                  "time"),
        "note": "availability is not consultation is not application is "
                "not reported influence is not demonstrated impact; each "
                "level requires its own structured evidence",
    }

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
        "version_history_preserved": len(versions),
        "bindings": [
            {"investigation_id": inv["investigation_id"],
             "preregistration": b["prereg_id"],
             "status": b["status"],
             "objective_version": b["binding"]["version"],
             "binding_digest": b["binding"].get("digest"),
             "version_resolves_in_history": b["binding"].get("digest") in
             {v.get("digest") for v in versions},
             "closed": b["close_id"] is not None}
            for inv in invs for b in inv["bindings"]],
        "baseline_history": history,
        "current_baseline": (current_baseline(obj_dir) or {
            **(obj["baseline"] if isinstance(obj["baseline"], dict)
               else {"config": obj["baseline"]}),
            "note": "initial baseline from the objective spec; no "
                    "advancement recorded yet",
        }),
        "decisions": decisions,
        "knowledge_reuse": reuse,
        "opportunities": regs,
        "comparative_fitness": {
            "status": "unimplemented",
            "note": "measured configuration comparison (units, protocol "
                    "and workload identity, guardrail results, "
                    "uncertainty) is not projected yet — decision history "
                    "is NOT measured comparison. Advancement evidence "
                    "references are carried per baseline entry.",
        },
        "unknowns": {
            "never_measured": [r["id"] for r in regs
                               if r["status"] in ("proposed", "deferred")],
            "statement": "unknown is not negative: these configurations "
                         "are unmeasured or incomparable, not inferior",
        },
        "comparability": "incomparable measurements are listed, not "
                         "ranked; no aggregate score is computed",
    }
