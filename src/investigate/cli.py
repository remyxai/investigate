"""expdesign CLI — local-first experimental decision intelligence."""
from __future__ import annotations

import argparse
import json
import pathlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__
from . import context as C
from . import dispatch as D
from . import prereg as P
from .ledger import Ledger, find_root, utc_now
from .receipts import emit_receipt


def _load_json(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise SystemExit(f"cannot read JSON from {path}: {e}")


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=1, sort_keys=True))


# --- subcommands ---------------------------------------------------------

def cmd_init(args) -> int:
    root = Path.cwd() / ".investigate"
    root.mkdir(exist_ok=False)
    led = Ledger(root)
    led.set_meta("question", args.question)
    led.set_meta("created_at", utc_now())
    _print_json({"record_type": "investigation", "root": str(root),
                 "question": args.question, "version": __version__})
    return 0


def cmd_gather(args) -> int:
    led = Ledger(find_root())
    gid = led.gather_add(args.kind, args.ref, args.note or "")
    _print_json({"record_type": "gathered", "id": gid, "kind": args.kind,
                 "ref": args.ref})
    return 0


def cmd_decide(args) -> int:
    led = Ledger(find_root())
    if args.render_prompt:
        q = led.meta("question")
        _print_json({"prompt": D.build_decide_prompt(q, led.gather_all())})
        return 0
    if args.submit:
        doc = _load_json(args.submit)
        doc["_provenance"] = {"actor": args.actor or "agent",
                              "recorded_at": utc_now()}
        if getattr(args, "amendment_note", None):
            doc["_amendment_note"] = args.amendment_note
        try:
            P.validate_prereg(doc)
        except P.PreregError as e:
            print(e.args[0], file=sys.stderr)
            return 2
        pid = led.prereg_submit(doc)
        _print_json({"record_type": "prereg_submitted", "id": pid,
                     "note": "validate + challenge, then 'decide lock'"})
        return 0
    if args.lock:
        records = C.current_records(led)
        pr = records["prereg"]
        reason = P.lock_check(
            records["prereg_doc"], records["challenge_doc"],
            pr["status"] if pr else None,
        )
        if reason and reason.startswith("pre-registration is"):
            led.prereg_lock(pr["id"])
            _print_json({"record_type": "prereg_locked", "id": pr["id"]})
            return 0
        if reason:
            print("refused: " + reason, file=sys.stderr)
            return 3
        led.prereg_lock(pr["id"])
        _print_json({"record_type": "prereg_locked", "id": pr["id"]})
        return 0
    print("decide needs --render-prompt | --submit FILE | --lock", file=sys.stderr)
    return 2


def _prereg_binding(pr) -> dict:
    """The exact design a challenge must be bound to at review time."""
    import hashlib
    canonical = json.dumps(json.loads(pr["doc"]), ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    return {"id": pr["id"],
            "sha256": hashlib.sha256(canonical.encode()).hexdigest()}


def cmd_challenge(args) -> int:
    led = Ledger(find_root())
    if args.render_prompt:
        pr = led.prereg_latest()
        if not pr:
            print("refused: submit a pre-registration first", file=sys.stderr)
            return 3
        binding = _prereg_binding(pr)
        _print_json({
            "prompt": D.build_challenge_prompt(
                json.loads(pr["doc"]),
                prereg_id=binding["id"], prereg_digest=binding["sha256"]),
            "review_binding": binding,
        })
        return 0
    if args.submit:
        pr = led.prereg_latest()
        if not pr:
            print("refused: submit a pre-registration first", file=sys.stderr)
            return 3
        doc = _load_json(args.submit)
        expected = _prereg_binding(pr)
        offered = doc.get("_review_binding")
        if not isinstance(offered, dict) or (
            offered.get("id") != expected["id"]
            or offered.get("sha256") != expected["sha256"]
        ):
            print(
                f"challenge binding mismatch: the submission does not certify a "
                f"review of preregistration:{expected['id']} "
                f"(sha256 {expected['sha256'][:16]}…) as currently recorded. "
                "Re-render the challenge prompt against the active design and "
                "have the challenger review that version.", file=sys.stderr)
            return 3
        doc["_provenance"] = {"actor": args.actor or "agent",
                              "recorded_at": utc_now()}
        doc["_prereg_ref"] = f"preregistration:{pr['id']}"
        try:
            P.validate_challenge(doc)
        except P.PreregError as e:
            print("challenge invalid: " + e.args[0], file=sys.stderr)
            return 2
        rounds = led.db.execute("SELECT COUNT(*) c FROM challenges"
                                ).fetchone()["c"] + 1
        doc["_round"] = rounds
        cid = led.challenge_submit(doc)
        _print_json({"record_type": "challenge_recorded", "id": cid,
                     "round": rounds, "verdict": doc["verdict"],
                     "review_binding": doc["_review_binding"]})
        return 0
    print("challenge needs --render-prompt | --submit FILE", file=sys.stderr)
    return 2


def cmd_arm(args) -> int:
    led = Ledger(find_root())
    root = find_root()
    dest = root.parent / "arms" / args.name
    dest.parent.mkdir(exist_ok=True)
    if args.source:
        if args.source.endswith(".git") or Path(args.source, ".git").exists():
            argv = ["git", "clone", "-q"]
            if args.base:
                argv += ["--branch", args.base]
            argv += [args.source, str(dest)]
            subprocess.run(argv, check=True)
            sha = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"],
                                 capture_output=True, text=True, check=True
                                 ).stdout.strip()
            led.arm_add(args.name, str(dest), "git-clone", sha)
        else:
            raise SystemExit("--source must be a git repo path or URL")
    else:
        dest.mkdir(parents=True, exist_ok=True)
        led.arm_add(args.name, str(dest), "dir")
    import subprocess as sp
    sp.run(["chmod", "-R", "u+w", str(dest)], check=False)
    writable = True
    try:
        (dest / ".writable").write_text("ok")
        (dest / ".writable").unlink()
    except OSError:
        writable = False
    _print_json({"record_type": "arm_added", "name": args.name, "path": str(dest),
                 "writable": writable})
    return 0


