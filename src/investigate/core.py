"""Core investigation operations — the shared layer under the CLI and the MCP server.

Every function takes explicit parameters (plus an optional ``root`` pointing at
the ``.investigate/`` directory; default: resolved upward from cwd) and either
returns a plain dict record or raises :class:`InvestigateError` with the exact
message the CLI prints. The CLI keeps output formatting and exit codes; the MCP
server maps the same functions onto tools. One core, two surfaces, identical
behavior — never a parallel path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

try:
    import fcntl as _fcntl
    _HAS_FLOCK = True
except ImportError:
    _HAS_FLOCK = False

# (str(root), arm) → (os-level fd: int, stamp: dict).  Held for the
# lifetime of a dispatch; released and cleared by release_dispatch_lock.
_lock_fds: dict = {}

from . import context as C
from . import dispatch as D
from . import episodes as E
from . import prereg as P
from .intelligence import predict
from .ledger import (Ledger, find_root, utc_now, canonical_design_json,
                     DESIGN_DIGEST_RECIPE)


class InvestigateError(Exception):
    """A refused or invalid operation; ``code`` mirrors the CLI exit code
    (2 = usage error, 3 = refused)."""

    def __init__(self, message: str, code: int = 3):
        super().__init__(message)
        self.code = code


def resolve_root(root: Optional[Path] = None) -> Path:
    if root is not None:
        return Path(root)
    try:
        return find_root()
    except SystemExit as e:  # find_root signals "no investigation" via SystemExit
        raise InvestigateError(str(e.args[0]) if e.args else str(e), 3)


# --- identity + lifecycle authority ---------------------------------------
# Phase-timing hooks. actor: None = local CLI/human, "mcp" = the
# stdio server on an agent's behalf. Instrumentation never raises.

def _now_pair() -> tuple[str, float]:
    return utc_now(), time.monotonic()


def _finish_event(root: Optional[Path], phase: str, started: tuple[str, float],
                  ref: Optional[str], status: str, actor: Optional[str]) -> None:
    """Append one lifecycle timing record. Best-effort by design: a timing
    failure must never corrupt or refuse the operation it describes."""
    try:
        if root is None or not Path(root).is_dir():
            return
        led = Ledger(Path(root))
        try:
            led.event_add(phase, led.investigation_id(), ref,
                          started[0], utc_now(),
                          round(time.monotonic() - started[1], 6),
                          status, actor)
        finally:
            led.close()
    except Exception:
        pass


def authorize(investigation_id: Optional[str],
              root: Optional[Path] = None) -> tuple[Ledger, str]:
    """Resolve the ledger, then bind it to the claimed investigation id.

    Every scoped operation — reads included — goes through here. Rules:
      * a recorded id must match the caller-supplied id exactly; mismatch
        refuses BEFORE any mutation, with the actual id in the message;
      * a legacy ledger (pre stable ids) refuses a caller-supplied id (there
        is nothing to match) and adopts one on the first id-less call — the
        documented migration path for old clients;
      * ``None``/``""`` means "the investigation in this workspace".
    """
    root_p = resolve_root(root)
    if not (root_p / "ledger.db").exists() and not root_p.is_dir():
        raise InvestigateError(f"no investigation ledger at {root_p}", 3)
    led = Ledger(root_p)
    try:
        current = led.investigation_id()
        claimed = (investigation_id or "").strip()
        if current:
            if claimed and claimed != current:
                raise InvestigateError(
                    f"refused: unknown investigation_id {claimed!r}; this "
                    f"workspace's investigation is {current!r}. Pass the id "
                    "returned by investigate_start (or empty/unset to target "
                    "the workspace investigation). Nothing was changed.", 3)
        else:
            if claimed:
                raise InvestigateError(
                    "refused: this investigation predates stable ids and has "
                    f"no recorded investigation_id to match {claimed!r}; call "
                    "once with no investigation_id to adopt one "
                    "(documented migration path). Nothing was changed.", 3)
            current = led.assign_investigation_id()
        if not led.schema_version():
            led.set_meta("schema_version", Ledger.SCHEMA_VERSION)
        return led, current
    except Exception:
        led.close()
        raise


def contained_path(path: str, workspace: Path,
                   what: str = "path") -> Path:
    """Resolve a caller-supplied path and refuse anything outside the
    workspace (the investigation root's parent). The MCP surface enforces
    this for client-supplied file arguments; the CLI, driven by a human on
    their own machine, does not."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    resolved = p.resolve()
    ws = Path(workspace).resolve()
    if resolved != ws and ws not in resolved.parents:
        raise InvestigateError(
            f"refused: {what} {path!r} resolves outside the investigation "
            f"workspace ({ws}); the server only reads files inside it", 3)
    return resolved


def _active_admissible_evidence(led: Ledger) -> list[dict]:
    """Active evidence eligible to support a close. Recorded phase metadata
    is authoritative: entries stamped 'admissible' (ingested after the
    active design locked) qualify, 'exploratory' never does. The timestamp
    fallback exists only for legacy rows recorded before phases existed —
    equal second-precision timestamps must not flip a stamped row."""
    records = C.current_records(led)
    pr = records["prereg"]
    out = []
    if not pr:
        return out
    locked_at = pr.get("locked_at") or ""
    for entry in led.entries():
        if entry["kind"] != "evidence":
            continue
        meta = doc_notes(entry)
        if not meta or meta.get("superseded_by"):
            continue
        phase = meta.get("phase")
        if phase == "admissible":
            eligible = True
        elif phase == "exploratory":
            eligible = False
        else:
            eligible = bool(locked_at
                            and entry.get("created_at", "") >= locked_at)
        if eligible:
            out.append({"ref": f"evidence:{entry['id']}",
                        "file": meta.get("file"),
                        "sha": meta.get("sha"),
                        "type": meta.get("type")})
    return out


# --- shared helpers (moved from cli.py; behavior unchanged) ---------------

def prereg_binding(pr: dict) -> dict:
    """The exact design a challenge must be bound to at review time."""
    import hashlib
    return {"id": pr["id"],
            "sha256": hashlib.sha256(
                canonical_design_json(json.loads(pr["doc"])).encode()
            ).hexdigest()}



def verify_binding(prereg_id: int, sha256: str, root=None) -> dict:
    """Out-of-band verification of a design digest: is `sha256` the
    canonical digest of preregistration:<prereg_id> as stored?

    Historical digests keep verifying forever — the recipe and the stored
    rows are immutable, so a verdict bound to an amended-away design
    version still checks against the row it named. A digest that does not
    match names the CURRENT canonical digest for comparison."""
    import hashlib
    led = Ledger(resolve_root(root))
    try:
        pr = led.prereg_get(int(prereg_id))
        if not pr:
            raise InvestigateError(
                f"no pre-registration with id {prereg_id}", 2)
        doc = json.loads(pr["doc"])
        computed = hashlib.sha256(
            canonical_design_json(doc).encode()).hexdigest()
        offered = (sha256 or "").strip().lower()
        return {
            "record_type": "binding_verification",
            "prereg_ref": f"preregistration:{prereg_id}",
            "digest_algorithm": DESIGN_DIGEST_RECIPE,
            "computed_sha256": computed,
            "offered_sha256": offered,
            "matches": offered == computed,
            "note": "" if offered == computed else
                    "the offered digest does not match this design version; "
                    "compare against computed_sha256, and remember the "
                    "binding is over the LEDGER-stored document, not the "
                    "authoring file"}
    finally:
        led.close()


def doc_notes(row: Optional[dict]) -> Optional[dict]:
    if not row:
        return None
    try:
        parsed = json.loads(row.get("notes") or "{}")
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def ingest_evidence_rows(led: Ledger, path: Path, ev_type: str,
                         provenance: str) -> dict:
    """Shared ingest: record the payload, supersede prior active same-name rows."""
    import hashlib
    # D2 fix: register native artifacts (logs, YAML, text) without
    # requiring JSON conversion. JSON payloads are still parsed for key
    # extraction; non-JSON files are registered with their digest and an
    # empty key list. The file content is never altered.
    try:
        raw = path.read_bytes()
        # strip UTF-8 BOM if present (common in Windows-generated files
        # and some CI log downloads — the D2 friction class)
        if raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
        doc = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        doc = None  # non-JSON artifact: registered by digest only
    sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    # Store a portable relative path (relative to the investigation root's
    # parent = the working directory) rather than just the basename, so the
    # projection can resolve "file not present" correctly and exported
    # bundles carry a resolvable reference (D3 fix).
    try:
        rel = str(path.resolve().relative_to(led.root.parent))
    except ValueError:
        # Outside the investigation tree: record as an external reference
        # with the full content digest in the path to distinguish artifacts
        # sharing a basename. The digest IS the portable identity.
        rel = f"[external]/{sha}/{path.name}"
    eid = led.entry_add("evidence", 0.0,
                        notes=json.dumps({"file": rel, "sha": sha,
                                          "source_sha": sha,
                                          "type": ev_type,
                                          "provenance": provenance or "",
                                          "keys": list(doc)[:12] if isinstance(doc, dict) else []}))
    # One filename names one active evidence payload. Preserve old ledger rows
    # as history, but mark them superseded so export cannot attach today's file
    # contents to yesterday's digest.
    #
    # Supersession matching (D3 fix, corrected per review):
    #   - Full relative paths match exactly (new-to-new).
    #   - Basename fallback applies ONLY to legacy records that stored a bare
    #     name (no "/" in the stored path) AND the basename is unambiguous
    #     (at most one unsuperseded legacy record matches). Ambiguous legacy
    #     matches are left alone with a warning rather than silently resolved.
    superseded = []
    legacy_basename_candidates = []
    for prior in led.entries():
        if prior["id"] == eid or prior["kind"] != "evidence":
            continue
        try:
            meta = json.loads(prior.get("notes") or "{}")
        except json.JSONDecodeError:
            continue
        if (prior.get("arm") or prior.get("decision") or
                meta.get("superseded_by")):
            continue
        prior_file = meta.get("file", "")
        # Exact full-path match (new records with relative paths)
        if prior_file == rel:
            meta["superseded_by"] = eid
            led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                           (json.dumps(meta), prior["id"]))
            superseded.append(prior["id"])
        # Legacy basename fallback: prior stored a bare name, not a path
        elif "/" not in prior_file and prior_file == os.path.basename(rel):
            legacy_basename_candidates.append((prior["id"], meta))
    # Resolve unambiguous legacy matches only
    if len(legacy_basename_candidates) == 1:
        pid, meta = legacy_basename_candidates[0]
        meta["superseded_by"] = eid
        led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                       (json.dumps(meta), pid))
        superseded.append(pid)
    elif len(legacy_basename_candidates) > 1:
        import sys
        print(f"warning: {len(legacy_basename_candidates)} legacy evidence "
              f"records match basename '{os.path.basename(rel)}' — none "
              f"superseded (ambiguous); resolve manually", file=sys.stderr)
    led.db.commit()
    return {"entry": eid, "file": rel, "sha": sha,
            "superseded_entries": superseded}


def revision_brief(led: Ledger, ingested: dict) -> dict:
    """Compact description of what a corrected-evidence revision touches.

    Bookkeeping only: names the affected stored claims and the unresolved
    obligations. The revised scientific judgment stays with the maintainer —
    a correction never auto-authorizes a new conclusion.
    """
    records = C.current_records(led)
    # The brief needs the RAW stored presentation even when the projection
    # would drop it as stale — staleness is precisely what it must describe.
    try:
        presentation = json.loads(led.meta("presentation") or "")
        if not isinstance(presentation, dict):
            presentation = None
    except json.JSONDecodeError:
        presentation = None
    # The authoritative change signal: the presentation's recorded evidence
    # bindings (ref -> digest at authoring time) vs the current ledger.
    changed_refs = set()
    binding = (presentation or {}).get("_evidence_binding") \
        if isinstance(presentation, dict) else None
    if isinstance(binding, dict):
        for ref, digest in binding.items():
            info = C.classify_source(led, str(ref))
            if info["status"] != "active" or (info["digest"] and
                                              digest and info["digest"] != digest):
                changed_refs.add(str(ref))
                changed_refs.add(info["ref"])
                # walk the FULL supersession chain (cycle-safe) so filename
                # citations — which canonicalize to the newest active id —
                # still match after any number of intervening corrections
                if info["ref"].startswith("evidence:"):
                    cursor = info["ref"]
                    seen = set()
                    while cursor and cursor not in seen:
                        seen.add(cursor)
                        changed_refs.add(cursor)
                        row = led.entry_get(int(cursor.split(":", 1)[1]))
                        successor = (doc_notes(row) or {}).get("superseded_by") \
                            if row else None
                        cursor = f"evidence:{successor}" if successor else None
    affected = []
    if isinstance(presentation, dict):
        for section in ("discoveries", "reused_knowledge", "challenges"):
            for item in presentation.get(section, []) or []:
                if not isinstance(item, dict):
                    continue
                cited = {str(s) for s in (item.get("sources") or [])}
                if item.get("source"):
                    cited.add(str(item["source"]))
                item_refs = {r for r in cited if ":" in r}
                for source in cited:
                    info = C.classify_source(led, source)
                    item_refs.add(info["ref"])
                hit = sorted(item_refs & changed_refs)
                if hit:
                    affected.append({
                        "section": section,
                        "title": item.get("title") or item.get("learned") or "untitled",
                        "superseded_citations": hit,
                    })
    close = records["close"]
    return {
        "record_type": "revision_brief",
        "re_ingested": {**ingested, "superseded_entries": len(ingested["superseded_entries"])},
        "affected_presentation_items": affected,
        "current_state": {
            "lifecycle": C.build_context(led)["lifecycle"],
            "active_close": f"close:{close['id']}" if close else None,
            "presentation_binding": records["presentation_binding"],
        },
        "unresolved": "The stored presentation cites superseded evidence; "
                      "revise the decision and re-author the presentation.",
        "expected_revision": {"file": ingested["file"], "sha": ingested["sha"]},
        "apply_usage": ("investigate revise --apply --outcome <pre-committed label> "
                        "--rationale TEXT [--limitations TEXT] "
                        "--presentation FILE --revision-sha " + ingested["sha"]),
    }


def validate_presentation(doc: dict) -> list:
    """Shared structural validation for present and revise --apply.

    Every claim must say what it is and where it comes from — the summary
    layer corrupts knowledge precisely when items float free of their sources.
    """
    errors = []
    valid_kinds = {"factual_finding", "methodological_observation",
                   "design_decision", "design_gap", "erratum"}

    def _check(item, where, *, require_ref=False):
        if not item.get("kind") or item["kind"] not in valid_kinds:
            errors.append(f"{where}.kind must be one of {sorted(valid_kinds)}")
        if not item.get("sources"):
            errors.append(f"{where}.sources must reference at least one "
                          f"record (e.g. 'challenge:2', 'gathered:3')")
        if require_ref and not item.get("ref"):
            errors.append(f"{where}.ref must name the ledger record "
                          f"(e.g. 'challenge:2') — position is not identity")

    for i, c in enumerate(doc.get("challenges", []) or []):
        if not c.get("title"):
            errors.append(f"challenges[{i}].title missing")
        _check(c, f"challenges[{i}]", require_ref=True)
        if not (c.get("finding") and c.get("resolution")):
            errors.append(f"challenges[{i}] needs finding+resolution")
    for i, d in enumerate(doc.get("discoveries", []) or []):
        if not (d.get("title") and d.get("finding")):
            errors.append(f"discoveries[{i}] needs title+finding")
        _check(d, f"discoveries[{i}]")
    for i, r in enumerate(doc.get("reused_knowledge", []) or []):
        if not (r.get("learned") and r.get("applied")):
            errors.append(f"reused_knowledge[{i}] needs learned+applied")
        if not r.get("source"):
            errors.append(f"reused_knowledge[{i}].source missing")
    return errors


def evidence_bindings(led: Ledger, doc: dict) -> dict:
    """Record the digests of every evidence ref the presentation cites."""
    evidence_binding = {}
    for section in ("discoveries", "reused_knowledge", "challenges"):
        for item in doc.get(section, []) or []:
            if not isinstance(item, dict):
                continue
            cited = list(item.get("sources") or [])
            if item.get("source"):
                cited.append(item["source"])
            for source in cited:
                info = C.classify_source(led, str(source))
                if info["status"] in ("active", "historical") and info["digest"]:
                    evidence_binding[info["ref"]] = info["digest"]
    return evidence_binding


# --- lifecycle operations --------------------------------------------------

def init_investigation(cwd: Path, question: str, actor: Optional[str] = None) -> dict:
    """Create the ledger with its stable opaque id and record the
    decision-time routing prediction: the prediction is persisted
    BEFORE any design or evidence exists, once, for both surfaces."""
    started = _now_pair()
    root = Path(cwd) / ".investigate"
    try:
        try:
            root.mkdir(exist_ok=False)
        except FileExistsError:
            raise InvestigateError(
                f"refused: an investigation already exists at {root}; "
                "one directory holds one investigation", 3)
        led = Ledger(root)
        try:
            iid = led.assign_investigation_id()
            led.set_meta("question", question)
            led.set_meta("created_at", utc_now())
            prediction = predict(question)
            episode_doc = E.make_prediction_episode(iid, question, prediction)
            led.episode_add("prediction", iid, episode_doc)
        finally:
            led.close()
    except Exception:
        _finish_event(root, "init", started, None, "error", actor)
        raise
    _finish_event(root, "init", started, f"investigation:{iid}", "ok", actor)
    return {"record_type": "investigation", "root": str(root),
            "investigation_id": iid, "question": question,
            "prediction": prediction,
            "episode_schema": E.EPISODE_SCHEMA}


def gather(kind: str, ref: str, note: str = "", root=None,
           actor: Optional[str] = None) -> dict:
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        gid = led.gather_add(kind, ref, note or "")
        _finish_event(led.root, "gather", started, f"gathered:{gid}", "ok", actor)
        return {"record_type": "gathered", "id": gid, "kind": kind, "ref": ref}
    finally:
        led.close()


def decide_render_prompt(root=None) -> dict:
    led = Ledger(resolve_root(root))
    q = led.meta("question")
    return {"prompt": D.build_decide_prompt(q, led.gather_all())}


def decide_submit(doc: dict, actor: Optional[str] = None,
                  amendment_note: Optional[str] = None, root=None,
                  objective_ref: Optional[str] = None) -> dict:
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        pr = led.prereg_latest()
        if pr and pr["status"] == "locked" and not (amendment_note or "").strip():
            raise InvestigateError(
                "refused: a locked design is active; an amendment must carry "
                "an amendment_note saying what changed. Amending invalidates "
                "the prior challenge and lock — the new draft must be "
                "challenged and locked again.", 3)
        doc = dict(doc)
        doc["_provenance"] = {"actor": actor or "agent", "recorded_at": utc_now()}
        if amendment_note:
            doc["_amendment_note"] = amendment_note
        if objective_ref:
            # Bind this investigation to a workspace objective version.
            # binding_for refuses on stale/mismatched digest, so a binding
            # always names an exact immutable version of the objective.
            from . import objective as OBJ
            doc["_objective_binding"] = OBJ.binding_for(led.root, objective_ref)
        elif doc.get("_objective_binding"):
            # An amendment (or hand-authored design) carrying a prior
            # binding: validate it through the same authoritative path
            # instead of trusting whatever the document says.
            from . import objective as OBJ
            OBJ.validate_binding(doc["_objective_binding"], led.root)
        if doc.get("prior_findings"):
            # Structured consultation references: claim capture
            # identities, resolvable against available workspace claims
            # at submit time. Unresolvable refs are refused here rather
            # than silently counting (or not counting) in a later report.
            from . import objective as OBJ
            OBJ.validate_prior_findings(led.root, doc["prior_findings"])
        try:
            P.validate_prereg(doc)
        except P.PreregError as e:
            raise InvestigateError(e.args[0], 2)
        pid = led.prereg_submit(doc)
        _finish_event(led.root, "design", started, f"preregistration:{pid}",
                      "ok", actor)
        out = {"record_type": "prereg_submitted", "id": pid,
               "design_binding": prereg_binding(led.prereg_get(pid)),
               "digest_algorithm": DESIGN_DIGEST_RECIPE,
               "note": "validate + challenge, then lock the design"}
        if doc.get("_objective_binding"):
            # echoed both when freshly bound (--objective) and when an
            # amendment carried a validated binding forward
            out["objective_binding"] = doc["_objective_binding"]
        return out
    finally:
        led.close()


def decide_lock(root=None, actor: Optional[str] = None) -> dict:
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        records = C.current_records(led)
        pr = records["prereg"]
        reason = P.lock_check(
            records["prereg_doc"], records["challenge_doc"],
            pr["status"] if pr else None,
        )
        if reason and reason.startswith("pre-registration is"):
            led.prereg_lock(pr["id"])
        elif reason:
            raise InvestigateError("refused: " + reason, 3)
        else:
            led.prereg_lock(pr["id"])
        # Record the design decision: which design was locked,
        # bound to which challenge verdict, superseding which prior lock.
        prior_locked = [p for p in led.preregs()[:-1] if p["status"] == "locked"]
        iid = led.investigation_id()
        lock_doc = E.make_design_lock_episode(
            iid, pr, records["prereg_doc"], prereg_binding(pr),
            records["challenge_doc"],
            supersedes=(f"preregistration:{prior_locked[-1]['id']}"
                        if prior_locked else None))
        led.episode_add("design_lock", iid, lock_doc)
        _finish_event(led.root, "lock", started, f"preregistration:{pr['id']}",
                      "ok", actor)
        return {"record_type": "prereg_locked", "id": pr["id"],
                "investigation_id": iid}
    finally:
        led.close()


def challenge_render_prompt(root=None) -> dict:
    led = Ledger(resolve_root(root))
    pr = led.prereg_latest()
    if not pr:
        raise InvestigateError("refused: submit a pre-registration first", 3)
    binding = prereg_binding(pr)
    return {
        "prompt": D.build_challenge_prompt(
            json.loads(pr["doc"]),
            prereg_id=binding["id"], prereg_digest=binding["sha256"]),
        "review_binding": binding,
    }


def challenge_auto_review(config, actor: Optional[str] = None,
                          timeout: int = 300, root=None) -> dict:
    """Run the challenge pass with the configured reviewer.

    Renders the prompt (bound to the exact design version), has the reviewer
    produce the verdict JSON, injects the binding the server itself just
    rendered (the binding certifies which design version was reviewed, and
    the server rendered it from that version moments earlier), and records
    the verdict through the normal bound submit path. A malformed or failed
    review raises before anything is committed.
    """
    from .challenge_reviewer import call_reviewer, extract_json
    rendered = challenge_render_prompt(root)
    prompt = rendered["prompt"]
    try:
        raw = call_reviewer(config, prompt, timeout=timeout)
    except ValueError as e:
        raise InvestigateError(f"reviewer failed, nothing recorded: {e}", 3)
    try:
        verdict_doc = extract_json(raw)
    except ValueError as e:
        raise InvestigateError(
            f"reviewer output unusable, nothing recorded: {e}; "
            f"raw response excerpt: {raw[:200]!r}", 3)
    verdict_doc["_review_binding"] = rendered["review_binding"]
    verdict_doc["_review_mode"] = "server-side reviewer"
    verdict_doc["_reviewer_model"] = getattr(config, "model", "unknown")
    record = challenge_submit(verdict_doc, actor=actor or "reviewer", root=root)
    record["reviewer"] = {"model": getattr(config, "model", "unknown"),
                          "strongest_alternative": verdict_doc.get("strongest_alternative"),
                          "composition_question": verdict_doc.get("composition_question")}
    return record


def challenge_submit(doc: dict, actor: Optional[str] = None, root=None) -> dict:
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        records = C.current_records(led)
        if records["close"]:
            raise InvestigateError(
                "refused: the investigation is closed; challenges apply to "
                "designs. Correct evidence with investigate revise.", 3)
        pr = records["prereg"]
        if not pr:
            raise InvestigateError("refused: submit a pre-registration first", 3)
        expected = prereg_binding(pr)
        offered = doc.get("_review_binding")
        if not isinstance(offered, dict) or (
            offered.get("id") != expected["id"]
            or offered.get("sha256") != expected["sha256"]
        ):
            raise InvestigateError(
                f"challenge binding mismatch: the submission does not certify a "
                f"review of preregistration:{expected['id']} "
                f"(sha256 {expected['sha256'][:16]}…) as currently recorded. "
                "Re-render the challenge prompt against the active design and "
                "have the challenger review that version.", 3)
        doc = dict(doc)
        doc["_provenance"] = {"actor": actor or "agent", "recorded_at": utc_now()}
        doc["_prereg_ref"] = f"preregistration:{pr['id']}"
        try:
            P.validate_challenge(doc)
        except P.PreregError as e:
            raise InvestigateError("challenge invalid: " + e.args[0], 2)
        rounds = led.db.execute("SELECT COUNT(*) c FROM challenges"
                                ).fetchone()["c"] + 1
        doc["_round"] = rounds
        cid = led.challenge_submit(doc)
        _finish_event(led.root, "challenge", started, f"challenge:{cid}",
                      "ok", actor)
        return {"record_type": "challenge_recorded", "id": cid,
                "round": rounds, "verdict": doc["verdict"],
                "review_binding": doc["_review_binding"]}
    finally:
        led.close()


def _evidence_phase(led: Ledger) -> tuple[str, Optional[dict]]:
    """(phase, locked prereg). Evidence recorded after the active design
    locks is admissible for close; earlier records are exploratory — they
    shaped the design and cannot confirm it."""
    records = C.current_records(led)
    pr = records["prereg"]
    if pr and pr["status"] == "locked":
        return "admissible", pr
    return "exploratory", None


def _check_evidence_allowed(led: Ledger) -> tuple[str, Optional[dict]]:
    phase, pr = _evidence_phase(led)
    if C.current_records(led)["close"]:
        raise InvestigateError(
            "refused: the investigation is closed; new evidence enters "
            "through investigate revise (brief, then bound apply)", 3)
    return phase, pr


def ingest_evidence(path: Path, ev_type: str = "experimental_results",
                    provenance: str = "", root=None,
                    actor: Optional[str] = None) -> dict:
    """Record a result file as investigation evidence (with digest)."""
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        phase, _pr = _check_evidence_allowed(led)
        ingested = ingest_evidence_rows(led, Path(path), ev_type, provenance or "")
        # stamp the lifecycle phase onto the (just-written) entry
        meta = doc_notes(led.entry_get(ingested["entry"])) or {}
        meta["phase"] = phase
        led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                       (json.dumps(meta), ingested["entry"]))
        led.db.commit()
        _finish_event(led.root, "evaluate", started,
                      f"evidence:{ingested['entry']}", "ok", actor)
        return {"record_type": "evidence_ingested",
                "entry": ingested["entry"], "file": ingested["file"],
                "sha": ingested["sha"], "phase": phase,
                "superseded_entries": len(ingested["superseded_entries"]),
                "superseded_entry_ids": ingested["superseded_entries"]}
    finally:
        led.close()


def record_evidence(evidence: dict, fidelity: int, ev_type: str = "",
                    root=None, actor: Optional[str] = None) -> dict:
    """The MCP evaluate path: validate, stage the payload atomically, then
    ingest. The rung must be one the design registered (once locked), and a
    closed investigation refuses new evidence (use revise). The payload file
    is written via tmp + rename so a crash never leaves a half-written file
    masquerading as evidence."""
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        if not isinstance(evidence, dict):
            raise InvestigateError(
                "evidence must be a JSON object of measurements/findings", 2)
        phase, pr = _check_evidence_allowed(led)
        rung = f"f{int(fidelity)}"
        if pr is not None:
            registered = {step.get("fidelity") for step in
                          (json.loads(pr["doc"]).get("experiment_ladder") or [])}
            if int(fidelity) not in registered:
                raise InvestigateError(
                    f"refused: fidelity {fidelity} is not a rung registered in "
                    f"the locked design ({sorted(r for r in registered if r is not None)}); "
                    "evaluate on a registered rung or amend the design", 3)
        root_p = led.root
        fname = f"evidence_{rung}.json"
        final_path = root_p.parent / fname
        tmp_path = root_p.parent / f".{fname}.{uuid.uuid4().hex[:8]}.tmp"
        payload = json.dumps(evidence, indent=1, sort_keys=True)
        try:
            tmp_path.write_text(payload)
            os.replace(tmp_path, final_path)  # atomic on the same filesystem
        except OSError as e:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise InvestigateError(f"evidence staging failed, nothing recorded: {e}", 3)
        try:
            ingested = ingest_evidence_rows(led, final_path,
                                            ev_type or rung, "")
            meta = doc_notes(led.entry_get(ingested["entry"])) or {}
            meta["phase"] = phase
            meta["rung"] = int(fidelity)
            led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                           (json.dumps(meta), ingested["entry"]))
            led.db.commit()
        except Exception:
            # the payload file exists but the ledger refused it; keep the
            # bytes (they are a faithful file the user can inspect) but the
            # refusal stands
            raise
        _finish_event(root_p, "evaluate", started,
                      f"evidence:{ingested['entry']}", "ok", actor)
        return {"record_type": "evidence_ingested",
                "entry": ingested["entry"], "file": fname,
                "sha": ingested["sha"], "phase": phase, "rung": int(fidelity),
                "superseded_entries": len(ingested["superseded_entries"]),
                "superseded_entry_ids": ingested["superseded_entries"]}
    finally:
        led.close()