def cmd_dispatch(args) -> int:
    led = Ledger(find_root())
    records = C.current_records(led)
    reason = C.dispatch_blocker(led, records)
    if reason:
        print("DISPATCH REFUSED: " + reason, file=sys.stderr)
        if led.gate_open() and "open gate condition" in reason:
            for g in led.gate_open():
                print(f"  [{g['id']}] {g['text'][:110]}", file=sys.stderr)
        return 3
    doc = records["prereg_doc"]
    doc_budget = doc.get("budget", {})
    ceiling = float(doc_budget.get("max_acquisition_minutes", 0) or 0)
    if ceiling:
        spent = sum(e["value"] or 0 for e in led.entries()
                    if e["kind"] == "acquisition_minutes")
        if spent >= ceiling:
            print(f"DISPATCH REFUSED: acquisition budget exhausted "
                  f"({spent:.0f}/{ceiling:.0f} min recorded; the ceiling is a "
                  f"ceiling, not a suggestion — amend the pre-registration "
                  f"with --amendment-note if more is truly warranted)",
                  file=sys.stderr)
            return 3
        print(f"budget: {spent:.0f}/{ceiling:.0f} acquisition-min recorded",
              file=sys.stderr)
    if args.dry_run:
        prompt = D.build_hand_prompt(doc["question"], doc["alternatives"],
                                     doc["critical_unknowns"])
        print(prompt)
        return 0
    arms = {a["name"]: a for a in led.arms()}
    target = args.arm
    if target not in arms:
        print(f"unknown arm '{target}'; known: {sorted(arms)}", file=sys.stderr)
        return 2
    did = led.decision_add(args.label or f"hand-{utc_now()}")
    arm_note = (f"\nARM CONTEXT: work under {arms[target]['path']} (isolated "
                f"{arms[target]['kind']}). " if arms[target]["kind"] != "dir" else "\n")
    prompt = D.build_hand_prompt(doc["question"], doc["alternatives"],
                                 doc["critical_unknowns"], arm_note)
    cwd = Path(arms[target]["path"])
    print(f"dispatching {did} to arm '{target}' (cwd={cwd}) ...", file=sys.stderr)
    text, wall = D.run_agent(prompt, cwd=cwd, timeout=args.timeout)
    parsed = D.parse_hand(text)
    hid = led.hand_record(did, target, prompt, text, parsed, wall)
    if text.startswith("__AGENT_TIMEOUT__") or text.startswith("__AGENT_ERROR__"):
        led.entry_add("hand_failure", 1.0, decision=did, arm=target,
                      notes=f"hand {hid}: {text.splitlines()[0]}")
    if not parsed.get("parse_ok"):
        print(f"note: hand {hid} return UNPARSEABLE — consider one re-dispatch "
              f"with the same arm (format miss, not agent failure)",
              file=sys.stderr)
    led.entry_add("agent_wall_seconds", round(wall, 1), decision=did, arm=target,
                  notes=f"hand {hid}")
    if parsed.get("cost_minutes") not in (None, ""):
        try:
            led.entry_add("acquisition_minutes", float(parsed["cost_minutes"]),
                          decision=did, arm=target, notes=f"self-reported, hand {hid}")
        except ValueError:
            pass

    # Auto-ingest experimental result files from the arm directory
    import hashlib as _hl
    arm_path = Path(arms[target]["path"])
    for pat in ("results*.json", "sweep_results*.json", "evidence*.json",
                "output*.json", "experiment*.json"):
        for rf in arm_path.glob(pat):
            try:
                rdoc = json.loads(rf.read_text())
                if not isinstance(rdoc, dict):
                    continue
                sha = _hl.sha256(rf.read_bytes()).hexdigest()[:16]
                eid = led.entry_add("evidence", 0.0, decision=did, arm=target,
                    notes=json.dumps({
                        "file": rf.name, "sha": sha,
                        "type": "experimental_results",
                        "size": len(rdoc.get("observations", rdoc.get("results", [])))
                            if isinstance(rdoc, dict) else 0,
                    }))
                print(f"  evidence ingested: {rf.name} (sha {sha}, entry {eid})",
                      file=sys.stderr)
            except (json.JSONDecodeError, OSError):
                pass
    _print_json({"record_type": "hand_recorded", "hand_id": hid, "decision": did,
                 "arm": target, "parse_ok": parsed.get("parse_ok"),
                 "phase1": parsed.get("phase1"), "phase2": parsed.get("phase2"),
                 "executions": parsed.get("executions"),
                 "wall_seconds": round(wall, 1)})
    return 0


def cmd_score(args) -> int:
    led = Ledger(find_root())
    doc = _load_json(args.file)
    hid = led.entry_add("score", float(doc.get("correct", 0.0)),
                        decision=doc.get("decision", ""), arm=doc.get("arm", ""),
                        notes=doc.get("notes", ""))
    _print_json({"record_type": "score_recorded", "entry": hid})
    return 0


def cmd_receipt(args) -> int:
    led = Ledger(find_root())
    out = emit_receipt(Path(args.evidence), args.claim,
                       json.loads(args.scope),
                       instrument_path=Path(args.instrument) if args.instrument else None)
    eid = led.entry_add("receipt", 0.0, notes=json.dumps(
        {"path": str(out), "claims": args.claim,
         "evidence_sha": __import__("hashlib").sha256(
             Path(args.evidence).read_bytes()).hexdigest()[:16]}))
    _print_json({"record_type": "receipt", "path": str(out), "ledger_entry": eid})
    return 0