def revise_evidence_brief(path: Path, ev_type: str = "evidence",
                          provenance: str = "", root=None,
                          actor: Optional[str] = None) -> dict:
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        path = Path(path)
        if not path.is_file():
            raise InvestigateError(f"no such evidence file: {path}", 3)
        ingested = ingest_evidence_rows(led, path, ev_type, provenance or "")
        brief = revision_brief(led, ingested)
        _finish_event(led.root, "revise", started,
                      f"evidence:{ingested['entry']}", "ok", actor)
        return brief
    finally:
        led.close()


def revise_apply(outcome: str, presentation, revision_sha: str,
                 rationale: Optional[str] = None,
                 limitations: Optional[str] = None, root=None,
                 actor: Optional[str] = None) -> dict:
    """``presentation`` is either a parsed dict or a path to presentation JSON.

    Validation order matches the CLI contract: registered outcome first, then
    the revision binding, then the presentation document — all BEFORE any
    mutation, so a partial failure never leaves misleading current state.
    The revised close lands as a superseding outcome episode; the
    superseded close's episode keeps its original inputs untouched.
    """
    led = Ledger(resolve_root(root))
    started = _now_pair()
    try:
        pr = led.prereg_latest()
        if not pr:
            raise InvestigateError("no pre-registration to revise against", 3)
        rule = json.loads(pr["doc"]).get("stopping_rule", {}).get("outcomes", [])
        match = next((o for o in rule
                      if o.get("label", "").lower() == outcome.lower()), None)
        if not match:
            raise InvestigateError(
                f"outcome '{outcome}' is not a pre-committed row "
                f"({[o.get('label') for o in rule]})", 3)
        # Bind the apply to the evidence revision the brief described: the
        # newest ACTIVE evidence entry must still carry that digest. A newer
        # correction landing between brief and apply refuses here.
        if not revision_sha:
            raise InvestigateError(
                "revise apply requires --revision-sha from the revision brief "
                "(binds the apply to the reviewed evidence state)", 3)
        latest_evidence = None
        for entry in reversed(led.entries()):
            if entry["kind"] != "evidence":
                continue
            meta = doc_notes(entry)
            if meta and not meta.get("superseded_by"):
                latest_evidence = meta
                break
        if not latest_evidence or latest_evidence.get("sha") != revision_sha:
            actual = (latest_evidence or {}).get("sha")
            raise InvestigateError(
                f"revision binding mismatch: the active evidence digest is "
                f"{actual!r}, not {revision_sha!r}. A newer correction "
                "may have arrived; re-run the evidence brief for a fresh one.", 3)
        if presentation is None:
            raise InvestigateError(
                "revise apply requires a presentation FILE with the "
                "re-authored presentation (validate before mutating)", 3)
        if isinstance(presentation, (str, Path)):
            pres_path = Path(presentation)
            if not pres_path.is_file():
                raise InvestigateError(
                    "revise apply requires a presentation FILE with the "
                    "re-authored presentation (validate before mutating)", 3)
            try:
                presentation_doc = json.loads(pres_path.read_text())
            except json.JSONDecodeError as e:
                raise InvestigateError(
                    f"presentation file is not valid JSON: {e}", 3)
            if not isinstance(presentation_doc, dict):
                raise InvestigateError("presentation must be a JSON object", 3)
        else:
            presentation_doc = presentation
        errors = validate_presentation(presentation_doc)
        if errors:
            raise InvestigateError(
                "presentation invalid: " + "; ".join(errors), 3)
        # All inputs validated; apply atomically: close + presentation meta +
        # presentation entry commit in a single transaction with rollback.
        iid = led.investigation_id()
        prior_close = C.current_records(led)["close"]
        admissible = _active_admissible_evidence(led)
        disposition, _rule = E.normalize_outcome(outcome)
        ev_view = _close_evidence_view(led, None)
        close_data = {"outcome": outcome, "decision": match.get("decision"),
                      "prereg_ref": f"preregistration:{pr['id']}",
                      "investigation_id": iid,
                      "evidence_basis": _basis_string(ev_view),
                      "evidence_refs": admissible,
                      "evidence_accounting": {
                          k: ev_view[k] for k in
                          ("cited", "cited_kinds", "cited_detail", "active_counts")}}
        if rationale:
            close_data["rationale"] = rationale
        if limitations:
            close_data["limitations"] = limitations
        doc = dict(presentation_doc)
        doc["_prereg_ref"] = f"preregistration:{pr['id']}"
        binding = evidence_bindings(led, doc)
        if binding:
            doc["_evidence_binding"] = binding
        try:
            cid = led.revise_apply(
                close_data, doc,
                f"revised presentation: {len(doc.get('challenges', []))} "
                f"challenges, {len(doc.get('reused_knowledge', []))} reused, "
                f"{len(doc.get('discoveries', []))} discoveries")
        except Exception as e:
            raise InvestigateError(
                f"revision rolled back (no partial state applied): {e}", 3)
        outcome_doc = E.make_outcome_episode(
            iid, cid, close_data, pr, admissible,
            supersedes=(f"close:{prior_close['id']}" if prior_close else None))
        led.episode_add("outcome", iid, outcome_doc)
        _finish_event(led.root, "revise", started, f"close:{cid}", "ok", actor)
        return {"record_type": "revision_applied", "close": cid,
                "close_ref": f"close:{cid}",
                "normalized_disposition": disposition,
                "supersedes_close": (f"close:{prior_close['id']}"
                                     if prior_close else None),
                "revision_sha": revision_sha,
                "evidence_bound": sorted(binding)}
    finally:
        led.close()


def _cited_record_detail(led: Ledger, ref: str) -> dict:
    """Per-cited-record binding/validity/applicability metadata.

    Citation establishes WHICH records a conclusion relies on — not that
    those records satisfy the registered evidentiary requirements. This
    view makes the requirements inspectable at the close itself: design
    binding, validity conditions, and applicability travel WITH the
    citation. A field the record does not carry is rendered as an
    explicit null (a visible gap), never silently omitted — an F0
    analytical observation legitimately has no design binding, and the
    reviewer must be able to see that rather than infer it from absence.
    Observation design binding resolves through the execution that
    produced the measurement (intervention_ref -> governing_design),
    the same chain the grounding rules use."""
    kind, _, num = ref.rpartition(":")
    entry = led.entry_get(int(num)) if num.isdigit() else None
    try:
        meta = json.loads(entry["notes"]) if entry and entry["notes"] else {}
    except json.JSONDecodeError:
        meta = {}
    detail = {"ref": ref, "kind": kind}
    if kind == "observation":
        detail["applicability_conditions"] = meta.get("conditions")
        detail["established_scope"] = meta.get("established_scope")
        detail["instrument"] = meta.get("instrument")
        detail["provenance"] = meta.get("provenance")
        iv = meta.get("intervention_ref")
        detail["intervention_ref"] = iv
        binding = None
        if isinstance(iv, str) and ":" in iv:
            _, _, inum = iv.rpartition(":")
            if inum.isdigit():
                parent = led.entry_get(int(inum))
                if parent is not None:
                    try:
                        pmeta = json.loads(parent["notes"] or "{}")
                    except json.JSONDecodeError:
                        pmeta = {}
                    binding = pmeta.get("governing_design")
        detail["design_binding"] = binding
    elif kind == "receipt":
        detail["design_binding"] = meta.get("governing_design")
        detail["validity_conditions"] = meta.get("validity_conditions")
        detail["revalidation_guidance"] = meta.get("revalidation_guidance")
        detail["ladder_rung"] = meta.get("ladder_rung")
        detail["execution_ref"] = meta.get("execution_ref")
        detail["claims"] = meta.get("claims")
    else:  # evidence
        detail["file"] = meta.get("file")
        detail["sha"] = meta.get("sha")
        detail["phase"] = meta.get("phase")
    return detail


def _close_evidence_view(led: Ledger, cited: Optional[list]) -> dict:
    """The close's evidence accounting across ALL record kinds.

    A measurement-shaped investigation records its evidence as
    observations and receipts, not as ingested evidence files — a close
    that counted only ``evidence``-kind rows reported "none" over a ledger
    full of grounded measurements. Existence is not sufficiency, though:
    the basis separates records the conclusion CITES (via evidence_refs)
    from records that merely exist and are active. Cited refs must exist
    and be active at close time; an inactive citation refuses (citing a
    voided or superseded record is exactly the corruption the check
    prevents)."""
    active_obs, inactive_obs = [], {}
    for e in led.entries():
        if e["kind"] != "observation":
            continue
        try:
            meta = json.loads(e["notes"]) if e["notes"] else {}
        except json.JSONDecodeError:
            meta = {}
        ref = f"observation:{e['id']}"
        if meta.get("voided_by") or meta.get("superseded_by"):
            inactive_obs[ref] = ("voided" if meta.get("voided_by")
                                 else "superseded")
        else:
            active_obs.append(ref)
    receipts = [f"receipt:{e['id']}" for e in led.entries()
                if e["kind"] == "receipt"]
    evidence = _active_admissible_evidence(led)
    evidence_refs = [row["ref"] for row in evidence]

    cited_valid = []
    for ref in (cited or []):
        kind, _, num = str(ref).rpartition(":")
        if not num.isdigit():
            raise InvestigateError(
                f"malformed evidence ref {ref!r}: expected "
                "'<kind>:<id>' (observation, receipt, or evidence)", 2)
        if kind == "observation":
            if ref in inactive_obs:
                raise InvestigateError(
                    f"refused: cited {ref} is {inactive_obs[ref]} — a "
                    "conclusion cannot rest on a record that is not "
                    "active", 3)
            if ref not in active_obs:
                raise InvestigateError(
                    f"refused: cited {ref} does not exist", 3)
        elif kind == "receipt":
            if ref not in receipts:
                raise InvestigateError(
                    f"refused: cited {ref} does not exist", 3)
        elif kind == "evidence":
            if ref not in evidence_refs:
                raise InvestigateError(
                    f"refused: cited {ref} is not an active admissible "
                    "evidence record", 3)
        else:
            raise InvestigateError(
                f"cited ref {ref!r}: unsupported kind {kind!r} "
                "(observation, receipt, or evidence)", 2)
        cited_valid.append(ref)
    return {
        "cited": cited_valid,
        "cited_detail": [_cited_record_detail(led, r) for r in cited_valid],
        "cited_kinds": {
            "observations": sum(1 for r in cited_valid
                                if r.startswith("observation:")),
            "receipts": sum(1 for r in cited_valid
                            if r.startswith("receipt:")),
            "evidence": sum(1 for r in cited_valid
                            if r.startswith("evidence:")),
        },
        "active_uncited": {
            "observations": [r for r in active_obs
                             if r not in cited_valid],
            "receipts": [r for r in receipts if r not in cited_valid],
            "evidence": [r for r in evidence_refs
                         if r not in cited_valid],
        },
        "active_counts": {
            "observations": len(active_obs),
            "receipts": len(receipts),
            "evidence": len(evidence_refs),
        },
        "inactive_observations": inactive_obs,
    }


def _basis_string(view: dict) -> str:
    """Render the accounting honestly: cited vs present-but-uncited."""
    if not any(view["active_counts"].values()):
        return "none"
    c = view["cited_kinds"]
    a = view["active_counts"]
    cited = (f"{c['observations']} cited observation(s), "
             f"{c['receipts']} cited receipt(s), "
             f"{c['evidence']} cited evidence file(s)")
    present = (f"{a['observations']} active observation(s), "
               f"{a['receipts']} receipt(s), "
               f"{a['evidence']} admissible evidence file(s) in ledger")
    if any(c.values()):
        return f"{cited} — of {present}"
    return (f"0 cited records — {present}; existence is not sufficiency: "
            "cite what supports the conclusion via --evidence-refs")