def cmd_run(args) -> int:
    """Direct recorded execution — the sanctioned path when the orchestrator
    must run an experiment itself (hands unavailable, timeout, permissions).
    Records actor provenance and cost; there is no unrecorded way to spend."""
    led = Ledger(find_root())
    import subprocess as sp
    import time as _t
    t0 = _t.time()
    proc = sp.run(args.argv, cwd=str(find_root().parent), capture_output=True,
                  text=True, timeout=args.timeout)
    wall = _t.time() - t0
    eid = led.entry_add("direct_execution", round(wall / 60, 2),
                        decision="", arm="",
                        notes=json.dumps({"actor": args.actor or "orchestrator",
                                          "argv": args.argv[:8],
                                          "returncode": proc.returncode,
                                          "stdout_tail": proc.stdout[-400:]}))
    _print_json({"record_type": "direct_execution", "entry": eid,
                 "returncode": proc.returncode,
                 "wall_min": round(wall / 60, 2),
                 "actor": args.actor or "orchestrator"})
    return proc.returncode


def cmd_verify(args) -> int:
    """Ledger integrity: receipt entries resolve to real artifacts whose
    digests match; hands reference existing arms; closes cite registered
    outcomes. Reports what's missing, altered, or inconsistent."""
    led = Ledger(find_root())
    root = find_root()
    problems = []
    import hashlib
    from pathlib import Path as _P
    for e in led.entries():
        if e["kind"] == "receipt":
            try:
                meta = json.loads(e["notes"] or "{}")
                rp = _P(meta.get("path", ""))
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
    _print_json({"record_type": "verify", "ok": len(problems) == 0,
                 "problems": problems, "checks": ["receipt_digests", "close_outcomes", "arm_refs"]})
    return 0 if not problems else 1


def cmd_gate(args) -> int:
    """Authoritative execution gate — conditions that must be resolved before
    dispatch (e.g. errata binding on a locked design).

    The gate is investigation state, not presentation: `dispatch` refuses
    while any condition is open. The presentation layer communicates it;
    this table is where it exists.
    """
    led = Ledger(find_root())
    if args.add:
        gid = led.gate_add(args.add, args.source or "")
        _print_json({"record_type": "gate_condition", "id": gid,
                     "resolved": False, "source": args.source or ""})
        return 0
    if args.resolve:
        ok = led.gate_resolve(args.resolve, args.note or "")
        if not ok:
            print(f"no gate condition {args.resolve}", file=sys.stderr)
            return 2
        _print_json({"record_type": "gate_resolved", "id": args.resolve,
                     "note": args.note or ""})
        return 0
    items = led.gate_all()
    _print_json({"record_type": "gate", "open": len(led.gate_open()),
                 "conditions": items})
    return 0


def _ingest_evidence(led, path: Path, ev_type: str, provenance: str) -> dict:
    """Shared ingest: record the payload, supersede prior active same-name rows."""
    import hashlib
    doc = json.loads(path.read_text())
    sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    eid = led.entry_add("evidence", 0.0,
                        notes=json.dumps({"file": path.name, "sha": sha,
                                          "type": ev_type,
                                          "provenance": provenance or "",
                                          "keys": list(doc)[:12] if isinstance(doc, dict) else []}))
    # One filename names one active evidence payload. Preserve old ledger rows
    # as history, but mark them superseded so export cannot attach today's file
    # contents to yesterday's digest.
    superseded = []
    for prior in led.entries():
        if prior["id"] == eid or prior["kind"] != "evidence":
            continue
        try:
            meta = json.loads(prior.get("notes") or "{}")
        except json.JSONDecodeError:
            continue
        if (prior.get("arm") or prior.get("decision") or
                meta.get("file") != path.name or meta.get("superseded_by")):
            continue
        meta["superseded_by"] = eid
        led.db.execute("UPDATE entries SET notes=? WHERE id=?",
                       (json.dumps(meta), prior["id"]))
        superseded.append(prior["id"])
    led.db.commit()
    return {"entry": eid, "file": path.name, "sha": sha,
            "superseded_entries": superseded}


def _doc_notes(row) -> Optional[dict]:
    if not row:
        return None
    try:
        parsed = json.loads(row.get("notes") or "{}")
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _revision_brief(led, ingested: dict) -> dict:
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
                        successor = (_doc_notes(row) or {}).get("superseded_by") \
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