def close(outcome: str, rationale: Optional[str] = None,
          limitations: Optional[str] = None, decision: Optional[str] = None,
          root=None, actor: Optional[str] = None,
          evidence_refs: Optional[list] = None) -> dict:
    """Close under a pre-committed stopping-rule outcome.

    Authority rules: the design must be locked and its baseline
    challenge upheld (an unlocked design cannot close); once closed, an
    identical retry is idempotent (original identity returned, nothing
    mutated) and a different conclusion REFUSES (corrections go through
    the explicit revise workflow — a conclusion is not silently
    replaceable); the legacy ``decision`` argument, when supplied, must
    equal the pre-committed decision of the matched row. The close records its evidence basis — confirmed/refuted
    labels with zero admissible evidence refuse, because a label alone does
    not establish truth. An immutable outcome episode joins the
    close to the init-time prediction by investigation id.
    """
    led = Ledger(resolve_root(root))
    try:
        started = _now_pair()
        iid = led.investigation_id()
        pr = led.prereg_latest()
        if not pr:
            raise InvestigateError("no pre-registration to close against", 3)
        if pr["status"] != "locked":
            raise InvestigateError(
                f"refused: the design is '{pr['status']}', not locked — an "
                "unlocked design cannot close. Challenge it, lock it, acquire "
                "evidence, then close.", 3)
        rule = json.loads(pr["doc"]).get("stopping_rule", {}).get("outcomes", [])
        match = next((o for o in rule
                      if o.get("label", "").lower() == outcome.lower()), None)
        if not match:
            labels = [o.get("label") for o in rule]
            raise InvestigateError(
                f"outcome '{outcome}' is not a pre-committed row ({labels}); "
                "closing under an unregistered outcome is how scope creeps in", 3)
        if decision is not None and decision != match.get("decision"):
            raise InvestigateError(
                f"refused: decision {decision!r} is not the pre-committed "
                f"decision of the '{match.get('label')}' row "
                f"({match.get('decision')!r}); the decision is committed by "
                "the design, not chosen at close time", 3)
        records = C.current_records(led)
        other_block = P.lock_check(json.loads(pr["doc"]),
                                   records["challenge_doc"], "locked")
        if other_block:
            raise InvestigateError("refused: " + other_block, 3)
        active_close = records["close"]
        if active_close:
            prior = records["close_doc"] or {}
            # A conclusion is not silently replaceable. An
            # IDENTICAL retry is idempotent — it returns the original close
            # identity and mutates nothing. A DIFFERENT conclusion is a
            # correction and must go through the explicit revise workflow
            # (original preserved, new version, presentation re-authored);
            # re-closing cannot shortcut it. New evidence arriving after a
            # close likewise belongs to a revision, not a re-close.
            identical = (
                (prior.get("outcome") or "").lower() == outcome.lower()
                and (prior.get("rationale") or "") == (rationale or "")
                and (prior.get("limitations") or "") == (limitations or "")
                and (prior.get("cited_evidence") or []) ==
                sorted(evidence_refs or [])
                and decision in (None, prior.get("decision")))
            if identical:
                return {"record_type": "closed", "id": active_close["id"],
                        "investigation_id": iid,
                        "outcome": prior.get("outcome"),
                        "normalized_disposition": E.normalize_outcome(
                            prior.get("outcome", ""))[0],
                        "supersedes_close": prior.get("supersedes_close"),
                        "pre_committed_decision": prior.get("decision"),
                        "evidence_basis": prior.get("evidence_basis"),
                        "evidence_warning": prior.get("evidence_warning"),
                        "rationale": (prior.get("rationale") or "")[:80],
                        "limitations": (prior.get("limitations") or "")[:80],
                        "idempotent_retry": True}
            raise InvestigateError(
                f"refused: this investigation is already closed "
                f"(close:{active_close['id']}, outcome "
                f"'{prior.get('outcome')}'). An identical retry is "
                "idempotent, but a different conclusion is a correction — "
                "use the revise workflow so the original close, its "
                "evidence and its timestamps are preserved and the "
                "replacement is an explicit, auditable version", 3)
        admissible = _active_admissible_evidence(led)
        disposition, _rule = E.normalize_outcome(outcome)
        ev_view = _close_evidence_view(led, evidence_refs)
        evidence_basis = _basis_string(ev_view)
        # An outcome label alone does not establish truth: a confirmed/
        # refuted close resting on zero recorded evidence is allowed (F0
        # analytical and arm-run acquisitions may legitimately carry no
        # evidence-kind entry) but is flagged here and in the episode so
        # every downstream consumer sees the basis it rests on. Cited
        # observations/receipts count as basis — a measurement-shaped
        # investigation's close no longer reads as resting on nothing.
        evidence_warning = None
        backing = len(admissible) + sum(ev_view["cited_kinds"].values())
        if (not backing) and disposition in E.EVIDENCE_REQUIRED_DISPOSITIONS:
            evidence_warning = (
                "closed with zero cited or admissible evidence records; "
                "this label asserts a finding nothing in the ledger "
                "recorded")
        close_data = {"outcome": outcome, "decision": match.get("decision"),
                      "prereg_ref": f"preregistration:{pr['id']}",
                      "investigation_id": iid,
                      "evidence_basis": evidence_basis,
                      "evidence_refs": admissible,
                      "evidence_accounting": {
                          k: ev_view[k] for k in
                          ("cited", "cited_kinds", "cited_detail", "active_counts")}}
        if ev_view["cited"]:
            close_data["cited_evidence"] = sorted(ev_view["cited"])
        if evidence_warning:
            close_data["evidence_warning"] = evidence_warning
        if rationale:
            close_data["rationale"] = rationale
        if limitations:
            close_data["limitations"] = limitations
        recorded_spend = sum(e["value"] or 0 for e in led.entries()
                             if e["kind"] == "acquisition_minutes")
        close_data["_recorded_spend_acquisition_minutes"] = (
            recorded_spend if recorded_spend else None)
        # Close-time capture audit (shared core — CLI and MCP both close
        # through here, so both surfaces see identical reconciliation).
        audit = capture_audit(led, pr)
        close_data["capture_audit"] = audit
        # Authorized vs consumed, if the investigation budgeted anything:
        # the close is where a manager reads the cost envelope alongside
        # the conclusion it bought.
        budget = budget_state(led)
        if budget:
            close_data["budget"] = budget
        close_id = led.close_add(close_data)
        outcome_doc = E.make_outcome_episode(
            iid, close_id, close_data, pr, admissible, supersedes=None)
        led.episode_add("outcome", iid, outcome_doc)
        _finish_event(led.root, "close", started, f"close:{close_id}",
                      "ok", actor)
        return {"record_type": "closed", "id": close_id,
                "investigation_id": iid,
                "outcome": outcome,
                "normalized_disposition": disposition,
                "supersedes_close": None,
                "pre_committed_decision": match.get("decision"),
                "evidence_basis": evidence_basis,
                "evidence_warning": evidence_warning,
                "capture_audit": audit,
                "capture_gaps": audit["gaps"],
                "rationale": close_data.get("rationale", "")[:80],
                "limitations": close_data.get("limitations", "")[:80]}
    finally:
        led.close()


def present(presentation_doc: dict, root=None) -> dict:
    led = Ledger(resolve_root(root))
    pr = led.prereg_latest()
    if not pr:
        raise InvestigateError(
            "refused: submit a pre-registration before presentation", 3)
    doc = dict(presentation_doc)
    doc["_prereg_ref"] = f"preregistration:{pr['id']}"
    # Bind the summary to the authoritative close and the digests of the
    # evidence it cites, so a later close or corrected evidence marks the
    # stored recommendation stale instead of silently coexisting with it.
    records = C.current_records(led)
    if records["close"]:
        doc["_close_ref"] = f"close:{records['close']['id']}"
    binding = evidence_bindings(led, doc)
    if binding:
        doc["_evidence_binding"] = binding
    errors = validate_presentation(doc)
    if errors:
        raise InvestigateError(
            "presentation invalid: " + "; ".join(errors), 1)
    led.set_meta("presentation", json.dumps(doc, ensure_ascii=False))
    led.entry_add(kind="presentation", value=0.0, decision="", arm="",
                  notes=f"authored presentation: "
                        f"{len(doc.get('challenges', []))} challenges, "
                        f"{len(doc.get('reused_knowledge', []))} reused, "
                        f"{len(doc.get('discoveries', []))} discoveries")
    return {"record_type": "presentation_recorded"}


def verify(root=None) -> dict:
    """Ledger integrity: receipt entries resolve to real artifacts whose
    digests match; hands reference existing arms; closes cite registered
    outcomes."""
    led = Ledger(resolve_root(root))
    root_p = resolve_root(root)
    problems = []
    import hashlib
    for e in led.entries():
        if e["kind"] == "receipt":
            try:
                meta = json.loads(e["notes"] or "{}")
                rp = Path(meta.get("path", ""))
                if not rp.exists():
                    problems.append(f"receipt entry {e['id']}: artifact missing at {rp}")
                    continue
                content = rp.read_text()
                if meta.get("evidence_sha") and meta["evidence_sha"] not in content:
                    problems.append(f"receipt entry {e['id']}: digest mismatch (artifact altered?)")
            except (json.JSONDecodeError, OSError) as ex:
                problems.append(f"receipt entry {e['id']}: unparseable ({ex})")
        if e["kind"] == "close":
            try:
                meta = json.loads(e["notes"] or "{}")
                pr = led.prereg_latest()
                if pr:
                    doc = json.loads(pr["doc"])
                    labels = [o.get("label") for o in
                              doc.get("stopping_rule", {}).get("outcomes", [])]
                    if meta.get("outcome") not in labels:
                        problems.append(f"close cites unregistered outcome: {meta.get('outcome')}")
            except (json.JSONDecodeError, KeyError):
                problems.append(f"close entry {e['id']}: unparseable")
    arm_names = {a["name"] for a in led.arms()}
    for h in led.db.execute("SELECT arm, decision FROM hands").fetchall():
        if h["arm"] not in arm_names:
            problems.append(f"hand references unknown arm: {h['arm']}")
    return {"record_type": "verify", "ok": len(problems) == 0,
            "problems": problems,
            "checks": ["receipt_digests", "close_outcomes", "arm_refs"]}


def gate_add(text: str, source: str = "", root=None) -> dict:
    led = Ledger(resolve_root(root))
    gid = led.gate_add(text, source or "")
    return {"record_type": "gate_condition", "id": gid,
            "resolved": False, "source": source or ""}


def gate_resolve(gid: int, note: str = "", root=None) -> dict:
    led = Ledger(resolve_root(root))
    if not led.gate_resolve(gid, note or ""):
        raise InvestigateError(f"no gate condition {gid}", 2)
    return {"record_type": "gate_resolved", "id": gid, "note": note or ""}


def gate_list(root=None) -> dict:
    led = Ledger(resolve_root(root))
    return {"record_type": "gate", "open": len(led.gate_open()),
            "conditions": led.gate_all()}


# --- resource budgets -------------------------------------------------------
# A pre-registered ceiling is either enforced or explicitly amended BEFORE
# it is exceeded — there is no third path. Accounting is deterministic: a
# resource's state is pure arithmetic over append-only rows (sum the
# charges, read the latest ceiling), nothing is inferred, estimated or
# learned, and no rule decides how the budget "should" be spent. Hard
# ceilings (`set`/`amend`) refuse charges past them; estimates
# (`estimate`) are planning numbers that never refuse anything — the
# distinction is the operator's, recorded as such.

BUDGET_KINDS = ("budget_ceiling", "budget_estimate",
                "budget_amendment", "budget_charge")

_BUDGET_RESOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