def cmd_revise(args) -> int:
    """Compact correction workflow: bookkeeping automated, judgment preserved.

    Phase 1 (--evidence FILE): re-ingest corrected evidence and print a brief
    of affected claims and unresolved obligations. Phase 2 (--apply): validate
    everything up front (registered outcome, presentation file present), then
    apply the revised close and re-bound presentation through the existing
    lifecycle machinery. Validation happens BEFORE any mutation so a partial
    failure never leaves misleading current state.
    """
    led = Ledger(find_root())
    if args.evidence:
        path = Path(args.evidence)
        if not path.is_file():
            print(f"no such evidence file: {path}", file=sys.stderr)
            return 3
        ingested = _ingest_evidence(led, path, args.type or "evidence",
                                    args.provenance or "")
        _print_json(_revision_brief(led, ingested))
        return 0
    if args.apply:
        pr = led.prereg_latest()
        if not pr:
            print("no pre-registration to revise against", file=sys.stderr)
            return 3
        rule = json.loads(pr["doc"]).get("stopping_rule", {}).get("outcomes", [])
        match = next((o for o in rule
                      if o.get("label", "").lower() == args.outcome.lower()), None)
        if not match:
            print(f"outcome '{args.outcome}' is not a pre-committed row "
                  f"({[o.get('label') for o in rule]})", file=sys.stderr)
            return 3
        # Bind the apply to the evidence revision the brief described: the
        # newest ACTIVE evidence entry must still carry that digest. A newer
        # correction landing between brief and apply refuses here.
        if not args.revision_sha:
            print("revise --apply requires --revision-sha from the revision "
                  "brief (binds the apply to the reviewed evidence state)",
                  file=sys.stderr)
            return 3
        latest_evidence = None
        for entry in reversed(led.entries()):
            if entry["kind"] != "evidence":
                continue
            meta = _doc_notes(entry)
            if meta and not meta.get("superseded_by"):
                latest_evidence = meta
                break
        if not latest_evidence or latest_evidence.get("sha") != args.revision_sha:
            actual = (latest_evidence or {}).get("sha")
            print(f"revision binding mismatch: the active evidence digest is "
                  f"{actual!r}, not {args.revision_sha!r}. A newer correction "
                  "may have arrived; re-run 'revise --evidence' for a fresh "
                  "brief.", file=sys.stderr)
            return 3
        pres_path = Path(args.presentation) if args.presentation else None
        if not pres_path or not pres_path.is_file():
            print("revise --apply requires --presentation FILE with the "
                  "re-authored presentation (validate before mutating)",
                  file=sys.stderr)
            return 3
        try:
            doc = json.loads(pres_path.read_text())
        except json.JSONDecodeError as e:
            print(f"presentation file is not valid JSON: {e}", file=sys.stderr)
            return 3
        if not isinstance(doc, dict):
            print("presentation must be a JSON object", file=sys.stderr)
            return 3
        errors = _validate_presentation(doc)
        if errors:
            print("presentation invalid:", file=sys.stderr)
            for e in errors:
                print(f"  - {e}", file=sys.stderr)
            return 3
        # All inputs validated; apply atomically: close + presentation meta +
        # presentation entry commit in a single transaction with rollback.
        close_data = {"outcome": args.outcome, "decision": match.get("decision"),
                      "prereg_ref": f"preregistration:{pr['id']}"}
        if args.rationale:
            close_data["rationale"] = args.rationale
        if args.limitations:
            close_data["limitations"] = args.limitations
        doc["_prereg_ref"] = f"preregistration:{pr['id']}"
        evidence_binding = _evidence_bindings(led, doc)
        if evidence_binding:
            doc["_evidence_binding"] = evidence_binding
        try:
            cid = led.revise_apply(
                close_data,
                doc,
                f"revised presentation: {len(doc.get('challenges', []))} "
                f"challenges, {len(doc.get('reused_knowledge', []))} reused, "
                f"{len(doc.get('discoveries', []))} discoveries")
        except Exception as e:
            print(f"revision rolled back (no partial state applied): {e}",
                  file=sys.stderr)
            return 3
        _print_json({"record_type": "revision_applied", "close": cid,
                     "close_ref": f"close:{cid}",
                     "revision_sha": args.revision_sha,
                     "evidence_bound": sorted(evidence_binding)})
        return 0
    print("revise needs --evidence FILE | (--apply --outcome L --presentation F)",
          file=sys.stderr)
    return 2


def cmd_ingest(args) -> int:
    """Record a result file as investigation evidence (with digest).

    Evidence lives in the ledger, not just on disk — export embeds what is
    recorded, and claims cite what is embedded.
    """
    led = Ledger(find_root())
    ingested = _ingest_evidence(led, Path(args.file), args.type,
                                args.provenance or "")
    _print_json({"record_type": "evidence_ingested",
                 "entry": ingested["entry"], "file": ingested["file"],
                 "sha": ingested["sha"],
                 "superseded_entries": len(ingested["superseded_entries"]),
                 "superseded_entry_ids": ingested["superseded_entries"]})
    return 0