def _fmt_amount(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(round(v, 10))


def budget_state(led: Ledger) -> dict:
    """Derived view of every resource's budget: pure arithmetic over the
    append-only budget rows (charges sum; the ceiling is the last
    ceiling/amendment value). Deterministic by construction."""
    state: dict = {}
    for e in led.entries():
        if e["kind"] not in BUDGET_KINDS:
            continue
        try:
            meta = json.loads(e["notes"]) if e["notes"] else {}
        except json.JSONDecodeError:
            meta = {}
        resource = meta.get("resource")
        if not resource:
            continue
        row = state.setdefault(resource, {
            "resource": resource, "ceiling": None, "ceiling_entry": None,
            "estimate": None, "charged": 0.0, "charges": 0,
            "amendments": [], "proposals": []})
        value = float(e["value"] or 0)
        if e["kind"] == "budget_ceiling":
            row["ceiling"] = value
            row["ceiling_entry"] = e["id"]
        elif e["kind"] == "budget_amendment":
            if meta.get("proposed") and not meta.get("authorized_by"):
                # A recorded PROPOSAL: the ceiling does not move. Supplying
                # an amendment reason records intent; it is not authority.
                row["proposals"].append({
                    "entry": e["id"], "ceiling": value,
                    "reason": meta.get("reason", ""),
                    "at": e["created_at"]})
                continue
            row["ceiling"] = value
            row["amendments"].append({
                "entry": e["id"], "ceiling": value,
                "reason": meta.get("reason", ""),
                "authorized_by": meta.get("authorized_by", ""),
                "at": e["created_at"]})
        elif e["kind"] == "budget_estimate":
            row["estimate"] = value
        else:  # budget_charge — history is immutable, never reset
            row["charged"] = round(row["charged"] + value, 10)
            row["charges"] += 1
    for row in state.values():
        if row["ceiling"] is not None:
            row["remaining"] = round(row["ceiling"] - row["charged"], 10)
            row["exhausted"] = row["charged"] >= row["ceiling"]
            row["over"] = row["charged"] > row["ceiling"]
        else:
            row["enforced"] = False  # bookkeeping only: no ceiling promised
    return state


def _budget_open(root) -> Ledger:
    return Ledger(resolve_root(root))


def _budget_resource_ok(resource: str) -> None:
    if not resource or not _BUDGET_RESOURCE_RE.match(resource):
        raise InvestigateError(
            f"resource name {resource!r} is not a stable budget name "
            "(lowercase letters, digits, . _ -); the name is the join key "
            "between ceilings and charges", 2)


def budget_set(resource: str, ceiling: float, note: str = "",
               root=None, actor: Optional[str] = None) -> dict:
    """Pre-register a hard ceiling for a resource."""
    _budget_resource_ok(resource)
    if ceiling < 0:
        raise InvestigateError("a ceiling cannot be negative", 2)
    led = _budget_open(root)
    try:
        row = budget_state(led).get(resource)
        if row and row["ceiling"] is not None:
            raise InvestigateError(
                f"refused: {resource} already has a ceiling of "
                f"{_fmt_amount(row['ceiling'])} (entry {row['ceiling_entry']}). "
                "Changing a pre-registered ceiling is an amendment and needs "
                f"a reason: investigate budget amend {resource} "
                f"{_fmt_amount(ceiling)} --reason ...", 3)
        if row and row["charged"] > ceiling:
            raise InvestigateError(
                f"refused: {resource} already has {_fmt_amount(row['charged'])} "
                f"charged; a ceiling of {_fmt_amount(ceiling)} is below "
                "recorded history and history cannot be un-spent", 3)
        entry_id = led.entry_add("budget_ceiling", float(ceiling), notes=json.dumps(
            {"resource": resource, "note": note or ""}))
        state = budget_state(led)[resource]
        return {"record_type": "budget_ceiling", "id": entry_id,
                "resource": resource, **state}
    finally:
        led.close()


def budget_estimate(resource: str, value: float, note: str = "",
                    root=None, actor: Optional[str] = None) -> dict:
    """Record a planning estimate. Estimates never refuse a charge: they are
    what the operator expected, kept beside what actually happened."""
    _budget_resource_ok(resource)
    if value < 0:
        raise InvestigateError("an estimate cannot be negative", 2)
    led = _budget_open(root)
    try:
        entry_id = led.entry_add("budget_estimate", float(value), notes=json.dumps(
            {"resource": resource, "note": note or ""}))
        state = budget_state(led)[resource]
        return {"record_type": "budget_estimate", "id": entry_id,
                "resource": resource, **state}
    finally:
        led.close()


def budget_amend(resource: str, ceiling: float, reason: str,
                 note: str = "", root=None, actor: Optional[str] = None,
                 authorized_by: Optional[str] = None) -> dict:
    """Amend a pre-registered ceiling — as a PROPOSAL or, with explicit
    authorization, as an effective amendment.

    Supplying a reason records intent; it is not authority. Without
    ``authorized_by`` the amendment is recorded as a pending proposal:
    the enforced ceiling does not move, charges keep refusing against the
    pre-registered ceiling, and the proposal is visible in status and in
    the close's budget envelope. An agent cannot grant itself a larger
    budget merely by writing a reason. ``authorized_by`` names the human
    or controlling orchestrator taking responsibility for the increase;
    it is an attestation recorded in the ledger, not a credential check —
    the trust boundary is operational (single controlling orchestrator),
    stated as a limitation.

    The reason is required either way — the same discipline as amending
    a locked design — and the amendment is appended, never overwriting
    the ceiling it replaces."""
    _budget_resource_ok(resource)
    if not reason or not reason.strip():
        raise InvestigateError(
            "an amendment needs a --reason: an unauthorized ceiling change "
            "is exactly what the amendment record exists to prevent", 2)
    if ceiling < 0:
        raise InvestigateError("a ceiling cannot be negative", 2)
    led = _budget_open(root)
    try:
        row = budget_state(led).get(resource)
        if not row or row["ceiling"] is None:
            raise InvestigateError(
                f"refused: {resource} has no ceiling to amend; pre-register "
                f"one first: investigate budget set {resource} "
                f"{_fmt_amount(ceiling)}", 3)
        if ceiling == row["ceiling"]:
            raise InvestigateError(
                f"refused: the {resource} ceiling is already "
                f"{_fmt_amount(ceiling)}; nothing to amend", 3)
        if ceiling < row["charged"]:
            raise InvestigateError(
                f"refused: {resource} has {_fmt_amount(row['charged'])} "
                f"charged; amending the ceiling to {_fmt_amount(ceiling)} is "
                "below recorded history and history cannot be un-spent", 3)
        meta = {"resource": resource, "reason": reason, "note": note or ""}
        if not (authorized_by and authorized_by.strip()):
            meta["proposed"] = True
        else:
            meta["authorized_by"] = authorized_by.strip()
        entry_id = led.entry_add("budget_amendment", float(ceiling),
                                 notes=json.dumps(meta))
        state = budget_state(led)[resource]
        out = {"record_type": "budget_amendment", "id": entry_id,
               "resource": resource, "reason": reason, **state}
        if meta.get("proposed"):
            out["proposed"] = True
            out["note_effective_ceiling"] = state["ceiling"]
        else:
            out["authorized_by"] = meta["authorized_by"]
        return out
    finally:
        led.close()


def budget_charge(resource: str, amount: float, note: str,
                  root=None, actor: Optional[str] = None) -> dict:
    """Charge consumed resource against the ledger. A charge past a hard
    ceiling REFUSES: exceeding a pre-registered ceiling requires an explicit
    amendment recorded first. Without a ceiling the charge is bookkeeping
    (returned with enforced: false) — no promise was made."""
    _budget_resource_ok(resource)
    if amount <= 0:
        raise InvestigateError("a charge must be positive", 2)
    if not note or not note.strip():
        raise InvestigateError(
            "a charge needs a --note saying what consumed it; accounting "
            "without attribution is not accounting", 2)
    led = _budget_open(root)
    try:
        row = budget_state(led).get(resource)
        if row and row["ceiling"] is not None:
            projected = round(row["charged"] + amount, 10)
            if projected > row["ceiling"] + 1e-9:
                proposal_note = ""
                if row.get("proposals"):
                    highest = max(p["ceiling"] for p in row["proposals"])
                    proposal_note = (
                        f" (a proposed amendment to {_fmt_amount(highest)} is "
                        "recorded but NOT authorized — a reason is intent, "
                        "not authority; enforcing the pre-registered "
                        "ceiling)")
                raise InvestigateError(
                    f"refused: charging {_fmt_amount(amount)} to {resource} "
                    f"would exceed the pre-registered ceiling "
                    f"({_fmt_amount(row['charged'])} charged + "
                    f"{_fmt_amount(amount)} > {_fmt_amount(row['ceiling'])}). "
                    "A ceiling is either enforced or amended BEFORE it is "
                    f"exceeded: investigate budget amend {resource} "
                    f"{_fmt_amount(max(projected, row['ceiling']))} "
                    f"--reason ... --authorized-by <human-or-orchestrator>"
                    f"{proposal_note}", 3)
        entry_id = led.entry_add("budget_charge", float(amount),
                                 notes=json.dumps(
                                     {"resource": resource, "note": note}))
        state = budget_state(led)[resource]
        return {"record_type": "budget_charge", "id": entry_id,
                "resource": resource, "amount": float(amount), **state}
    finally:
        led.close()


def budget_status(root=None, resource: Optional[str] = None) -> dict:
    led = _budget_open(root)
    try:
        state = budget_state(led)
        if resource:
            _budget_resource_ok(resource)
            if resource not in state:
                raise InvestigateError(
                    f"no budget rows for {resource!r}", 2)
            state = {resource: state[resource]}
        return {"record_type": "budget", "resources": state}
    finally:
        led.close()


def _guess_content_type(fname: str) -> str:
    """Best-effort content type for native (non-JSON) evidence artifacts."""
    ext = os.path.splitext(fname)[1].lower()
    return {".yaml": "text/yaml", ".yml": "text/yaml",
            ".log": "text/plain", ".txt": "text/plain",
            ".md": "text/markdown", ".csv": "text/csv",
            ".xml": "text/xml", ".html": "text/html",
            }.get(ext, "application/octet-stream")


def export_bundle(out: Optional[Path] = None, root=None,
                  actor: Optional[str] = None) -> dict:
    """Export the investigation as a portable, digest-manifested bundle."""
    import hashlib
    started = _now_pair()
    led = Ledger(resolve_root(root))
    try:
        root_p = resolve_root(root)
        preregs = []
        for r in led.db.execute("SELECT * FROM prereg ORDER BY id").fetchall():
            preregs.append({"id": r["id"], "status": r["status"],
                            "doc": json.loads(r["doc"]),
                            "created_at": r["created_at"],
                            "locked_at": r["locked_at"]})

        challenges = []
        for r in led.db.execute("SELECT * FROM challenges ORDER BY id").fetchall():
            challenges.append({"id": r["id"], "doc": json.loads(r["doc"]),
                               "created_at": r["created_at"]})

        hands = []
        for r in led.db.execute("SELECT * FROM hands ORDER BY id").fetchall():
            hands.append({"id": r["id"], "decision": r["decision"],
                          "arm": r["arm"],
                          "prompt": r["prompt"][:200] + "..." if len(r["prompt"]) > 200 else r["prompt"],
                          "raw": (r["raw"] or "")[:500],
                          "parsed": json.loads(r["parsed"]) if r["parsed"] else None,
                          "wall_seconds": r["wall_seconds"],
                          "created_at": r["created_at"]})

        # Extract the authoritative close bound to the active pre-registration.
        close_data = C.current_records(led)["close_doc"] or {}

        # Extract evidence entries AND embed their actual contents
        evidence = []
        for e in led.entries():
            if e["kind"] == "evidence":
                try:
                    meta = json.loads(e.get("notes") or "{}")
                    if meta.get("superseded_by"):
                        continue
                    ev = {"decision": e.get("decision", ""), "arm": e.get("arm", ""), **meta}
                    # Active evidence must be both present and byte-identical to
                    # the ingested digest. Never attach changed contents to an old
                    # hash or emit a bundle that only claims to carry a payload.
                    #
                    # Evidence types handled:
                    #   Local JSON  → verify digest, embed as parsed JSON
                    #   Local native (log/YAML/text) → verify digest, embed as
                    #     base64 (preserving original bytes)
                    #   External ([external]/ prefix) → preserve registration,
                    #     explicitly mark unavailable
                    #   Missing local file → refuse (digest integrity broken)
                    fname = meta.get("file", "")
                    if fname.startswith("[external]/"):
                        # External artifact: registered but payload was never
                        # local. The registration is evidence; the bytes are not.
                        ev["embedded"] = False
                        ev["availability"] = "external_unavailable"
                    elif fname:
                        found = False
                        for search_dir in [root_p.parent,
                                           root_p.parent / "arms" / (e.get("arm") or "")]:
                            fpath = search_dir / fname
                            if not fpath.exists():
                                # also try basename for legacy records
                                fpath = search_dir / os.path.basename(fname)
                                if not fpath.exists():
                                    continue
                            found = True
                            try:
                                raw = fpath.read_bytes()
                                actual_sha = hashlib.sha256(raw).hexdigest()[:16]
                                if meta.get("sha") and actual_sha != meta["sha"]:
                                    raise InvestigateError(
                                        f"export refused: evidence digest mismatch for {fname} "
                                        f"(recorded {meta['sha']}, actual {actual_sha}); re-ingest it", 3)
                                # Try JSON first; fall back to base64 for native artifacts
                                try:
                                    ev["data"] = json.loads(raw)
                                    ev["embedded"] = True
                                    ev["encoding"] = "json"
                                except json.JSONDecodeError:
                                    import base64
                                    ev["data_b64"] = base64.b64encode(raw).decode("ascii")
                                    ev["embedded"] = True
                                    ev["encoding"] = "base64"
                                    ev["content_type"] = _guess_content_type(fname)
                            except OSError as exc:
                                raise InvestigateError(
                                    f"export refused: unreadable evidence {fname}: {exc}", 3)
                            break
                        if not found:
                            raise InvestigateError(
                                f"export refused: active evidence file missing: {fname}", 3)
                    evidence.append(ev)
                except json.JSONDecodeError:
                    pass

        # Recorded expenditure, kept distinct from the budget ceiling: absent
        # entries mean nothing was recorded, never that nothing was spent.
        spend = sum(e["value"] or 0 for e in led.entries()
                    if e["kind"] == "acquisition_minutes")

        bundle = {
            "format": "investigate-bundle/v1",
            "exported_at": utc_now(),
            "investigation_id": led.investigation_id(),
            "schema_version": led.schema_version(),
            "episodes": E.export_episodes(led),
            "close": close_data if close_data else None,
            "evidence": evidence,
            "recorded_acquisition_minutes": spend,
            "execution_gate": led.gate_all(),
            "skill": {
                "name": "investigate",
                "install": "pipx install investigate-cli[mcp]",
                "register": "per-client setup: docs/verify-install.md in the repo",
                "invoke": "/investigate <your engineering question>",
                "method_cards": 7,
                "cli": "pip install investigate-cli"
            },
            "question": led.meta("question"),
            "presentation": json.loads(led.meta("presentation")) if led.meta("presentation") else None,
            "preregistrations": preregs,
            "challenges": challenges,
            "arms": led.arms(),
            "hands": hands,
            "entries": led.entries(),
            "gathered": led.gather_all(),
        }

        # digest manifest for integrity
        canonical = json.dumps(bundle, sort_keys=True)
        bundle["manifest"] = {
            "digest": hashlib.sha256(canonical.encode()).hexdigest(),
            "prereg_count": len(preregs),
            "challenge_count": len(challenges),
            "hand_count": len(hands),
            "entry_count": len(bundle["entries"]),
        }

        out_path = Path(out) if out else root_p.parent / "investigation_bundle.json"
        out_path.write_text(json.dumps(bundle, indent=1, sort_keys=True))
        _finish_event(root_p, "export", started, str(out_path), "ok", actor)
        return {"record_type": "export", "path": str(out_path),
                "digest": bundle["manifest"]["digest"][:16],
                "investigation_id": bundle["investigation_id"],
                "preregs": len(preregs), "challenges": len(challenges),
                "hands": len(hands)}


    finally:
        led.close()

def share(publish_gist: bool = False, public: bool = False,
          no_inline: bool = False, root=None,
          actor: Optional[str] = None) -> dict:
    """Export, optionally inline the viewer, optionally upload a gist.
    Local by default: nothing leaves the machine unless explicitly requested.
    Publishing is its own explicit intent and ALWAYS requires a locked
    pre-registration — public visibility changes who can read a result, not
    whether a draft counts as one (the share/publish lock)."""
    import os
    import subprocess as sp
    started = _now_pair()
    led = Ledger(resolve_root(root))
    try:
        root_p = resolve_root(root)
        pr = led.prereg_latest()
        requires_lock = publish_gist or not public
        if requires_lock and (not pr or pr["status"] != "locked"):
            raise InvestigateError(
                "refused: share requires a locked pre-registration "
                "(an unlocked investigation is a draft, not a result; "
                "publishing additionally requires it even when public)", 3)
        export_path = root_p.parent / "investigation_bundle.json"
        record = export_bundle(export_path, root=root_p)
        if record.get("record_type") == "error":
            raise InvestigateError(record["message"], 3)
        viewer_src = Path(__file__).parent / "viewer" / "view.html"
        if not viewer_src.exists():
            viewer_src = Path(__file__).parent.parent.parent / "viewer" / "view.html"
        if not viewer_src.exists():
            viewer_src = Path("viewer/view.html")
        inline_html = None
        if viewer_src.exists() and not no_inline:
            vs = viewer_src.read_text()
            bundle_json = export_path.read_text()
            # The bundle is untrusted text: it goes in as a JSON-escaped string
            # literal with every '<' escaped to <, so no '</script>'
            # sequence can break out of the element, and JSON.parse restores it.
            js_literal = json.dumps(bundle_json).replace("<", "\\u003c")
            inline = vs.replace(
                "<script>",
                f'<script>window._embeddedBundle = JSON.parse({js_literal});</script>\n<script>')
            inline_path = root_p.parent / "investigation.html"
            inline_path.write_text(inline)
            inline_html = str(inline_path)

        if not publish_gist:
            _finish_event(root_p, "share", started, "local", "ok", actor)
            return {"record_type": "share", "mode": "local",
                    "inline_html": inline_html,
                    "bundle_path": str(export_path),
                    "note": "local artifacts only; pass publish to "
                            "upload the bundle as a (secret) GitHub gist"}

        gh = sp.run(["gh", "gist", "create", str(export_path),
                     "--desc", f"Investigation: {(led.meta('question') or 'untitled')[:60]}",
                     "--filename", "investigation_bundle.json"] +
                    (["--public"] if public else []),
                   capture_output=True, text=True,
                   env={k: v for k, v in os.environ.items()})
        if gh.returncode != 0:
            _finish_event(root_p, "share", started, "gist", "error", actor)
            return {"record_type": "share", "mode": "local-only",
                    "bundle_path": str(export_path),
                    "note": "gist creation failed (gh auth?); share the file directly"}
        gist_url = gh.stdout.strip().splitlines()[-1]
        gist_id = gist_url.rstrip("/").split("/")[-1]
        raw_url = None
        detail = sp.run(["gh", "api", f"gists/{gist_id}"], capture_output=True,
                        text=True, env={k: v for k, v in os.environ.items()})
        if detail.returncode == 0:
            try:
                raw_url = json.loads(detail.stdout)["files"] \
                    ["investigation_bundle.json"]["raw_url"]
            except (json.JSONDecodeError, KeyError):
                raw_url = None
        if not raw_url:
            raw_url = f"{gist_url}#file-investigation_bundle-json"
        viewer_url = f"https://remyxai.github.io/investigate/viewer/view.html?gist={gist_id}"
        _finish_event(root_p, "share", started, f"gist:{gist_id}", "ok", actor)
        return {
            "record_type": "share",
            "mode": "gist",
            "gist_url": gist_url,
            "viewer_url": viewer_url,
            "raw_bundle_url": raw_url,
            "inline_html": inline_html,
            "bundle_path": str(export_path),
            "note": "viewer for humans; raw JSON for agents"
        }
    finally:
        led.close()


def ledger_summary(root=None) -> dict:
    led = Ledger(resolve_root(root))
    try:
        pr = led.prereg_latest()
        return {
            "investigation_id": led.investigation_id(),
            "question": led.meta("question"),
            "presentation": json.loads(led.meta("presentation")) if led.meta("presentation") else None,
            "prereg_status": pr["status"] if pr else None,
            "arms": [a["name"] for a in led.arms()],
            "entries": [{"kind": r["kind"], "value": r["value"], "arm": r["arm"],
                         "decision": r["decision"]} for r in led.entries()],
        }
    finally:
        led.close()


def context(ref: Optional[str] = None, fmt: str = "json", root=None,
            registry_dirs: Optional[list] = None) -> str:
    """Build and render the continuation projection.

    When registry_dirs is supplied, the compiler selects relevant prior
    claims and includes them in the projection (inside the digest), so
    MCP agents get compiled knowledge automatically.
    """
    led = Ledger(resolve_root(root))
    if ref:
        if fmt != "json":
            raise InvestigateError("ref context currently supports json only", 2)
        return json.dumps(C.resolve_ref(led, ref), indent=1,
                          ensure_ascii=False, sort_keys=True) + "\n"
    ctx = C.build_context(led)
    # Compile prior knowledge if registry dirs are authorized
    if registry_dirs:
        from . import registry as R
        from . import compiler as Comp
        scan_stats: dict = {}
        reg = R.scan([Path(d) for d in registry_dirs], stats=scan_stats)
        question = led.meta("question") or ""
        design_ctx = ""
        pr = led.prereg_latest()
        if pr:
            try:
                doc = json.loads(pr["doc"])
                parts = [doc.get("question", "")]
                for alt in doc.get("alternatives", []):
                    parts.append(alt.get("name", "") + " " + alt.get("description", ""))
                for unk in doc.get("critical_unknowns", []):
                    parts.append(unk)
                design_ctx = " ".join(parts)
            except (json.JSONDecodeError, TypeError):
                pass
        compiled = Comp.compile_knowledge(
            question, design_ctx, reg,
            exclude_investigation=led.investigation_id()) if reg else []
        if compiled:
            ctx["prior_knowledge"] = compiled
        # Never silent: a scan that indexed nothing must say so, or an
        # empty reuse result is indistinguishable from a no-op. Dropped
        # malformed content is reported too — its removal from retrieval
        # is deliberate and visible, never silent.
        ctx["knowledge_scan"] = {
            "stores": len(reg),
            "claims_indexed": sum(len(e.get("claims", []))
                                  for e in reg),
            "claims_returned": len(compiled),
            **({"records_dropped": scan_stats["dropped"]}
               if scan_stats.get("dropped") else {}),
            **({"symlinked_record_files_rejected":
               scan_stats["symlinked_record_files"]}
               if scan_stats.get("symlinked_record_files") else {}),
        }
        # Recompute using the SAME canonical digest function
        C.recompute_digest(ctx)
    led.close()
    return C.render_context(ctx, fmt)


def resume(root=None) -> dict:
    led = Ledger(resolve_root(root))
    ctx = C.build_context(led)
    pr = led.prereg_latest()
    interrupted = []
    for o in led.orphan_decisions():
        state = dispatch_liveness(o["marker_notes"])
        interrupted.append({"decision": o["id"], "arm": o["arm"],
                            "started": o["created_at"], "label": o["label"],
                            "liveness": state})
    return {
        "question": ctx["investigation"]["question"],
        "presentation": ctx.get("presentation_summary"),
        "prereg": pr["status"] if pr else "none",
        "cleared_to_dispatch": ctx["lifecycle"]["cleared_to_dispatch"],
        "blocker": ctx["lifecycle"]["blocker"],
        "gathered": ctx["counts"]["gathered"],
        "arms": [a["name"] for a in led.arms()],
        "hands": ctx["counts"]["hands"],
        "interrupted_hands": interrupted,
        "lifecycle": ctx["lifecycle"]["state"],
        "context_digest": ctx["source"]["digest"],
    }


# --- execution lifecycle: dispatch recovery --------------------------------
# Three states a recorded execution attempt can occupy, kept distinct
# throughout: ATTEMPTED (a dispatch started), COMPLETED (a hand was recorded
# and is usable), and SATISFIED (the evidence obligation the work existed to
# meet is met by captured evidence). Collapsing these is how failed or
# insufficient work disappears from the outstanding-work list.

EXECUTION_PROVENANCE = ("directly_observed", "tool_attested", "actor_reported")


def _process_start_ticks(pid: int) -> Optional[int]:
    """Linux /proc start time of a pid (field 22), for pid-reuse safety."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            # the comm field is parenthesised and may contain spaces
            tail = f.read().rsplit(b")", 1)[1].split()
        return int(tail[19])  # field 22 overall; 3 fields precede the comm
    except (OSError, IndexError, ValueError):
        return None


def dispatch_liveness(marker_notes: str) -> str:
    """Classify a dispatch_started marker as live, dead, or foreign.

    A marker without a hand is ambiguous by construction: it is both the
    state of an interrupted dispatch and of one currently running. The
    marker therefore carries the spawning process identity, and recovery
    is decided by liveness, never by absence alone:
      - live    same host, pid still running AND its /proc start time
                matches the stamp (a recycled pid of a different process
                does not masquerade as live) -> a concurrent invocation
                must NOT reconcile it
      - dead    same host, pid gone or start time differs -> interrupted;
                reconciliation is the correct recovery
      - foreign different host -> unverifiable here; refuse and require
                the explicit operator override (--reconcile), since a
                dead remote process cannot be proven from this host

    This function classifies LEDGER MARKERS only.  Dispatch lock files are
    managed by the OS flock: an acquired flock means the holder is alive;
    a released flock means they are gone.  Lock file content is diagnostic
    and must not drive liveness decisions.
    """
    try:
        meta = json.loads(marker_notes or "{}")
    except json.JSONDecodeError:
        return "dead"  # unparseable markers predate pid stamping: legacy
    pid, host = meta.get("pid"), meta.get("hostname", "")
    if not isinstance(pid, int):
        return "dead"
    if host and host != socket.gethostname():
        return "foreign"
    # Platform-agnostic existence check (works on Linux, macOS, etc.).
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except PermissionError:
        pass  # process exists; we just lack permission to signal it
    # Linux /proc start-ticks guard: verify the pid was not recycled.
    # When /proc is unavailable (non-Linux) current is None; in that case
    # we cannot verify recycling but os.kill already confirmed existence —
    # stay conservative and do not declare the process dead.
    stamped = meta.get("start_ticks")
    current = _process_start_ticks(pid)
    if current is not None and stamped is not None and int(stamped) != current:
        return "dead"  # pid recycled: the stamped process is gone
    return "live"


def dispatch_lock_path(root: Path, arm: str) -> Path:
    return Path(root) / "locks" / f"dispatch-{arm}.lock"


def acquire_dispatch_lock(root: Path, arm: str) -> Optional[dict]:
    """Atomically reserve an arm for dispatch via an OS-backed flock.

    Uses ``fcntl.flock(LOCK_EX|LOCK_NB)`` (Linux, macOS).  The lock FILE
    is permanent: it is created on the first acquisition and left on disk
    indefinitely.  An unlocked file is not a reservation; only a held flock
    is.  This eliminates the unlink-then-recreate race: two concurrent
    callers always contend on the same inode via the OS flock, so exactly
    one wins atomically.

    Dead holders are handled without any explicit detection: the OS releases
    their flock on process exit, so the next ``flock(LOCK_EX|LOCK_NB)``
    call against the same file simply succeeds.

    Returns None on success (this process now holds the reservation) or
    a diagnostic dict if the arm is already reserved.  The returned dict
    is for error messages only — a failed flock is authoritative evidence
    of contention regardless of what the file contains.

    Platforms without ``fcntl`` (Windows) are explicitly unsupported:
    calling this function raises ``OSError`` rather than silently falling
    back to a weaker mechanism.
    """
    if not _HAS_FLOCK:
        raise OSError(
            "dispatch locking requires fcntl (Linux / macOS); "
            "Windows is not currently supported")
    key = (str(root), arm)
    if key in _lock_fds:
        return _lock_fds[key][1]  # reentrancy: already held by this process
    path = dispatch_lock_path(root, arm)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = {"pid": os.getpid(), "hostname": socket.gethostname(),
             "arm": arm, "started_at": utc_now()}
    ticks = _process_start_ticks(os.getpid())
    if ticks is not None:
        stamp["start_ticks"] = ticks
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    except BlockingIOError:
        # Flock held: the arm is reserved.  Read the stamp for the error
        # message; if the content is unreadable that is still authoritative
        # contention — return a minimal dict so the caller can report it.
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            content = os.read(fd, 8192).decode("utf-8", errors="replace")
            holder = json.loads(content)
        except (OSError, json.JSONDecodeError, ValueError):
            holder = {"arm": arm}
        os.close(fd)
        return holder
    # Acquired.  Overwrite content atomically under the held flock.
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, json.dumps(stamp).encode())
    _lock_fds[key] = (fd, stamp)
    return None


def release_dispatch_lock(root: Path, arm: str) -> None:
    """Release the flock and close the descriptor.

    The lock file is intentionally left on disk.  An unlocked file is
    not a reservation; subsequent acquisitions reuse the same inode via
    flock, ensuring all callers contend on a single OS primitive rather
    than racing to create a new file after an unlink.
    """
    key = (str(root), arm)
    entry = _lock_fds.pop(key, None)
    if entry is None:
        return
    fd, _stamp = entry
    try:
        _fcntl.flock(fd, _fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def reconcile_orphans(led: Ledger, arm: Optional[str] = None,
                      force: bool = False) -> dict:
    """Reconcile interrupted dispatches before a new one is spawned.

    Dead orphans are marked hand_failure (outcome unknown) so the ledger
    records the interruption instead of erasing it. Live orphans are
    NEVER reconciled — not even by the override, which exists for
    dispatches whose liveness cannot be verified (foreign hosts), not for
    ones known to be running. Forcing reconciliation of a live dispatch
    would mark active work failed and invite duplicate execution.
    """
    reconciled, live, foreign = [], [], []
    for orphan in led.orphan_decisions(arm=arm):
        state = dispatch_liveness(orphan["marker_notes"])
        if state == "live":
            live.append(orphan)
        elif state == "foreign" and not force:
            foreign.append(orphan)
        else:
            led.entry_add("hand_failure", 1.0, decision=orphan["id"],
                          arm=orphan["arm"],
                          notes=json.dumps({
                              "reason": "interrupted_dispatch",
                              "marker": orphan["marker_entry"],
                              "started_at": orphan["created_at"],
                              "liveness": state,
                              "forced": bool(force),
                              "note": "outcome unknown; reconciled on resume; "
                                      "superseded by any hand this invocation "
                                      "records"}))
            reconciled.append(orphan)
    return {"reconciled": reconciled, "live": live, "foreign": foreign}


def completed_hands(led: Ledger, since_ts: str,
                    arm: Optional[str] = None) -> list[dict]:
    """Hands under the active design that COMPLETED: a hand row exists,
    its decision carries no hand_failure, AND the hand parsed. Legacy
    unparseable hands that predate failure recording count as failed
    attempts here — they must not block ordinary re-dispatch."""
    out = []
    for h in led.hands_since(since_ts, arm=arm):
        if led.decision_failure(h["decision"]) is not None:
            continue
        try:
            parsed = json.loads(h["parsed"] or "{}")
        except json.JSONDecodeError:
            parsed = {}
        if parsed.get("parse_ok"):
            out.append(h)
    return out


def failed_attempts(led: Ledger, since_ts: str,
                    arm: Optional[str] = None) -> list[dict]:
    """Attempted-but-not-completed hands under the active design: anything
    recorded that is not in completed_hands — including legacy hands that
    predate failure recording (unparseable, no hand_failure entry)."""
    done = {h["id"] for h in completed_hands(led, since_ts, arm=arm)}
    return [h for h in led.hands_since(since_ts, arm=arm)
            if h["id"] not in done]


# --- external execution ingestion ------------------------------------------

def record_external_execution(command: list[str], actor: str,
                              exit_code: int, rung: Optional[int] = None,
                              execution_provenance: str = "actor_reported",
                              governing_design: Optional[str] = None,
                              wall_seconds: Optional[float] = None,
                              note: str = "", root=None) -> dict:
    """Record an execution that happened outside this process (the
    developer's own pytest, a CI run, a wrapper script) as real ledger
    work. Mechanically preserved with honest provenance:

    - ``execution_provenance`` records HOW the facts are known
      (directly_observed | tool_attested | actor_reported). Preserving
      what was supplied is not the same as having observed it; the
      knowledge layer's integrity depends on the distinction being data.
    - ``command`` is preserved in full — every argument, quoted values
      intact. Truncation is a display concern and belongs to display.
    - ``exit_code`` is recorded, never normalized: a failed run is an
      ATTEMPT, not a completion, and grounding logic treats it as such.
    - ``governing_design`` binds the work to the committed design version
      it was performed under (``preregistration:<id>``). A rung tag
      without this binding cannot ground the ladder (historical tags
      must not silently satisfy amended requirements).
    """
    if execution_provenance not in EXECUTION_PROVENANCE:
        raise InvestigateError(
            f"execution_provenance '{execution_provenance}' not in "
            f"{list(EXECUTION_PROVENANCE)}", 2)
    led = Ledger(resolve_root(root))
    try:
        pr = led.prereg_latest()
        active_ref = f"preregistration:{pr['id']}" if pr else None
        if governing_design is not None and pr is not None \
                and governing_design != active_ref:
            raise InvestigateError(
                f"refused: governing_design '{governing_design}' is not the "
                f"active committed design ({active_ref}); work is bound to "
                "the design it was performed under, not re-attributed later",
                3)
        meta = {"command": [str(c) for c in command],
                "actor": actor,
                "returncode": int(exit_code),
                "execution_provenance": execution_provenance,
                "governing_design": governing_design}
        if rung is not None:
            meta["ladder_rung"] = int(rung)
        if wall_seconds is not None:
            meta["wall_seconds"] = round(float(wall_seconds), 3)
        if note:
            meta["note"] = note
        eid = led.entry_add("external_execution", 0.0, notes=json.dumps(meta))
        return {"record_type": "external_execution", "entry": eid,
                "returncode": int(exit_code),
                "execution_provenance": execution_provenance,
                "governing_design": governing_design,
                "ladder_rung": meta.get("ladder_rung"),
                "active_design": active_ref}
    finally:
        led.close()


# --- capture audit ----------------------------------------------------------

def capture_audit(led: Ledger, pr: dict) -> dict:
    """Close-time reconciliation of executed-vs-recorded work.

    Mechanical, never semantic: it compares what the ledger says was
    executed against what the ledger says was captured, and reports the
    differences as gap kinds. Completion semantics are NOT re-derived
    here — receipt-to-execution validation is the shared reconciliation
    module (used identically by the live grounding derivation), so the
    audit and the projection cannot disagree. It does not invent
    validity, does not promote attempts to completions, and does not let
    one execution stand proxy for every receipt.
    """
    from . import reconciliation as R
    lock_at = pr["locked_at"] or pr["created_at"]
    active_ref = f"preregistration:{pr['id']}"
    hands = led.hands_since(lock_at)
    entries = [e for e in led.entries() if e.get("created_at", "") >= lock_at]

    direct_execs = [e for e in entries if e["kind"] == "direct_execution"]
    ext_execs = []
    for e in entries:
        if e["kind"] != "external_execution":
            continue
        meta = R._meta(e)
        meta["entry_id"] = e["id"]
        ext_execs.append(meta)
    receipts = []
    for e in entries:
        if e["kind"] != "receipt":
            continue
        meta = R._meta(e)
        meta["entry_id"] = e["id"]
        receipts.append(meta)

    gaps: list[dict] = []

    def gap(kind: str, summary: str, ref: Optional[str]) -> None:
        gaps.append({"kind": kind, "summary": summary, "ref": ref})

    # Attempted vs completed vs satisfied — through the shared module.
    satisfied_rungs: set = set()
    for m in ext_execs:
        if m.get("ladder_rung") is None:
            continue
        binding = R.rung_binding_check(m, "external_execution", active_ref)
        if binding:
            gap(binding[0], binding[1],
                f"external_execution:{m['entry_id']}")
        if m.get("returncode") != 0:
            gap("rung_attempt_failed",
                f"external execution {m['entry_id']} tagged rung "
                f"{m['ladder_rung']} exited {m.get('returncode')} — an "
                "attempt, not a completion; it must not ground the rung",
                f"external_execution:{m['entry_id']}")
    for r in receipts:
        if r.get("ladder_rung") is None:
            continue
        binding = R.rung_binding_check(r, "receipt", active_ref)
        if binding:
            gap(binding[0], binding[1], f"receipt:{r['entry_id']}")
        if r.get("claims") and not r.get("validity_conditions"):
            gap("claims_without_validity",
                f"receipt {r['entry_id']} records claims with no validity "
                "conditions — the conditions under which they hold are "
                "part of the claim",
                f"receipt:{r['entry_id']}")
        ok, _exec, failure = R.receipt_execution_check(led, r, active_ref)
        if ok:
            satisfied_rungs.add(r.get("ladder_rung"))
        elif failure:
            gap(failure[0], failure[1], f"receipt:{r['entry_id']}")

    # Ladder grounding summary against registered rungs. A rung counts as
    # grounded only at the SATISFIED level here (receipt-reconciled); a
    # completed-but-uncaptured execution is reported by the projection's
    # live derivation as `executed`, and by the receipt-less case below.
    ladder_rungs = {step.get("fidelity") for step in
                    (json.loads(pr["doc"]).get("experiment_ladder") or [])
                    if isinstance(step, dict)}
    ungrounded = sorted(r for r in ladder_rungs
                        if r is not None and r not in satisfied_rungs)
    if ungrounded:
        gap("capture_ungrounded_rungs",
            f"ladder rung(s) {ungrounded} executed under no grounding "
            "record — unexecuted, or executed outside the recorded "
            "channels", None)

    return {"executed_hands": len(hands),
            "direct_executions": len(direct_execs),
            "external_executions": len(ext_execs),
            "receipts": len(receipts),
            "gaps": gaps}


# --- explicit knowledge capture -------------------------------------------
# Three record types that close the persistence loop: observations
# (measurements with scope), knowledge claims (findings with supporting
# evidence), and knowledge applications (which prior finding influenced
# which decision). These are thin capture primitives — the intelligence
# that decides what to capture is the agent, not this code.

def _claims_citing(led: Ledger, ref: str) -> list[dict]:
    """Claims whose source_refs cite ``ref`` (e.g. 'observation:4')."""
    out = []
    for e in led.entries():
        if e["kind"] != "knowledge_claim":
            continue
        meta = doc_notes(e)
        if not meta:
            continue
        refs = [str(r) for r in meta.get("source_refs", [])]
        if ref in refs:
            out.append({"entry": e["id"],
                        "statement": (meta.get("statement", "") or "")[:80]})
    return out


def _observation_supersede_state(meta: dict) -> Optional[str]:
    """Refusal reason if the observation is no longer active, else None."""
    if meta.get("voided_by"):
        reason = meta.get("void_reason", "no reason recorded")
        return f"already voided ({reason})"
    if meta.get("superseded_by"):
        return f"already superseded by {meta['superseded_by']}"
    return None


def record_observation(measured_property: str, value, conditions: str,
                       instrument: str, provenance: str = "directly_observed",
                       established_scope: Optional[str] = None,
                       intervention_ref: Optional[str] = None,
                       supersedes: Optional[int] = None,
                       decision_refs: Optional[list] = None,
                       root=None) -> dict:
    """Record an explicit measurement with its scope and provenance.

    intervention_ref is required (the LC contract requires it): the
    execution that produced this measurement must be recorded first.
    Validates at capture time.

    decision_refs names the recorded DECISIONS this measurement speaks
    to (close:<id> entries) — the structured link that lets a later
    report attribute a post-adoption observation to the adoption it
    measures, instead of guessing from timestamps.

    supersedes records a CORRECTION: the new observation replaces the
    mis-captured entry ``supersedes``. The original row is preserved with
    a forward superseded_by link (the claim-lifecycle pattern) — nothing
    retro-edits its values, historical receipts, or decision-time
    knowledge. Claims citing the corrected observation are surfaced in
    the return value for reassessment.
    """
    if not intervention_ref:
        raise InvestigateError(
            "intervention_ref is required: record the execution that produced "
            "this measurement first (investigate run / record-external)", 2)
    led = Ledger(resolve_root(root))
    try:
        if intervention_ref:
            if ":" not in intervention_ref:
                raise InvestigateError(
                    f"intervention_ref must be typed (direct_execution:<id> "
                    f"or external_execution:<id>), got {intervention_ref!r}", 2)
            kind, _, num = intervention_ref.partition(":")
            if kind not in ("direct_execution", "external_execution"):
                raise InvestigateError(
                    f"intervention_ref kind must be direct_execution or "
                    f"external_execution, got {kind!r}", 2)
            try:
                entry = led.entry_get(int(num))
                if entry is None or entry["kind"] != kind:
                    raise InvestigateError(
                        f"intervention_ref {intervention_ref} does not "
                        f"resolve to a {kind} entry", 3)
            except ValueError:
                raise InvestigateError(
                    f"intervention_ref ID must be an integer", 2)
        meta = {"measured_property": measured_property,
                "value": value,
                "conditions": conditions,
                "instrument": instrument,
                "provenance": provenance}
        if established_scope:
            meta["established_scope"] = established_scope
        if intervention_ref:
            meta["intervention_ref"] = intervention_ref
        if decision_refs:
            validated_refs = []
            # decision refs may cross investigations: a post-adoption
            # observation usually happens in a LATER investigation than
            # the adoption it measures. Cross-investigation refs are
            # workspace-qualified (<investigation-dir>:close:<id>) so a
            # bare local id can never be misread as another
            # investigation's decision with the same number.
            from .objective import find_objective
            ws = find_objective(led.root)
            ws = ws.parent if ws else led.root.parent
            for dref in decision_refs:
                target_dir, _, local = dref.partition(":close:")
                if local:
                    db_path = ws / target_dir / ".investigate" / "ledger.db"
                    try:
                        tdb = sqlite3.connect(
                            f"file:{db_path}?mode=ro", uri=True)
                        row = tdb.execute(
                            "select kind from entries where id=?",
                            (int(local),)).fetchone()
                        tdb.close()
                    except (sqlite3.Error, ValueError):
                        row = None
                    ok = row is not None and row[0] == "close"
                else:
                    kind, _, num = dref.partition(":")
                    try:
                        did = int(num)
                    except ValueError:
                        did = -1
                    entry = led.entry_get(did) if did > 0 else None
                    ok = (kind == "close" and entry is not None
                          and entry["kind"] == "close")
                if not ok:
                    raise InvestigateError(
                        f"decision_ref must be close:<id> in this ledger or "
                        f"<investigation-dir>:close:<id> in this workspace; "
                        f"got {dref!r}", 2)
                validated_refs.append(dref)
            meta["decision_refs"] = validated_refs
        affected_claims: list[dict] = []
        if supersedes is not None:
            prior = led.entry_get(supersedes)
            if prior is None:
                raise InvestigateError(
                    f"supersedes entry {supersedes} does not exist", 3)
            if prior["kind"] != "observation":
                raise InvestigateError(
                    f"supersedes entry {supersedes} is a {prior['kind']}, "
                    f"not an observation", 3)
            prior_meta = doc_notes(prior) or {}
            inactive = _observation_supersede_state(prior_meta)
            if inactive:
                raise InvestigateError(
                    f"refused: observation {supersedes} is {inactive}; "
                    f"supersede the active replacement instead", 3)
            meta["supersedes"] = f"observation:{supersedes}"
            affected_claims = _claims_citing(led, f"observation:{supersedes}")
        # Atomic correction: insert the replacement and mark the prior in
        # one transaction — if either fails, neither takes effect.
        with led.db:
            cur = led.db.execute(
                "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("", "", "observation", 0.0, json.dumps(meta), utc_now()))
            eid = cur.lastrowid
            if supersedes is not None:
                prior_meta = json.loads(
                    led.entry_get(supersedes).get("notes") or "{}")
                prior_meta["superseded_by"] = f"observation:{eid}"
                led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                               (json.dumps(prior_meta), supersedes))
        out = {"record_type": "observation", "entry": eid, **meta}
        if supersedes is not None:
            out["correction"] = {
                "superseded_entry": supersedes,
                # reassessment surface: claims still citing the corrected
                # observation. Read-only — revising them is a human decision.
                "affected_claims": affected_claims,
            }
        return out
    finally:
        led.close()


def void_observation(entry_id: int, reason: str, root=None) -> dict:
    """Mark an observation unusable WITHOUT a replacement .

    An accident or invalid capture that has no corrected value to offer
    is voided, not superseded. The original row is preserved with a
    forward voided_by link; an audit entry (kind observation_void)
    carries the reason; claims citing the voided observation are
    surfaced in the return value for reassessment. Nothing retro-edits
    the original values, historical receipts, or decision-time records.
    """
    if not reason or not reason.strip():
        raise InvestigateError(
            "reason is required: state why the observation is unusable "
            "(no replacement is being offered)", 2)
    led = Ledger(resolve_root(root))
    try:
        target = led.entry_get(entry_id)
        if target is None:
            raise InvestigateError(
                f"entry {entry_id} does not exist", 3)
        if target["kind"] != "observation":
            raise InvestigateError(
                f"entry {entry_id} is a {target['kind']}, not an "
                f"observation (claims supersede via 'claim --supersedes')", 3)
        target_meta = doc_notes(target) or {}
        inactive = _observation_supersede_state(target_meta)
        if inactive:
            raise InvestigateError(
                f"refused: observation {entry_id} is {inactive}", 3)
        affected_claims = _claims_citing(led, f"observation:{entry_id}")
        audit = {"target_entry": entry_id,
                 "target_kind": "observation",
                 "reason": reason.strip(),
                 "affected_claims": affected_claims}
        with led.db:
            cur = led.db.execute(
                "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("", "", "observation_void", 0.0, json.dumps(audit),
                 utc_now()))
            void_id = cur.lastrowid
            target_meta["voided_by"] = f"observation_void:{void_id}"
            target_meta["void_reason"] = reason.strip()
            led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                           (json.dumps(target_meta), entry_id))
        return {"record_type": "observation_void", "entry": void_id,
                "voided": entry_id, "reason": reason.strip(),
                "affected_claims": affected_claims}
    finally:
        led.close()


#: Source-reference kinds the LC projection resolves (lc_export's maps).
#: Keep in sync with lc_export.py - anything else is carried through as
#: an unresolved string and can never ground the claim.
_CLAIM_SOURCE_KINDS = ("observation", "evidence", "receipt")


def claim_capture_identity(
        statement: str, knowledge_type: str, source_refs: list,
        applicability_conditions: str, exclusion_conditions: str,
        established_scope: Optional[str] = None,
        claim_scope: Optional[str] = None,
        category: Optional[str] = None) -> str:
    """Deterministic capture identity for idempotent claim capture.

    The same capture retried (network retry, agent replay,
    session crash) must land on ONE active claim, not N. The identity is
    a content hash over every field the capture asserts — deliberately
    INCLUDING source_refs: a distinct source set is distinct provenance
    and is preserved as a separate claim (note: distinct provenance is
    not, by itself, a claim of statistically independent corroboration).
    Deliberately EXCLUDING nothing semantic and adding nothing volatile
    (no timestamps, no entry ids): byte-identical captures collide,
    applicability/exclusion edits do not. This is deterministic identity,
    NOT semantic deduplication — rewording the same finding still lands
    as a new claim.
    """
    basis = {
        "statement": statement,
        "knowledge_type": knowledge_type,
        "category": category or "",
        "established_scope": established_scope or "",
        "claim_scope": claim_scope or "",
        "applicability_conditions": applicability_conditions,
        "exclusion_conditions": exclusion_conditions,
        "source_refs": sorted(str(r) for r in source_refs),
    }
    return hashlib.sha256(
        json.dumps(basis, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:32]


def reconcile_claim_duplicates(root=None) -> dict:
    """Explicit reconciliation of duplicate claim captures.

    For claims recorded BEFORE capture identity existed (and for any that
    bypassed it): compute each claim's identity, give the FIRST capture
    (lowest rowid) ownership of it, and mark every later identical
    capture ``duplicate_of`` the first. Duplicates are PRESERVED as audit
    evidence — never deleted, never superseded (supersession asserts
    correction; duplication asserts identity) — but they are excluded
    from active-knowledge projections (context, registry, LC export) so
    they cannot inflate apparent support.

    Idempotent: a second run finds nothing new to reconcile.
    """
    led = Ledger(resolve_root(root))
    seen: dict[str, int] = {}
    pairs, skipped_superseded = [], 0
    with led.db:
        for e in led.entries():
            if e["kind"] != "knowledge_claim":
                continue
            meta = doc_notes(e) or {}
            if meta.get("duplicate_of"):
                continue  # already reconciled
            if meta.get("superseded_by"):
                # A superseded chain member: its identity belongs to
                # whichever version is ACTIVE; reconciling dead versions
                # would mark the wrong thing duplicate.
                skipped_superseded += 1
                continue
            identity = meta.get("capture_identity") or claim_capture_identity(
                meta.get("statement", ""), meta.get("knowledge_type", ""),
                meta.get("source_refs", []),
                meta.get("applicability_conditions", ""),
                meta.get("exclusion_conditions", ""),
                meta.get("established_scope"), meta.get("claim_scope"),
                meta.get("category"))
            owner = seen.get(identity)
            if owner is None:
                seen[identity] = e["id"]
                led.db.execute(
                    "INSERT OR IGNORE INTO claim_identity"
                    "(capture_identity, entry_id) VALUES(?,?)",
                    (identity, e["id"]))
                if not meta.get("capture_identity"):
                    meta["capture_identity"] = identity
                    led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                                   (json.dumps(meta), e["id"]))
                continue
            meta["duplicate_of"] = owner
            if not meta.get("capture_identity"):
                meta["capture_identity"] = identity
            led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                           (json.dumps(meta), e["id"]))
            pairs.append({"duplicate": e["id"], "kept": owner,
                          "capture_identity": identity})
    return {"record_type": "claim_duplicate_reconciliation",
            "reconciled": len(pairs), "pairs": pairs,
            "skipped_superseded_versions": skipped_superseded,
            "note": ("duplicates preserved as audit evidence, excluded "
                     "from active knowledge; rerun is idempotent")}


def record_claim(statement: str, knowledge_type: str,
                 source_refs: list[str],
                 applicability_conditions: str,
                 exclusion_conditions: str,
                 established_scope: Optional[str] = None,
                 claim_scope: Optional[str] = None,
                 category: Optional[str] = None,
                 authority_class: Optional[str] = None,
                 authority_ref: Optional[str] = None,
                 supersedes: Optional[object] = None,
                 root=None) -> dict:
    """Record a scoped knowledge claim with its supporting evidence.

    Validates at capture time: source_refs must be non-empty, supersedes
    must reference an existing knowledge_claim entry. Revision is atomic:
    the prior claim is only marked superseded after the new claim is
    successfully recorded.

    supersedes is either a local entry id (int / digit string) or a
    stable LC claim identity ("lc_kc_inv_<iid>_<entry>") from another
    investigation . Local supersedes bumps version and marks
    the prior in this ledger; external supersedes keeps version 1 — the
    predecessor lives in another investigation's ledger and the link is
    materialized at export time against include-bundles / the registry.
    Applications citing the external predecessor are surfaced in the
    return value as decisions potentially affected.
    """
    if isinstance(supersedes, str):
        if supersedes.isdigit():
            supersedes = int(supersedes)
        elif not supersedes.startswith("lc_kc_"):
            raise InvestigateError(
                f"supersedes {supersedes!r}: expected a local entry id or a "
                f"stable LC claim id (lc_kc_...)", 2)
    if not source_refs:
        raise InvestigateError(
            "source_refs is required: a claim must reference its supporting "
            "evidence (use 'investigate observe' to capture measurements first)", 2)
    # Malformed refs are refused AT CAPTURE — a claim citing `receipt:` (no
    # id) or `receipt:abc` never met capture requirements, and LC will
    # flag it dangling forever; supersession repairs history, not
    # structure. Valid-but-future refs (the id does not exist YET) stay
    # allowed: "evidence not yet available" is an unresolved state the
    # projection reports, not a malformed record.
    for ref in source_refs:
        kind, _, num = str(ref).partition(":")
        if not num or not num.isdigit() or int(num) <= 0 or not kind:
            raise InvestigateError(
                f"malformed source ref {ref!r}: expected '<kind>:<id>' with "
                f"a positive integer id (e.g. 'receipt:4')", 2)
        if kind not in _CLAIM_SOURCE_KINDS:
            # An unsupported kind can NEVER become resolvable by acquiring
            # more evidence (unlike a future receipt:99, which resolves
            # once entry 99 exists) - refusing it here is the difference
            # between "unresolved" and "unresolvable".
            raise InvestigateError(
                f"unsupported source ref kind {kind!r} in {ref!r}: supported "
                f"kinds are {', '.join(_CLAIM_SOURCE_KINDS)}", 2)
    if not applicability_conditions:
        raise InvestigateError(
            "applicability_conditions is required: state when this finding holds", 2)
    if not exclusion_conditions:
        raise InvestigateError(
            "exclusion_conditions is required: state when this finding does NOT hold", 2)
    led = Ledger(resolve_root(root))
    try:
        version = 1
        external_supersedes = isinstance(supersedes, str)
        if supersedes is not None and not external_supersedes:
            prior = led.entry_get(supersedes)
            if prior is None:
                raise InvestigateError(
                    f"supersedes entry {supersedes} does not exist", 3)
            if prior["kind"] != "knowledge_claim":
                raise InvestigateError(
                    f"supersedes entry {supersedes} is a {prior['kind']}, "
                    f"not a knowledge_claim", 3)
            prior_meta = json.loads(prior.get("notes") or "{}")
            version = int(prior_meta.get("version", 0)) + 1
        # Active-evidence boundary: a NEW claim must not ground
        # on an observation that was superseded or voided. Existing claims
        # keep their historical sources — they are surfaced for
        # reassessment by observe --supersedes / void, never rewritten.
        for ref in source_refs:
            kind, _, num = str(ref).partition(":")
            if kind != "observation" or not num.isdigit():
                continue
            src = led.entry_get(int(num))
            if src is None or src["kind"] != "observation":
                continue  # future/unresolved refs stay allowed
            src_meta = doc_notes(src) or {}
            if src_meta.get("superseded_by"):
                raise InvestigateError(
                    f"source ref {ref} cites a superseded observation; cite "
                    f"its replacement {src_meta['superseded_by']} instead", 3)
            if src_meta.get("voided_by"):
                raise InvestigateError(
                    f"source ref {ref} cites a voided observation "
                    f"({src_meta.get('void_reason', 'no reason recorded')}); "
                    f"capture a new observation instead", 3)
        if external_supersedes:
            # Refuse to supersede an external claim this ledger has itself
            # already superseded (the active replacement is the one to
            # supersede next). External claims this ledger cannot see are
            # accepted: resolution happens at export against bundles.
            for e in led.entries():
                if e["kind"] != "knowledge_claim":
                    continue
                m = doc_notes(e) or {}
                if m.get("supersedes") == supersedes:
                    raise InvestigateError(
                        f"refused: {supersedes} is already superseded by "
                        f"this investigation's entry {e['id']}; supersede "
                        f"the active replacement instead", 3)
        # Idempotent capture: an identical retry returns the
        # ORIGINAL claim (with duplicate_of metadata) and records an
        # audit event — it must not add a second active claim. The
        # claim_identity PK also makes concurrent identical captures
        # safe: exactly one transaction wins the insert.
        identity = claim_capture_identity(
            statement, knowledge_type, source_refs,
            applicability_conditions, exclusion_conditions,
            established_scope, claim_scope, category)
        ident_row = led.db.execute(
            "SELECT entry_id FROM claim_identity WHERE capture_identity=?",
            (identity,)).fetchone()
        if ident_row:
            prior = led.entry_get(ident_row[0])
            prior_meta = json.loads((prior or {}).get("notes") or "{}")
            if prior_meta.get("superseded_by"):
                raise InvestigateError(
                    f"identical capture is entry {prior['id']}, already "
                    f"superseded by {prior_meta['superseded_by']} — a "
                    "superseded statement is not re-activated by verbatim "
                    "re-capture; supersede the ACTIVE replacement with "
                    "corrected content instead", 3)
            now = utc_now()
            led.db.execute(
                "INSERT INTO events(phase, investigation_id, ref, "
                "started_at, ended_at, wall_seconds, status, actor) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("claim_retry", led.investigation_id(),
                 f"knowledge_claim:{prior['id']}", now, now, 0.0,
                 "duplicate_returned", "record_claim"))
            return {"record_type": "knowledge_claim",
                    "entry": prior["id"],
                    "version": prior_meta.get("version", 1),
                    "idempotent_retry": True,
                    "duplicate_of": prior["id"],
                    "capture_identity": identity,
                    "retry_note": ("identical capture retry — original "
                                   "returned, no new active record; audit "
                                   "event recorded"),
                    **{k: v for k, v in prior_meta.items()
                       if k != "version"}}
        meta = {"version": version,
                "capture_identity": identity,
                "statement": statement,
                "knowledge_type": knowledge_type,
                "source_refs": source_refs,
                "applicability_conditions": applicability_conditions,
                "exclusion_conditions": exclusion_conditions,
                "adjudication_status": "unadjudicated"}
        if established_scope:
            meta["established_scope"] = established_scope
        if claim_scope:
            meta["claim_scope"] = claim_scope
        if category:
            meta["category"] = category
        if authority_class:
            meta["authority_class"] = authority_class
        if authority_ref:
            meta["authority_ref"] = authority_ref
        if supersedes is not None:
            meta["supersedes"] = supersedes
        # Atomic revision: insert and supersession update in a single
        # transaction. If either fails, neither takes effect. External
        # supersedes have no local prior to mark — the link materializes
        # at export.
        try:
            with led.db:
                cur = led.db.execute(
                    "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
                    " VALUES(?,?,?,?,?,?)",
                    ("", "", "knowledge_claim", 0.0, json.dumps(meta), utc_now()))
                eid = cur.lastrowid
                led.db.execute(
                    "INSERT INTO claim_identity(capture_identity, entry_id)"
                    " VALUES(?,?)", (identity, eid))
                if supersedes is not None and not external_supersedes:
                    prior_meta = json.loads(led.entry_get(supersedes).get("notes") or "{}")
                    prior_meta["superseded_by"] = eid
                    led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                                   (json.dumps(prior_meta), supersedes))
        except sqlite3.IntegrityError:
            # Lost a concurrent race for the same identity: the winner's
            # claim is this capture's claim. Return it idempotently.
            row = led.db.execute(
                "SELECT entry_id FROM claim_identity WHERE capture_identity=?",
                (identity,)).fetchone()
            if not row:
                raise
            winner = led.entry_get(row[0])
            wmeta = json.loads((winner or {}).get("notes") or "{}")
            return {"record_type": "knowledge_claim",
                    "entry": winner["id"],
                    "version": wmeta.get("version", 1),
                    "idempotent_retry": True,
                    "duplicate_of": winner["id"],
                    "capture_identity": identity,
                    "retry_note": "concurrent identical capture resolved "
                                  "to the winner (unique identity)",
                    **{k: v for k, v in wmeta.items() if k != "version"}}
        out = {"record_type": "knowledge_claim", "entry": eid,
               "version": version, **{k: v for k, v in meta.items()
                                      if k != "version"}}
        if external_supersedes:
            # Decisions potentially affected: applications citing the
            # superseded claim (read-only surfacing, same contract as
            # observation corrections).
            out["supersession"] = {
                "external_predecessor": supersedes,
                "affected_applications": [
                    {"entry": e["id"],
                     "target_decision": (doc_notes(e) or {}).get(
                         "target_decision", ""),
                     "claim_version": (doc_notes(e) or {}).get(
                         "claim_version", "")}
                    for e in led.entries()
                    if e["kind"] == "knowledge_application"
                    and (doc_notes(e) or {}).get("claim_ref") == supersedes],
            }
        return out
    finally:
        led.close()


def record_application(claim_ref: str, claim_version: int,
                       target_decision: str,
                       applicability: str, rationale: str,
                       influenced: str, revalidation: str,
                       root=None) -> dict:
    """Record which prior finding influenced which decision.

    claim_ref can be:
      - A local entry ID (integer or "123") — resolved against this ledger
      - A stable LC identity ("lc_kc_inv_abc_11") — from a portable bundle
    This enables cross-investigation knowledge application: investigation B
    can reference a claim from investigation A's exported LC store.

    target_decision can be a local decision id, a UNIQUE decision label
    (resolved to the stable id at capture; the label is retained as
    target_decision_label for readability), or an LC identity ("lc_...").
    Unknown or ambiguous LOCAL decision references are refused at
    capture — an application that cannot bind now must not surface as an
    unresolved_applications gap at export time. External LC identities
    are the deliberate exception: they cannot be validated locally by
    construction, so they are accepted as pending-resolution (marked
    ``external_decision``) and bind at export time against
    include-bundles — a genuinely external ref is distinguishable from a
    typo'd local one by the lc_ prefix contract.
    """
    led = Ledger(resolve_root(root))
    try:
        # Validate: if claim_ref is a local integer, verify it exists
        local_entry = None
        try:
            local_id = int(claim_ref)
            local_entry = led.entry_get(local_id)
            if local_entry is not None and local_entry["kind"] != "knowledge_claim":
                raise InvestigateError(
                    f"claim_ref {claim_ref} is a {local_entry['kind']}, "
                    f"not a knowledge_claim", 3)
        except ValueError:
            pass  # non-integer = stable LC identity from another investigation
        # Resolve target_decision at capture: canonical id, unique label, or
        # LC identity. Labels are operator convenience — the ledger stores
        # the stable decision id so export resolution cannot fail later on
        # a reference that was never checkable at capture time.
        resolved_label = None
        if not target_decision.startswith("lc_"):
            by_id = list(led.db.execute(
                "SELECT id FROM decisions WHERE id=?", (target_decision,)))
            if not by_id:
                by_label = list(led.db.execute(
                    "SELECT id FROM decisions WHERE label=?",
                    (target_decision,)))
                if len(by_label) == 1:
                    resolved_label = target_decision
                    target_decision = by_label[0]["id"]
                elif len(by_label) > 1:
                    ids = ", ".join(r["id"] for r in by_label)
                    raise InvestigateError(
                        f"refused: --decision '{target_decision}' is an "
                        f"ambiguous label matching several decisions "
                        f"({ids}); pass the decision id", 3)
                else:
                    recent = list(led.db.execute(
                        "SELECT id, label FROM decisions "
                        "ORDER BY created_at DESC LIMIT 5"))
                    alt = "; ".join(
                        f"{r['id']} ({r['label'][:40]}...)"
                        if len(r["label"]) > 40
                        else f"{r['id']} ({r['label']})"
                        for r in recent) or "none recorded yet"
                    raise InvestigateError(
                        f"refused: --decision '{target_decision}' matches "
                        f"no decision id or label. Available: {alt}. Record "
                        f"a decision first with 'investigate decide-apply "
                        f"<label>'", 3)
        meta = {"claim_ref": str(claim_ref),
                "claim_version": claim_version,
                "target_decision": target_decision,
                **({"target_decision_label": resolved_label}
                   if resolved_label else {}),
                # An lc_ decision ref is EXTERNAL: accepted without local
                # validation because it names another investigation's
                # decision point — it is pending resolution at export time
                # (against include-bundles), not a refused unknown local
                # ref. Consumers distinguish resolved from pending on this
                # flag rather than inferring from the prefix.
                **({"external_decision": True}
                   if target_decision.startswith("lc_") else {}),
                "applicability_assessment": applicability,
                "applicability_rationale": rationale,
                "action_influenced": influenced,
                "revalidation_required": revalidation,
                "cross_investigation": local_entry is None}
        eid = led.entry_add("knowledge_application", 0.0,
                            notes=json.dumps(meta))
        return {"record_type": "knowledge_application", "entry": eid, **meta}
    finally:
        led.close()


def record_decision(label: str, objective: str = "", root=None) -> dict:
    """Record an explicit engineering decision for knowledge application.

    Creates a decisions table entry that can be referenced by 'apply'.
    This is the lightweight alternative to full dispatch — when you're
    making a decision informed by prior knowledge, not spawning an agent."""
    led = Ledger(resolve_root(root))
    try:
        did = led.decision_add(label)
        return {"record_type": "decision", "id": did, "label": label}
    finally:
        led.close()