def cmd_import(args) -> int:
    """Reconstruct a working investigation from an exported bundle.

    This is the continuity path: a collaborator (or a fresh agent) imports
    the bundle and gets the question, pre-registrations, challenges, gathered
    sources, presentation, execution gate and evidence digests — enough to
    resume, challenge, or dispatch without repeating the work.
    """
    bundle = json.loads(Path(args.file).read_text())
    if not str(bundle.get("format", "")).startswith("investigate-bundle/"):
        print(f"not an investigate bundle: {bundle.get('format')!r}", file=sys.stderr)
        return 2

    # Reject tampered bundles and unsafe materialization paths before creating
    # any local state, so a failed import can be corrected and retried in the
    # same directory.
    manifest_digest = (bundle.get("manifest") or {}).get("digest")
    if manifest_digest:
        import hashlib
        unsigned = dict(bundle)
        unsigned.pop("manifest", None)
        actual_digest = hashlib.sha256(
            json.dumps(unsigned, sort_keys=True).encode()).hexdigest()
        if actual_digest != manifest_digest:
            print("refused: bundle manifest digest mismatch", file=sys.stderr)
            return 3
    else:
        # Documented conditional verification: bundles without a manifest
        # digest are accepted, and the operator is told contents are
        # unverified so the gap is never silent.
        print("note: bundle carries no manifest digest; contents are not "
              "verified against a recorded digest chain", file=sys.stderr)
    cwd = Path.cwd().resolve()

    def _evidence_path(ev: dict, *, create_parent: bool = False) -> Path:
        """Resolve a bundle evidence destination without leaving cwd."""
        fname = ev.get("file") or ""
        arm = ev.get("arm") or ""
        base = cwd
        if arm:
            arms_root = (cwd / "arms").resolve()
            base = (arms_root / arm).resolve()
            if not base.is_relative_to(arms_root):
                raise ValueError(f"unsafe arm path: {arm}")
        fpath = (base / fname).resolve()
        if fpath.parent != base:
            raise ValueError(f"unsafe evidence path: {fname}")
        if create_parent:
            base.mkdir(parents=True, exist_ok=True)
        return fpath

    for ev in bundle.get("evidence", []):
        if ev.get("file") and ev.get("data") is not None:
            try:
                _evidence_path(ev)
            except ValueError as exc:
                print(f"refused {exc}", file=sys.stderr)
                return 3

    root = Path.cwd() / ".investigate"
    if root.exists():
        print("refused: .investigate already exists here", file=sys.stderr)
        return 3
    root.mkdir()
    led = Ledger(root)
    led.set_meta("question", bundle.get("question") or "untitled")
    led.set_meta("created_at", utc_now())
    led.set_meta("imported_from_digest",
                 (bundle.get("manifest") or {}).get("digest", ""))
    # Preserve stable record IDs: presentation refs such as challenge:4 and
    # evidence provenance such as direct_execution:8 must still resolve after
    # a collaborator imports the bundle.
    for g in bundle.get("gathered", []):
        led.db.execute(
            "INSERT INTO gather(id,kind,ref,note,created_at) VALUES(?,?,?,?,?)",
            (g.get("id"), g.get("kind", "imported"), g.get("ref", ""),
             g.get("note", ""), g.get("created_at", utc_now())))
    for pr in bundle.get("preregistrations", []):
        led.db.execute(
            "INSERT INTO prereg(id,doc,status,created_at,locked_at)"
            " VALUES(?,?,?,?,?)",
            (pr.get("id"), json.dumps(pr.get("doc", {})),
             pr.get("status", "draft"), pr.get("created_at", utc_now()),
             pr.get("locked_at")))
    for c in bundle.get("challenges", []):
        led.db.execute(
            "INSERT INTO challenges(id,doc,created_at) VALUES(?,?,?)",
            (c.get("id"), json.dumps(c.get("doc", {})),
             c.get("created_at", utc_now())))
    for arm in bundle.get("arms", []):
        led.db.execute(
            "INSERT INTO arms(name,path,kind,pinned,created_at) VALUES(?,?,?,?,?)",
            (arm.get("name"), arm.get("path", ""), arm.get("kind", "imported"),
             arm.get("pinned", ""), arm.get("created_at", utc_now())))
    for hand in bundle.get("hands", []):
        led.db.execute(
            "INSERT INTO hands(id,decision,arm,prompt,raw,parsed,wall_seconds,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (hand.get("id"), hand.get("decision", ""), hand.get("arm", ""),
             hand.get("prompt", ""), hand.get("raw", ""),
             json.dumps(hand.get("parsed")) if hand.get("parsed") is not None else None,
             hand.get("wall_seconds"), hand.get("created_at", utc_now())))
    led.db.commit()
    if bundle.get("presentation"):
        led.set_meta("presentation",
                     json.dumps(bundle["presentation"], ensure_ascii=False))
    for g in (bundle.get("execution_gate") or []):
        led.db.execute(
            "INSERT INTO gate(id,text,source,resolved,resolution_note,created_at,resolved_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (g.get("id"), g.get("text", ""), g.get("source", ""),
             int(bool(g.get("resolved"))), g.get("resolution_note"),
             g.get("created_at", utc_now()), g.get("resolved_at")))
    led.db.commit()

    # Evidence identity includes the decision arm: different arms routinely
    # emit the same basename, and must not supersede or overwrite one another.
    def _evidence_key(record: dict, fname: str | None = None) -> tuple:
        return (record.get("decision") or "", record.get("arm") or "",
                fname if fname is not None else record.get("file"))

    # Keep only the latest active record per identity, materialize embedded
    # payloads, and make the on-disk digest authoritative for the continued
    # investigation. The source digest remains as provenance when JSON
    # re-serialization changes the bytes.
    raw_evidence = [ev for ev in bundle.get("evidence", [])
                    if not ev.get("superseded_by")]
    last_for_key = {
        _evidence_key(ev): i for i, ev in enumerate(raw_evidence)
        if ev.get("file")
    }
    active_evidence = []
    materialized_meta = {}
    for i, ev in enumerate(raw_evidence):
        fname = ev.get("file")
        key = _evidence_key(ev)
        if fname and last_for_key[key] != i:
            continue
        meta = {k: v for k, v in ev.items()
                if k not in {"data", "embedded", "decision", "arm"}}
        meta["imported"] = True
        source_sha = ev.get("sha")
        if fname and ev.get("data") is not None:
            fpath = _evidence_path(ev, create_parent=True)
            fpath.write_text(json.dumps(ev["data"], indent=1))
            import hashlib
            materialized_sha = hashlib.sha256(fpath.read_bytes()).hexdigest()[:16]
            meta["sha"] = materialized_sha
            meta["materialized"] = True
            if source_sha and source_sha != materialized_sha:
                meta["source_sha"] = source_sha
        else:
            if source_sha:
                meta["sha"] = source_sha
            meta["materialized"] = False
        active_evidence.append((key, ev, meta))
        if fname:
            materialized_meta[key] = meta

    # Reconstruct the full append-only ledger, not merely evidence digests.
    # Close decisions, execution cost, and supersession history are part of the
    # handoff. For legacy bundles with duplicate active identities, the latest
    # matching entry is authoritative and older rows become history.
    source_entries = bundle.get("entries") or []
    active_entry_id = {}
    for entry in source_entries:
        if entry.get("kind") != "evidence":
            continue
        try:
            meta = json.loads(entry.get("notes") or "{}")
        except json.JSONDecodeError:
            continue
        key = _evidence_key(entry, meta.get("file"))
        if key in materialized_meta and not meta.get("superseded_by"):
            active_entry_id[key] = entry.get("id")

    inserted_active = set()
    for entry in source_entries:
        notes = entry.get("notes") or ""
        if entry.get("kind") == "evidence":
            try:
                meta = json.loads(notes or "{}")
            except json.JSONDecodeError:
                meta = {}
            key = _evidence_key(entry, meta.get("file"))
            if key in materialized_meta:
                if entry.get("id") == active_entry_id.get(key):
                    meta = materialized_meta[key]
                    inserted_active.add(key)
                elif not meta.get("superseded_by"):
                    meta["superseded_by"] = active_entry_id.get(key)
                notes = json.dumps(meta)
        led.db.execute(
            "INSERT INTO entries(id,decision,arm,kind,value,notes,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (entry.get("id"), entry.get("decision", ""), entry.get("arm", ""),
             entry.get("kind", "imported"), entry.get("value"), notes,
             entry.get("created_at", utc_now())))
    led.db.commit()

    for key, ev, meta in active_evidence:
        if key not in inserted_active:
            led.entry_add("evidence", 0.0, decision=ev.get("decision", ""),
                          arm=ev.get("arm", ""), notes=json.dumps(meta))
    _print_json({"record_type": "investigation_imported",
                 "question": led.meta("question"),
                 "preregs": len(bundle.get("preregistrations", [])),
                 "challenges": len(bundle.get("challenges", [])),
                 "gate_open": len(led.gate_open()),
                 "note": "gate conditions refuse dispatch until resolved"})
    return 0


def _validate_presentation(doc: dict) -> list:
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


def _evidence_bindings(led, doc: dict) -> dict:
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


def cmd_present(args) -> int:
    """Author the structured presentation record for this investigation.

    The investigating agent understands what each challenge meant, which
    prior knowledge it reused, and what the next experiment is; the viewer
    should never guess that from prose. This stores the agent's own
    presentation records in the ledger so export carries them and any
    renderer just displays them.
    """
    led = Ledger(find_root())
    pr = led.prereg_latest()
    if not pr:
        print("refused: submit a pre-registration before presentation",
              file=sys.stderr)
        return 3
    doc = json.loads(pathlib.Path(args.file).read_text())
    doc["_prereg_ref"] = f"preregistration:{pr['id']}"
    # Bind the summary to the authoritative close and the digests of the
    # evidence it cites, so a later close or corrected evidence marks the
    # stored recommendation stale instead of silently coexisting with it.
    records = C.current_records(led)
    if records["close"]:
        doc["_close_ref"] = f"close:{records['close']['id']}"
    evidence_binding = _evidence_bindings(led, doc)
    if evidence_binding:
        doc["_evidence_binding"] = evidence_binding
    errors = _validate_presentation(doc)
    if errors:
        print("presentation invalid:")
        for e in errors:
            print(f"  - {e}")
        return 1
    led.set_meta("presentation", json.dumps(doc, ensure_ascii=False))
    led.entry_add(kind="presentation", value=0.0, decision="", arm="",
                  notes=f"authored presentation: "
                        f"{len(doc.get('challenges', []))} challenges, "
                        f"{len(doc.get('reused_knowledge', []))} reused, "
                        f"{len(doc.get('discoveries', []))} discoveries")
    print(f"presentation recorded ({args.file})")
    return 0


def cmd_export(args) -> int:
    """Export the investigation as a portable, digest-manifested bundle.

    The bundle is a single JSON document containing the question, all
    pre-registration versions, challenges, hands (with phase-1/phase-2
    answers), ledger entries, and gather sources — plus a manifest of
    content digests for integrity verification. A future cloud store or
    another developer ingests this; the format is the contract.
    """
    led = Ledger(find_root())
    import hashlib
    root = find_root()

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
                      "arm": r["arm"], "prompt": r["prompt"][:200] + "..." if len(r["prompt"]) > 200 else r["prompt"],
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
                ev = {"decision": e.get("decision",""), "arm": e.get("arm",""), **meta}
                # Active evidence must be both present and byte-identical to
                # the ingested digest. Never attach changed contents to an old
                # hash or emit a bundle that only claims to carry a payload.
                fname = meta.get("file", "")
                if fname:
                    found = False
                    for search_dir in [root.parent,
                                       root.parent / "arms" / (e.get("arm") or "")]:
                        fpath = search_dir / fname
                        if not fpath.exists():
                            continue
                        found = True
                        try:
                            raw = fpath.read_bytes()
                            actual_sha = hashlib.sha256(raw).hexdigest()[:16]
                            if meta.get("sha") and actual_sha != meta["sha"]:
                                print(
                                    f"export refused: evidence digest mismatch for {fname} "
                                    f"(recorded {meta['sha']}, actual {actual_sha}); re-ingest it",
                                    file=sys.stderr,
                                )
                                return 3
                            ev["data"] = json.loads(raw)
                            ev["embedded"] = True
                        except (json.JSONDecodeError, OSError) as exc:
                            print(f"export refused: unreadable evidence {fname}: {exc}",
                                  file=sys.stderr)
                            return 3
                        break
                    if not found:
                        print(f"export refused: active evidence file missing: {fname}",
                              file=sys.stderr)
                        return 3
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
        "close": close_data if close_data else None,
        "evidence": evidence,
        "recorded_acquisition_minutes": spend,
        "execution_gate": led.gate_all(),
        "skill": {
            "name": "investigate",
            "install": "git clone https://github.com/remyxai/investigate ~/inv && cp -r ~/inv/skills/investigate ~/.claude/skills/",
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

    out = Path(args.out) if args.out else root.parent / "investigation_bundle.json"
    out.write_text(json.dumps(bundle, indent=1, sort_keys=True))
    _print_json({"record_type": "export", "path": str(out),
                 "digest": bundle["manifest"]["digest"][:16],
                 "preregs": len(preregs), "challenges": len(challenges),
                 "hands": len(hands)})
    return 0


def cmd_share(args) -> int:
    """Export the investigation, create a private GitHub gist, and return
    a viewer URL + the raw bundle URL. Sharing becomes installing: the
    viewer shows the install card, the gist serves agents the JSON."""
    led = Ledger(find_root())
    if not args.public:
        pr = led.prereg_latest()
        if not pr or pr["status"] != "locked":
            print("refused: share requires a locked pre-registration "
                  "(an unlocked investigation is a draft, not a result)",
                  file=sys.stderr)
            return 3
    # export first
    import subprocess as sp
    export_path = find_root().parent / "investigation_bundle.json"
    r = sp.run([sys.executable, "-m", "investigate.cli", "export",
                "--out", str(export_path)],
               capture_output=True, text=True)
    if r.returncode != 0:
        print("export failed: " + r.stderr[:150], file=sys.stderr)
        return 2
    # self-contained mode: embed bundle JSON in the viewer HTML
    # (zero infrastructure — openable in any browser, shareable as a file)
    # packaged copy first (wheel installs), repo checkout second
    packaged = Path(__file__).parent / "viewer" / "view.html"
    viewer_src = packaged if packaged.exists() else (
        Path(__file__).parent.parent.parent / "viewer" / "view.html")
    if not viewer_src.exists():
        viewer_src = Path("viewer/view.html")
    if viewer_src.exists() and not args.no_inline:
        vs = viewer_src.read_text()
        bundle_json = export_path.read_text()
        # inject the bundle as a global variable before the script runs.
        # The bundle is untrusted text: it goes in as a JSON-escaped string
        # literal with every '<' escaped to <, so no '</script>'
        # sequence can break out of the element, and JSON.parse restores it.
        import json as _json
        js_literal = _json.dumps(bundle_json).replace("<", "\\u003c")
        inline = vs.replace(
            "<script>",
            f'<script>window._embeddedBundle = JSON.parse({js_literal});</script>\n<script>')
        inline_path = find_root().parent / "investigation.html"
        inline_path.write_text(inline)

    # Local by default: sharing never uploads unless explicitly requested.
    if not getattr(args, "publish_gist", False):
        _print_json({"record_type": "share", "mode": "local",
                     "inline_html": str(find_root().parent / "investigation.html"),
                     "bundle_path": str(export_path),
                     "note": "local artifacts only; pass --publish-gist to "
                             "upload the bundle as a (secret) GitHub gist"})
        return 0

    gh = sp.run(["gh", "gist", "create", str(export_path),
                 "--desc", f"Investigation: {(led.meta('question') or 'untitled')[:60]}",
                 "--filename", "investigation_bundle.json"] +
                (["--public"] if args.public else []),
               capture_output=True, text=True,
               env={k: v for k, v in os.environ.items()})
    if gh.returncode != 0:
        # fall back: just return the local file path
        _print_json({"record_type": "share", "mode": "local-only",
                     "bundle_path": str(export_path),
                     "note": "gist creation failed (gh auth?); share the file directly"})
        return 0
    gist_url = gh.stdout.strip().splitlines()[-1]
    gist_id = gist_url.rstrip("/").split("/")[-1]
    # The raw URL needs the owning username; ask the API for the true
    # per-file raw_url instead of guessing a placeholder path.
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
    _print_json({
        "record_type": "share",
        "mode": "gist",
        "gist_url": gist_url,
        "viewer_url": viewer_url,
        "raw_bundle_url": raw_url,
        "inline_html": str(find_root().parent / "investigation.html"),
        "bundle_path": str(export_path),
        "install": "git clone https://github.com/remyxai/investigate ~/inv && cp -r ~/inv/skills/investigate ~/.claude/skills/",
        "note": "viewer for humans; raw JSON for agents; install card in both"
    })
    return 0


def cmd_ledger(args) -> int:
    led = Ledger(find_root())
    pr = led.prereg_latest()
    rows = led.entries()
    _print_json({
        "question": led.meta("question"),
        "presentation": json.loads(led.meta("presentation")) if led.meta("presentation") else None,
        "prereg_status": pr["status"] if pr else None,
        "arms": [a["name"] for a in led.arms()],
        "entries": [{"kind": r["kind"], "value": r["value"], "arm": r["arm"],
                     "decision": r["decision"]} for r in rows],
    })
    return 0


def cmd_context(args) -> int:
    """Render the deterministic, metadata-only continuation projection."""
    led = Ledger(find_root())
    if args.ref:
        if args.format != "json":
            print("context --ref currently supports --format json only",
                  file=sys.stderr)
            return 2
        content = json.dumps(C.resolve_ref(led, args.ref), indent=1,
                             ensure_ascii=False, sort_keys=True) + "\n"
    else:
        content = C.render_context(C.build_context(led), args.format)
    if not args.out:
        sys.stdout.write(content)
        return 0

    out = Path(args.out)
    if out.exists() and not args.force:
        print(f"refused: output already exists: {out.name} (use --force)",
              file=sys.stderr)
        return 3
    if not out.parent.exists():
        print(f"cannot write context: parent directory does not exist: "
              f"{out.parent.name}", file=sys.stderr)
        return 2
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=str(out.parent),
                prefix=f".{out.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(out))
    except OSError:
        if temporary:
            temporary.unlink(missing_ok=True)
        print(f"cannot write context: write failed for {out.name}",
              file=sys.stderr)
        return 2
    _print_json({"record_type": "context_written", "path": out.name,
                 "format": args.format})
    return 0


def cmd_resume(args) -> int:
    led = Ledger(find_root())
    context = C.build_context(led)
    pr = led.prereg_latest()
    _print_json({
        "question": context["investigation"]["question"],
        "presentation": context.get("presentation_summary"),
        "prereg": pr["status"] if pr else "none",
        "cleared_to_dispatch": context["lifecycle"]["cleared_to_dispatch"],
        "blocker": context["lifecycle"]["blocker"],
        "gathered": context["counts"]["gathered"],
        "arms": [a["name"] for a in led.arms()],
        "hands": context["counts"]["hands"],
        "lifecycle": context["lifecycle"]["state"],
        "context_digest": context["source"]["digest"],
    })
    return 0


def cmd_close(args) -> int:
    led = Ledger(find_root())
    pr = led.prereg_latest()
    if not pr:
        print("no pre-registration to close against", file=sys.stderr)
        return 3
    rule = json.loads(pr["doc"]).get("stopping_rule", {}).get("outcomes", [])
    match = next((o for o in rule
                  if o.get("label", "").lower() == args.outcome.lower()), None)
    if not match:
        labels = [o.get("label") for o in rule]
        print(f"outcome '{args.outcome}' is not a pre-committed row ({labels}); "
              "closing under an unregistered outcome is how scope creeps in",
              file=sys.stderr)
        return 3
    close_data = {"outcome": args.outcome, "decision": match.get("decision"),
                  "prereg_ref": f"preregistration:{pr['id']}"}
    if getattr(args, 'rationale', None):
        close_data["rationale"] = args.rationale
    if getattr(args, 'limitations', None):
        close_data["limitations"] = args.limitations
    close_id = led.close_add(close_data)
    _print_json({"record_type": "closed", "id": close_id,
                 "outcome": args.outcome,
                 "pre_committed_decision": match.get("decision"),
                 "rationale": close_data.get("rationale","")[:80],
                 "limitations": close_data.get("limitations","")[:80]})
    return 0


# --- entrypoint ----------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(prog="investigate",
                                 description=__doc__)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init"); s.add_argument("question"); s.set_defaults(func=cmd_init)
    s = sub.add_parser("gather")
    s.add_argument("--kind", required=True,
                   choices=["internal-code", "internal-history", "external"])
    s.add_argument("--ref", required=True); s.add_argument("--note", default="")
    s.set_defaults(func=cmd_gather)

    s = sub.add_parser("decide")
    s.add_argument("--render-prompt", action="store_true")
    s.add_argument("--submit", metavar="FILE")
    s.add_argument("--lock", action="store_true")
    s.add_argument("--actor", default=None,
                   help="who authored this pre-registration (default: agent)")
    s.add_argument("--amendment-note", default=None,
                   help="required reason when superseding a locked pre-reg")
    s.set_defaults(func=cmd_decide)

    s = sub.add_parser("challenge")
    s.add_argument("--render-prompt", action="store_true")
    s.add_argument("--submit", metavar="FILE")
    s.add_argument("--actor", default=None,
                   help="who filed this challenge (default: agent)")
    s.set_defaults(func=cmd_challenge)

    s = sub.add_parser("arm"); s.add_argument("name")
    s.add_argument("--source"); s.add_argument("--base")
    s.set_defaults(func=cmd_arm)

    s = sub.add_parser("dispatch"); s.add_argument("--arm", required=True)
    s.add_argument("--label"); s.add_argument("--dry-run", action="store_true")
    s.add_argument("--timeout", type=int, default=3600)
    s.set_defaults(func=cmd_dispatch)

    s = sub.add_parser("score"); s.add_argument("--file", required=True)
    s.set_defaults(func=cmd_score)

    s = sub.add_parser("receipt"); s.add_argument("evidence")
    s.add_argument("--claim", action="append", required=True)
    s.add_argument("--scope", required=True)
    s.add_argument("--instrument")
    s.set_defaults(func=cmd_receipt)

    s = sub.add_parser("run")
    s.add_argument("argv", nargs="+",
                   help="exact argv to execute (recorded with provenance)")
    s.add_argument("--actor", default=None)
    s.add_argument("--timeout", type=int, default=3600)
    s.set_defaults(func=cmd_run)
    s = sub.add_parser("verify"); s.set_defaults(func=cmd_verify)
    s = sub.add_parser("gate")
    s.add_argument("--add", default=None, help="new condition text")
    s.add_argument("--source", default=None, help="record this enforces (e.g. challenge:4)")
    s.add_argument("--resolve", type=int, default=None, help="condition id to resolve")
    s.add_argument("--note", default=None, help="how it was resolved")
    s.set_defaults(func=cmd_gate)

    s = sub.add_parser("ingest"); s.add_argument("file")
    s.add_argument("--type", default="experimental_results")
    s.add_argument("--provenance", default=None)
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("revise",
        help="compact correction workflow: brief, then validated apply")
    s.add_argument("--evidence", default=None,
                   help="corrected evidence file: re-ingest + revision brief")
    s.add_argument("--type", default="evidence")
    s.add_argument("--provenance", default=None)
    s.add_argument("--apply", action="store_true",
                   help="apply the revised close + re-bound presentation")
    s.add_argument("--outcome", default=None,
                   help="pre-committed stopping-rule label for the revised close")
    s.add_argument("--rationale", default=None)
    s.add_argument("--limitations", default=None)
    s.add_argument("--presentation", default=None,
                   help="re-authored presentation JSON file")
    s.add_argument("--revision-sha", default=None, dest="revision_sha",
                   help="evidence digest from the revision brief; binds the "
                        "apply to the reviewed evidence state")
    s.set_defaults(func=cmd_revise)

    s = sub.add_parser("import"); s.add_argument("file",
        help="path to investigation_bundle.json")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("present")
    s.add_argument("--file", required=True, help="path to presentation.json")
    s.set_defaults(func=cmd_present)
    s = sub.add_parser("export")
    s.add_argument("--out", default=None, help="output path (default: investigation_bundle.json)")
    s.set_defaults(func=cmd_export)
    s = sub.add_parser("share")
    s.add_argument("--publish-gist", action="store_true", dest="publish_gist",
                   help="upload the bundle as a GitHub gist (default: local "
                        "artifacts only — nothing leaves the machine)")
    s.add_argument("--public", action="store_true",
                   help="with --publish-gist: create a public gist (default: secret)")
    s.add_argument("--no-inline", action="store_true",
                   help="skip the self-contained HTML generation")
    s.set_defaults(func=cmd_share)
    s = sub.add_parser("ledger"); s.set_defaults(func=cmd_ledger)
    s = sub.add_parser("context")
    s.add_argument("--format", choices=["json", "yaml", "markdown"],
                   default="json")
    s.add_argument("--out", default=None,
                   help="atomically write the generated context")
    s.add_argument("--force", action="store_true",
                   help="replace an existing --out file")
    s.add_argument("--ref", default=None,
                   help="resolve one stable reference through the safe allowlist")
    s.set_defaults(func=cmd_context)
    s = sub.add_parser("resume"); s.set_defaults(func=cmd_resume)
    s = sub.add_parser("close"); s.add_argument("--outcome", required=True)
    s.add_argument("--rationale", default=None,
                   help="why this outcome (recorded with the close)")
    s.add_argument("--limitations", default=None,
                   help="caveats and unresolved questions")
    s.set_defaults(func=cmd_close)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
