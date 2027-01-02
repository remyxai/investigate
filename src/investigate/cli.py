"""investigate — turn engineering questions into evidence-backed decisions."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__
from . import context as C
from . import core as K
from .core import InvestigateError
from . import dispatch as D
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
    try:
        record = K.init_investigation(Path.cwd(), args.question)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    record["version"] = __version__
    _print_json(record)
    return 0


def cmd_gather(args) -> int:
    _print_json(K.gather(args.kind, args.ref, args.note or ""))
    return 0


def cmd_decide(args) -> int:
    try:
        if args.render_prompt:
            _print_json(K.decide_render_prompt())
            return 0
        if args.submit:
            _print_json(K.decide_submit(_load_json(args.submit), args.actor,
                                        getattr(args, "amendment_note", None),
                                        objective_ref=getattr(
                                            args, "objective", None)))
            return 0
        if args.lock:
            _print_json(K.decide_lock())
            return 0
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    print("decide needs --render-prompt | --submit FILE | --lock", file=sys.stderr)
    return 2


def cmd_objective(args) -> int:
    from . import objective as OBJ
    root = Path.cwd()
    try:
        if args.action == "create":
            _print_json(OBJ.create_objective(root, _load_json(args.spec)))
        elif args.action == "show":
            path = OBJ.find_objective(root)
            if path is None:
                print(f"no objective.json at or above {root}", file=sys.stderr)
                return 2
            _print_json(OBJ.load_objective(path))
        elif args.action == "revise":
            _print_json(OBJ.revise_objective(
                root, _load_json(args.spec) if args.spec else {},
                args.note or ""))
        elif args.action == "advance-baseline":
            _print_json(OBJ.advance_baseline(
                root, args.config, args.investigation, args.decision,
                evidence=args.evidence, note=args.note or "",
                operator_reported=bool(args.operator_reported)))
        elif args.action == "opportunity":
            if args.set_status:
                _print_json(OBJ.set_opportunity_status(
                    root, args.opportunity_id, args.set_status,
                    args.rationale or ""))
            elif args.opportunity_id:
                _print_json(next(o for o in OBJ.opportunities(root)
                                 if o["id"] == args.opportunity_id))
            else:
                _print_json(OBJ.add_opportunity(
                    root, args.hypothesis, args.discriminator,
                    args.est_cost, args.expected_benefit or "unknown"))
        elif args.action == "report":
            _print_json(OBJ.objective_report(root))
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    return 0


def cmd_challenge(args) -> int:
    try:
        if args.render_prompt:
            _print_json(K.challenge_render_prompt())
            return 0
        if getattr(args, "auto_review", False):
            from .challenge_reviewer import reviewer_from_env
            config = reviewer_from_env()
            if config is None:
                print("no reviewer configured: set INVESTIGATE_REVIEWER_BASE_URL, "
                      "INVESTIGATE_REVIEWER_API_KEY, INVESTIGATE_REVIEWER_MODEL",
                      file=sys.stderr)
                return 2
            _print_json(K.challenge_auto_review(config, actor=args.actor))
            return 0
        if args.submit:
            _print_json(K.challenge_submit(_load_json(args.submit), args.actor))
            return 0
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    print("challenge needs --render-prompt | --auto-review | --submit FILE", file=sys.stderr)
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
    # Atomic reservation FIRST: flock(LOCK_EX|LOCK_NB) on a permanent lock
    # file.  A held flock is authoritative evidence of contention regardless
    # of file content; the metadata is diagnostic only.  Dead holders are
    # handled by the OS: their flock is released on exit, so the next
    # acquire succeeds against the same inode without any unlink step.
    holder = K.acquire_dispatch_lock(led.root, target)
    if holder is not None:
        pid = holder.get("pid") if isinstance(holder, dict) else None
        started = holder.get("started_at", "?") if isinstance(holder, dict) else "?"
        print(f"DISPATCH REFUSED: arm '{target}' is reserved by an "
              f"in-flight dispatch (pid {pid}, started {started}) — "
              f"concurrent invocations must not launch duplicate execution",
              file=sys.stderr)
        return 3
    try:
        return _dispatch_locked(led, args, target, doc)
    finally:
        K.release_dispatch_lock(led.root, target)


def _dispatch_locked(led, args, target, doc) -> int:
    """Dispatch body, run while holding the arm's reservation lock."""
    # Cross-session recovery, decided by liveness — never by absence alone.
    # A dispatch_started marker without a hand is ambiguous (interrupted OR
    # currently running); live markers are REFUSED (the --reconcile
    # override does NOT extend to known-live dispatches), dead markers
    # reconcile as failed-with-unknown-outcome.
    recovery = K.reconcile_orphans(led, arm=target, force=args.reconcile)
    for orphan in recovery["reconciled"]:
        print(f"reconciled interrupted dispatch: decision {orphan['id']} "
              f"({orphan['created_at']}) marked hand_failure "
              f"(outcome unknown)", file=sys.stderr)
    for orphan in recovery["live"]:
        print(f"DISPATCH REFUSED: a dispatch to arm '{target}' appears "
              f"IN FLIGHT (decision {orphan['id']}, started "
              f"{orphan['created_at']}) — concurrent invocations must not "
              f"reconcile live work", file=sys.stderr)
        return 3
    for orphan in recovery["foreign"]:
        print(f"DISPATCH REFUSED: dispatch {orphan['id']} was started on "
              f"another host — its liveness cannot be verified from here; "
              f"re-run with --reconcile to record it as interrupted",
              file=sys.stderr)
        return 3
    # Completed vs attempted: only a COMPLETED hand (recorded, parsed, no
    # hand_failure) blocks re-dispatch. Failed, timed-out, and unparseable
    # attempts are recorded but do not block — ordinary re-dispatch is the
    # recovery path, not a --force operation.
    lock = led.prereg_latest()
    since = (lock or {}).get("locked_at") or (lock or {}).get("created_at") \
        or ""
    prior_done = K.completed_hands(led, since, arm=target) if since else []
    prior_failed = K.failed_attempts(led, since, arm=target) if since else []
    if prior_done and not args.force:
        print(f"DISPATCH REFUSED: arm '{target}' already has "
              f"{len(prior_done)} completed hand(s) under the active "
              f"pre-registration (latest {prior_done[-1]['id']}); a "
              f"completed hand is not re-run — use --force to dispatch "
              f"another hand to this arm", file=sys.stderr)
        return 3
    if prior_failed:
        print(f"note: {len(prior_failed)} failed/interrupted attempt(s) "
              f"recorded for arm '{target}' under the active design — "
              f"this dispatch is ordinary recovery", file=sys.stderr)
    did = led.decision_add(args.label or f"hand-{utc_now()}")
    # write-ahead marker with process identity: attributes the in-flight
    # hand to this arm AND makes liveness decidable (a session killed
    # mid-spawn leaves a recoverable, disambiguable signature)
    led.entry_add("dispatch_started", 0.0, decision=did, arm=target,
                  notes=json.dumps({
                      "pid": os.getpid(),
                      "hostname": socket.gethostname(),
                      "start_ticks": K._process_start_ticks(os.getpid()),
                      "arm": target,
                      "started_at": utc_now(),
                      "note": "hand spawning; outcome pending"}))
    arms = {a["name"]: a for a in led.arms()}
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
        # An unparseable hand is an attempt, not a completion: recorded as
        # a failure so re-dispatch stays ordinary recovery.
        led.entry_add("hand_failure", 1.0, decision=did, arm=target,
                      notes=f"hand {hid}: unparseable hand — format miss, "
                            f"not agent failure; re-dispatch normally")
        print(f"note: hand {hid} return UNPARSEABLE — recorded as a failed "
              f"attempt; a normal re-dispatch (no --force) is the recovery "
              f"path", file=sys.stderr)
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
    pr = led.prereg_latest()
    active_ref = f"preregistration:{pr['id']}" if pr else None
    if args.design is not None and active_ref is not None \
            and args.design != active_ref:
        print(f"refused: --design '{args.design}' is not the active "
              f"committed design ({active_ref}); receipts bind to the "
              f"design they were produced under", file=sys.stderr)
        return 3
    # --instrument: a file the tool hashes itself. Caller-supplied
    # "file@sha16" strings would blur verified artifact identity with a
    # caller assertion, so they are refused with the reason — register
    # additional artifacts as evidence files instead.
    instrument_path = None
    if args.instrument is not None:
        instrument_path = Path(args.instrument)
        if not instrument_path.is_file():
            hint = (" Caller-supplied digests are not accepted; register "
                    "additional artifacts as evidence files."
                    if "@" in args.instrument else "")
            print(f"--instrument must be an existing file path (the digest "
                  f"is computed by the tool); got {args.instrument!r}."
                  f"{hint}", file=sys.stderr)
            return 2
    # --scope: a JSON object, validated at the boundary so malformed input
    # gets a usage error instead of a raw JSONDecodeError traceback.
    try:
        scope = json.loads(args.scope)
    except json.JSONDecodeError as e:
        print(f"--scope must be a JSON object, e.g. "
              f"'{{\"store\": \"x\", \"queries\": 8}}'; got "
              f"{args.scope[:60]!r} ({e.msg})", file=sys.stderr)
        return 2
    if not isinstance(scope, dict):
        print(f"--scope must be a JSON object; got "
              f"{type(scope).__name__} {args.scope[:40]!r}",
              file=sys.stderr)
        return 2
    out = emit_receipt(Path(args.evidence), args.claim,
                       scope,
                       instrument_path=instrument_path,
                       rung=args.rung,
                       validity=list(args.validity) if args.validity else None,
                       revalidate=list(args.revalidate) if args.revalidate else None,
                       governing_design=args.design if args.design is not None
                       else active_ref,
                       execution_ref=args.execution_ref)
    eid = led.entry_add("receipt", 0.0, notes=json.dumps(
        {"path": str(out), "claims": args.claim,
         "evidence_sha": __import__("hashlib").sha256(
             Path(args.evidence).read_bytes()).hexdigest()[:16],
         **({"ladder_rung": args.rung} if args.rung is not None else {}),
         **({"validity_conditions": list(args.validity)}
            if args.validity else {}),
         **({"revalidation_guidance": list(args.revalidate)}
            if args.revalidate else {}),
         **({"governing_design": args.design if args.design is not None
             else active_ref} if active_ref else {}),
         **({"execution_ref": args.execution_ref}
            if args.execution_ref else {})}))
    _print_json({"record_type": "receipt", "path": str(out), "ledger_entry": eid,
                 "governing_design": args.design if args.design is not None
                 else active_ref})
    return 0


def cmd_record_external(args) -> int:
    """Record an execution that happened outside this process — the
    developer's own pytest/CI run — as real ledger work with honest
    provenance. Thin wrapper over the shared core (MCP parity: the audit
    and grounding treat these identically regardless of surface)."""
    import shlex
    try:
        argv = shlex.split(args.command)
    except ValueError as e:
        print(f"refused: --command does not parse: {e}", file=sys.stderr)
        return 2
    if not argv:
        print("refused: --command required (full argv, quoted values "
              "preserved)", file=sys.stderr)
        return 2
    try:
        out = K.record_external_execution(
            argv, args.actor, args.exit, rung=args.rung,
            execution_provenance=args.execution_provenance,
            governing_design=args.design,
            wall_seconds=args.wall_seconds,
            note=args.note or "")
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_run(args) -> int:
    """Direct recorded execution — the sanctioned path when the orchestrator
    must run an experiment itself (hands unavailable, timeout, permissions).
    Records actor provenance and cost; there is no unrecorded way to spend.

    With --rung and --design, the execution satisfies the receipt-to-execution
    reconciliation requirements (PR #15 / D1 fix): a receipt citing this
    execution can ground the corresponding ladder rung.

    Commitment validation: --rung requires a locked design (exploratory
    work without a committed design stays unbound — it is preserved but
    cannot ground a ladder rung). --design, when explicit, must name a
    locked preregistration. When omitted, the active locked prereg is used
    if one exists; otherwise the execution is recorded without a design
    binding.
    """
    led = Ledger(find_root())
    pr = led.prereg_latest()
    active_ref = f"preregistration:{pr['id']}" if pr else None
    active_locked = pr is not None and pr.get("status") == "locked"

    # D1 commitment validation: rung binding requires a committed design
    # AND the rung must be a registered fidelity in that design's ladder
    if args.rung is not None:
        if args.design is not None:
            # explicit --design: must be the active LOCKED prereg
            if not active_locked or args.design != active_ref:
                print(f"refused: --rung {args.rung} requires a locked design; "
                      f"{'no locked design exists' if not active_locked else f'{args.design!r} is not the active locked design ({active_ref})'} "
                      f"— exploratory work is preserved unbound (omit --rung "
                      f"to record without a rung binding)", file=sys.stderr)
                return 3
        elif not active_locked:
            print(f"refused: --rung {args.rung} requires a locked design but "
                  f"the latest preregistration is "
                  f"{'not present' if pr is None else pr.get('status', 'unknown')} "
                  f"— omit --rung to record an unbound exploratory execution",
                  file=sys.stderr)
            return 3
        # Rung membership: the supplied rung must be registered in the
        # locked design's experiment ladder (reuses the MCP evaluate
        # validation semantics)
        registered = set()
        try:
            ladder = json.loads(pr["doc"]).get("experiment_ladder") or []
            registered = {step.get("fidelity") for step in ladder
                          if isinstance(step, dict)}
        except (json.JSONDecodeError, TypeError):
            pass
        if args.rung not in registered:
            print(f"refused: rung {args.rung} is not registered in the "
                  f"locked design's ladder ({sorted(r for r in registered if r is not None)}); "
                  f"register the rung in the design or omit --rung",
                  file=sys.stderr)
            return 3
    elif args.design is not None:
        # explicit --design without --rung: must still name the active locked
        if not active_locked or args.design != active_ref:
            print(f"refused: --design '{args.design}' is not the active "
                  f"locked design ({active_ref if active_locked else 'none locked'})",
                  file=sys.stderr)
            return 3

    import subprocess as sp
    import time as _t
    t0 = _t.time()
    try:
        proc = sp.run(args.argv, cwd=str(find_root().parent),
                      capture_output=True, text=True, timeout=args.timeout)
    except sp.TimeoutExpired as e:
        wall = _t.time() - t0
        # D4: record the failed attempt with measured expenditure
        partial_out = (e.stdout or b"").decode("utf-8", "replace") \
            if isinstance(e.stdout, bytes) else (e.stdout or "")
        notes = {"actor": args.actor or "orchestrator",
                 "argv": args.argv,
                 "returncode": None,
                 "timeout": True,
                 "wall_seconds": round(wall, 3),
                 "stdout_tail": partial_out[-400:]}
        if args.rung is not None:
            notes["ladder_rung"] = args.rung
        design = args.design if args.design is not None \
            else (active_ref if active_locked else None)
        if design:
            notes["governing_design"] = design
        eid = led.entry_add("direct_execution", round(wall / 60, 4),
                            decision="", arm="",
                            notes=json.dumps(notes))
        _print_json({"record_type": "direct_execution", "entry": eid,
                     "returncode": None, "timeout": True,
                     "wall_seconds": round(wall, 3),
                     "governing_design": design,
                     "actor": args.actor or "orchestrator"})
        print(f"TIMEOUT after {round(wall, 1)}s — execution recorded as "
              f"a failed attempt (entry {eid})", file=sys.stderr)
        return 124  # standard timeout exit code
    except OSError as e:
        wall = _t.time() - t0
        notes = {"actor": args.actor or "orchestrator",
                 "argv": args.argv, "returncode": None,
                 "launch_error": str(e),
                 "wall_seconds": round(wall, 3)}
        eid = led.entry_add("direct_execution", round(wall / 60, 4),
                            decision="", arm="",
                            notes=json.dumps(notes))
        print(f"LAUNCH ERROR: {e} — execution attempt recorded (entry {eid})",
              file=sys.stderr)
        return 1
    wall = _t.time() - t0
    notes = {"actor": args.actor or "orchestrator",
             "argv": args.argv,
             "returncode": proc.returncode,
             "stdout_tail": proc.stdout[-400:],
             "wall_seconds": round(wall, 3)}
    if args.rung is not None:
        notes["ladder_rung"] = args.rung
    # Design binding: use explicit --design, else active locked prereg,
    # else nothing (exploratory). Never auto-bind to a draft.
    design = args.design if args.design is not None \
        else (active_ref if active_locked else None)
    if design:
        notes["governing_design"] = design
    eid = led.entry_add("direct_execution", round(wall / 60, 4),
                        decision="", arm="",
                        notes=json.dumps(notes))
    _print_json({"record_type": "direct_execution", "entry": eid,
                 "returncode": proc.returncode,
                 "wall_seconds": round(wall, 3),
                 "governing_design": design,
                 "ladder_rung": args.rung,
                 "actor": args.actor or "orchestrator"})
    return proc.returncode


def cmd_verify(args) -> int:
    """Ledger integrity: receipt entries resolve to real artifacts whose
    digests match; hands reference existing arms; closes cite registered
    outcomes. Reports what's missing, altered, or inconsistent."""
    record = K.verify()
    _print_json(record)
    return 0 if record["ok"] else 1


def cmd_budget(args) -> int:
    """Resource budgets: pre-register ceilings, charge against them, amend.

    Deterministic accounting over append-only rows. A hard ceiling refuses
    the charge that would exceed it; an estimate never refuses. Amendments
    require a reason and are recorded, never overwriting."""
    try:
        if args.action == "status":
            out = K.budget_status(resource=args.resource)
        elif args.action == "set":
            out = K.budget_set(args.resource, args.value,
                               note=args.note or "")
        elif args.action == "estimate":
            out = K.budget_estimate(args.resource, args.value,
                                    note=args.note or "")
        elif args.action == "amend":
            out = K.budget_amend(args.resource, args.value,
                                 reason=args.reason or "", note=args.note or "",
                                 authorized_by=args.authorized_by)
        else:  # charge
            out = K.budget_charge(args.resource, args.value, note=args.note or "")
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_verify_binding(args) -> int:
    """Out-of-band verification of a challenge binding: is this sha256 the
    canonical digest of preregistration:<id> as stored in the ledger?"""
    try:
        out = K.verify_binding(args.prereg_id, args.sha256)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0 if out["matches"] else 3


def cmd_gate(args) -> int:
    """Authoritative execution gate — conditions that must be resolved before
    dispatch (e.g. errata binding on a locked design).

    The gate is investigation state, not presentation: `dispatch` refuses
    while any condition is open. The presentation layer communicates it;
    this table is where it exists.
    """
    led = Ledger(find_root())
    if args.add:
        _print_json(K.gate_add(args.add, args.source or ""))
        return 0
    if args.resolve:
        try:
            _print_json(K.gate_resolve(args.resolve, args.note or ""))
        except InvestigateError as e:
            print(e, file=sys.stderr)
            return e.code
        return 0
    _print_json(K.gate_list())
    return 0


def cmd_revise(args) -> int:
    """Compact correction workflow: bookkeeping automated, judgment preserved."""
    try:
        if args.evidence:
            _print_json(K.revise_evidence_brief(Path(args.evidence),
                                                args.type or "evidence",
                                                args.provenance or ""))
            return 0
        if args.apply:
            _print_json(K.revise_apply(args.outcome,
                                       Path(args.presentation) if args.presentation else None,
                                       args.revision_sha, args.rationale,
                                       args.limitations))
            return 0
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    print("revise needs --evidence FILE | (--apply --outcome L --presentation F)",
          file=sys.stderr)
    return 2


def cmd_ingest(args) -> int:
    """Record a result file as investigation evidence (with digest).

    Evidence lives in the ledger, not just on disk — export embeds what is
    recorded, and claims cite what is embedded.
    """
    try:
        _print_json(K.ingest_evidence(Path(args.file), args.type,
                                      args.provenance or ""))
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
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
        """Resolve a bundle evidence destination without leaving cwd.

        Permits safe nested relative paths (baseline/results.json) while
        rejecting path traversal (..) and symlink escapes."""
        fname = ev.get("file") or ""
        arm = ev.get("arm") or ""
        # External artifacts are registrations without local payloads;
        # they never materialize, so path resolution returns None.
        if fname.startswith("[external]/"):
            return None
        base = cwd
        if arm:
            arms_root = (cwd / "arms").resolve()
            base = (arms_root / arm).resolve()
            if not base.is_relative_to(arms_root):
                raise ValueError(f"unsafe arm path: {arm}")
        # Reject traversal components but permit nested subdirectories
        from pathlib import PurePosixPath
        parts = PurePosixPath(fname.replace("\\", "/")).parts
        if ".." in parts or any(p.startswith("/") for p in parts):
            raise ValueError(f"unsafe evidence path: {fname}")
        # Prevent evidence from overwriting reserved investigation state
        if parts and parts[0] == ".investigate":
            raise ValueError(f"evidence path targets reserved .investigate/: {fname}")
        fpath = (base / fname).resolve()
        if not fpath.is_relative_to(base):
            raise ValueError(f"evidence path escapes base: {fname}")
        # Double-check: resolved path must not land inside .investigate/
        invest_dir = (base / ".investigate").resolve()
        if fpath == invest_dir or (invest_dir.exists() and
                                    fpath.is_relative_to(invest_dir)):
            raise ValueError(f"evidence path targets reserved .investigate/: {fname}")
        if create_parent:
            fpath.parent.mkdir(parents=True, exist_ok=True)
        return fpath

    for ev in bundle.get("evidence", []):
        fname = ev.get("file") or ""
        has_payload = ev.get("data") is not None or ev.get("data_b64") is not None
        if fname and has_payload and not fname.startswith("[external]/"):
            try:
                _evidence_path(ev)
            except ValueError as exc:
                print(f"refused {exc}", file=sys.stderr)
                return 3
        # Preflight: decode and verify native payloads BEFORE creating any
        # local state, so a corrupted bundle leaves a clean destination.
        if ev.get("data_b64") is not None and ev.get("sha"):
            import base64 as _b64
            import hashlib as _hl
            try:
                decoded = _b64.b64decode(ev["data_b64"])
            except Exception as exc:
                print(f"refused: evidence '{fname}' has invalid base64 "
                      f"encoding: {exc}", file=sys.stderr)
                return 3
            decoded_sha = _hl.sha256(decoded).hexdigest()[:16]
            if decoded_sha != ev["sha"]:
                print(f"refused: evidence '{fname}' digest mismatch "
                      f"(recorded {ev['sha']}, decoded {decoded_sha}); "
                      f"the payload is corrupted or was modified after "
                      f"export", file=sys.stderr)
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
    # Stable identity travels with the bundle: a moved/imported investigation
    # keeps the id its episodes were recorded under. Bundles from
    # before stable ids import without one and adopt one on first write.
    if bundle.get("investigation_id"):
        led.set_meta("investigation_id", bundle["investigation_id"])
    if bundle.get("schema_version"):
        led.set_meta("schema_version", bundle["schema_version"])
    # The learning record is part of the portable state: episodes re-enter
    # the append-only table with their original ids and timestamps.
    for ep in (bundle.get("episodes") or {}).get("episodes", []):
        doc = ep.get("doc") or {}
        try:
            led.db.execute(
                "INSERT INTO episodes(id,kind,investigation_id,doc,created_at)"
                " VALUES(?,?,?,?,?)",
                (ep.get("id"), ep.get("kind", "imported"),
                 ep.get("investigation_id") or bundle.get("investigation_id"),
                 json.dumps(doc, ensure_ascii=False, sort_keys=True),
                 ep.get("created_at", utc_now())))
        except sqlite3.IntegrityError:
            pass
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
                if k not in {"data", "data_b64", "embedded", "encoding",
                             "content_type", "availability", "decision", "arm"}}
        meta["imported"] = True
        source_sha = ev.get("sha")
        is_external = (fname or "").startswith("[external]/")
        has_json_data = ev.get("data") is not None
        has_b64_data = ev.get("data_b64") is not None
        if fname and not is_external and (has_json_data or has_b64_data):
            fpath = _evidence_path(ev, create_parent=True)
            if has_b64_data:
                import base64
                raw_bytes = base64.b64decode(ev["data_b64"])
            else:
                raw_bytes = json.dumps(ev["data"], indent=1).encode()
            import hashlib
            decoded_sha = hashlib.sha256(raw_bytes).hexdigest()[:16]
            fpath.write_bytes(raw_bytes)
            meta["sha"] = decoded_sha
            meta["materialized"] = True
            # For JSON payloads, preserve the original ingest digest as provenance
            if has_json_data and source_sha and source_sha != decoded_sha:
                meta["source_sha"] = source_sha
        elif is_external:
            # External registration: preserve without materializing
            if source_sha:
                meta["sha"] = source_sha
            meta["materialized"] = False
            meta["availability"] = ev.get("availability", "external_unavailable")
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


def cmd_present(args) -> int:
    """Author the structured presentation record for this investigation."""
    doc = json.loads(pathlib.Path(args.file).read_text())
    try:
        K.present(doc)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    print(f"presentation recorded ({args.file})")
    return 0


def cmd_export(args) -> int:
    """Export the investigation as a portable, digest-manifested bundle."""
    try:
        _print_json(K.export_bundle(Path(args.out) if args.out else None))
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    return 0


def cmd_export_lc(args) -> int:
    """Export investigation into a Learning Contract store.

    With --include-bundle, referenced claims from other investigations are
    resolved by importing their portable LC store into the combined output.
    The resulting store validates without dangling cross-investigation refs."""
    from .lc_export import export_to_lc
    root = find_root()
    dest = Path(args.dest) if args.dest else root.parent / "learning_contract"
    bundles = [Path(b) for b in (args.include_bundle or [])]
    # Auto-discover bundles from the registry when no manual bundles given.
    # Manual --include-bundle is explicit operator intent: nothing else is
    # added silently (the unresolved-supersession report names what is
    # missing instead).
    if not bundles and not args.no_auto_discover:
        from . import registry as R
        scan_dirs = getattr(args, "export_scan_dir", None)
        search_dirs = [Path(d) for d in scan_dirs] if scan_dirs \
            else _default_registry_dirs()
        reg = R.scan(search_dirs)
        if reg:
            led = Ledger(root)
            auto = R.auto_discover_bundles(root, reg, led.entries())
            led.close()
            if auto:
                bundles = auto
                print(f"auto-discovered {len(auto)} referenced bundle(s)",
                      file=sys.stderr)
        # Superseding bundles : stores where another
        # investigation superseded one of THIS investigation's claims.
        # Including them on re-export means a superseded claim is never
        # resurrected as active by exporting its own investigation again.
        led = Ledger(root)
        own_iid = led.investigation_id()
        led.close()
        if own_iid and own_iid != "unknown":
            inc_stores, edges, competing = R.incoming_supersessions(
                search_dirs, own_iid)
            if competing:
                # Never silently pick a successor — and never proceed on
                # ambiguity: if the ONLY discovered relationships are
                # competing, excluding the conflicting bundles would let
                # the export succeed and resurrect the superseded claim
                # as active. Refuse the export outright; the operator
                # resolves which successor is real via --include-bundle.
                for cid, succs in competing.items():
                    print(f"COMPETING SUPERSESSION: {cid} is superseded "
                          f"by {succs[0]} AND {succs[1]} across stores — "
                          f"resolve explicitly with --include-bundle",
                          file=sys.stderr)
                print("refusing to export while competing supersession "
                      "edges exist", file=sys.stderr)
                return 3
            if edges:
                bundles = bundles + [p for p in inc_stores if p not in bundles]
                print(f"auto-discovered {len(inc_stores)} superseding "
                      f"bundle(s); {len(edges)} claim(s) superseded "
                      f"cross-investigation", file=sys.stderr)
    try:
        summary = export_to_lc(root, dest, include_bundles=bundles or None)
    except Exception as e:
        print(f"export-lc failed: {e}", file=sys.stderr)
        return 1
    if summary["validation_problems"]:
        for p in summary["validation_problems"]:
            print(f"VALIDATION: {p}", file=sys.stderr)
        _print_json(summary)
        return 3
    if summary.get("import_errors"):
        for e in summary["import_errors"]:
            print(f"IMPORT ERROR: {e}", file=sys.stderr)
        _print_json(summary)
        return 3
    if summary.get("unresolved_applications"):
        for u in summary["unresolved_applications"]:
            print(f"UNRESOLVED: {u}", file=sys.stderr)
        _print_json(summary)
        return 3
    _print_json(summary)
    if summary.get("status") == "conflict":
        # A conflicting export committed NOTHING; the store on disk is
        # the pre-export state. Exit nonzero so automation treats this
        # as incomplete, not as a successful publication.
        return 4
    return 0


def cmd_share(args) -> int:
    """Export the investigation, create a private GitHub gist, and return
    a viewer URL + the raw bundle URL. Sharing becomes installing: the
    viewer shows the install card, the gist serves agents the JSON."""
    try:
        _print_json(K.share(publish_gist=getattr(args, "publish_gist", False),
                            public=args.public, no_inline=args.no_inline))
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    return 0


def cmd_ledger(args) -> int:
    _print_json(K.ledger_summary())
    return 0


def cmd_context(args) -> int:
    """Render the deterministic, metadata-only continuation projection.
    With --with-knowledge, the compiler selects relevant prior claims."""
    # Determine registry dirs for the compiler
    registry_dirs = None
    if getattr(args, "with_knowledge", False) and not args.ref:
        scan_dirs = getattr(args, "context_scan_dir", None)
        registry_dirs = [Path(d) for d in scan_dirs] if scan_dirs \
            else _default_registry_dirs()
    try:
        content = K.context(ref=args.ref, fmt=args.format,
                            registry_dirs=registry_dirs)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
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
    _print_json(K.resume())
    return 0


def cmd_close(args) -> int:
    try:
        out = K.close(args.outcome,
                      getattr(args, "rationale", None),
                      getattr(args, "limitations", None),
                      evidence_refs=getattr(args, "evidence_refs", None))
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    # Capture gaps are integrity warnings, not failures: the close stands,
    # but every gap is surfaced where the operator cannot miss it.
    for g in out.get("capture_gaps", []):
        print(f"CAPTURE GAP [{g['kind']}] {g['summary']}", file=sys.stderr)
    _print_json(out)
    return 0


def cmd_brief_verify(args) -> int:
    """Verify a brief's pinned facts against primary sources."""
    from .brief_verify import verify_brief
    brief = _load_json(args.brief)
    problems, notes = verify_brief(brief)
    for n in notes:
        print(f"note: {n}", file=sys.stderr)
    if problems:
        for p in problems:
            print(f"BRIEF MISMATCH: {p}", file=sys.stderr)
        print(json.dumps({"verified": False, "problems": problems}))
        return 1
    print(json.dumps({"verified": True, "problems": []}))
    return 0


def cmd_observe(args) -> int:
    """Record an explicit measurement with its scope and provenance."""
    try:
        out = K.record_observation(
            measured_property=args.property,
            value=args.value,
            conditions=args.conditions,
            instrument=args.instrument,
            provenance=args.provenance or "directly_observed",
            established_scope=args.scope,
            intervention_ref=args.intervention_ref,
            supersedes=args.supersedes,
            decision_refs=args.decision_ref)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_void(args) -> int:
    """Void an observation: audited, preserved, excluded from active use."""
    try:
        out = K.void_observation(args.entry, args.reason)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_claim(args) -> int:
    """Record a scoped knowledge claim with supporting evidence."""
    try:
        out = K.record_claim(
            statement=args.statement,
            knowledge_type=args.type,
            source_refs=list(args.sources) if args.sources else [],
            applicability_conditions=args.applicability or "",
            exclusion_conditions=args.exclusions or "",
            established_scope=args.scope,
            claim_scope=args.claim_scope,
            category=args.category,
            authority_class=args.authority_class,
            authority_ref=args.authority_ref,
            supersedes=args.supersedes)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_reconcile_claims(args) -> int:
    """Reconcile duplicate claim captures: first capture keeps the
    identity, later identical captures are marked duplicate_of it —
    preserved as audit evidence, excluded from active knowledge."""
    try:
        out = K.reconcile_claim_duplicates()
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_apply(args) -> int:
    """Record which prior finding influenced a decision.

    --claim accepts either a local entry ID (11 or 11:1) or a stable LC
    identity from another investigation (lc_kc_inv_abc_11:1) for
    cross-investigation knowledge application.

    --decision must reference a decision recorded with 'investigate decide-apply'
    or created by dispatch."""
    # Parse claim ref: either "ENTRY_ID:VERSION" or "LC_ID:VERSION"
    claim_ref = args.claim
    claim_version = 1
    if ":" in claim_ref:
        parts = claim_ref.rsplit(":", 1)
        try:
            claim_version = int(parts[1])
            claim_ref = parts[0]
        except ValueError:
            # the last segment isn't a version number — treat the whole
            # string as the ref with default version
            pass
    try:
        out = K.record_application(
            claim_ref=claim_ref,
            claim_version=claim_version,
            target_decision=args.decision,
            applicability=args.applicability,
            rationale=args.rationale,
            influenced=args.influenced,
            revalidation=args.revalidation)
    except InvestigateError as e:
        print(e, file=sys.stderr)
        return e.code
    _print_json(out)
    return 0


def cmd_predict(args) -> int:
    """Route a question: known/novel, predicted fidelity, estimated cost.
    When a registry exists, includes similar prior investigations."""
    from .intelligence import predict
    result = predict(args.question)
    # Enrich with registry if available
    from . import registry as R
    search_dirs = _default_registry_dirs()
    reg = R.scan(search_dirs)
    if reg:
        from . import compiler as Comp
        compiled = Comp.compile_knowledge(args.question, "", reg, max_claims=3)
        result["similar_investigations"] = [
            {"claim_id": c["claim_id"], "version": c["version"],
             "statement": c["statement"][:150],
             "relevance": c["relevance_score"],
             "investigation_id": c["investigation_id"],
             "applicability_conditions": c.get("applicability_conditions"),
             "exclusion_conditions": c.get("exclusion_conditions")}
            for c in compiled
        ]
    _print_json(result)
    return 0


def cmd_registry(args) -> int:
    """Build or query the local knowledge registry."""
    from . import registry as R
    search_dirs = [Path(d) for d in args.scan_dir] if args.scan_dir \
        else _default_registry_dirs()
    reg = R.scan(search_dirs)
    if args.query:
        results = R.find_relevant(args.query, reg)
        _print_json({"query": args.query, "results": results,
                     "total_indexed": len(reg)})
    else:
        _print_json({"registry": reg, "total": len(reg),
                     "search_dirs": [str(d) for d in search_dirs]})
    if args.output:
        Path(args.output).write_text(json.dumps(reg, indent=2))
        print(f"registry written to {args.output}", file=sys.stderr)
    return 0


def _default_registry_dirs() -> list:
    """Default directories to scan for LC stores.

    Only the current investigation's parent directory is scanned by
    default — NOT arbitrary sibling or home directories. Broader scans
    require explicit --scan-dir authorization.
    """
    dirs = []
    try:
        root = find_root()
        dirs.append(root.parent)  # the investigation's own directory
    except SystemExit:
        dirs.append(Path.cwd())
    return dirs


def cmd_episodes(args) -> int:
    """Export the learning record: versioned episode projection + eligibility
    counts. --jsonl writes one episode doc per line for
    training/evaluation tooling; default prints the full JSON export."""
    from .episodes import export_episodes
    led = Ledger(K.resolve_root())
    try:
        export = export_episodes(led)
    finally:
        led.close()
    if args.jsonl:
        out = Path(args.jsonl)
        with out.open("w") as fh:
            for ep in export["episodes"]:
                fh.write(json.dumps(ep, ensure_ascii=False,
                                    sort_keys=True) + "\n")
        _print_json({"record_type": "episodes_exported", "path": str(out),
                     "episodes": len(export["episodes"]),
                     "eligibility": export["eligibility"]})
    else:
        _print_json(export)
    return 0


# --- entrypoint ----------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(prog="investigate",
                                 description=__doc__)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init"); s.add_argument("question"); s.set_defaults(func=cmd_init)
    s = sub.add_parser("predict"); s.add_argument("question"); s.set_defaults(func=cmd_predict)
    s = sub.add_parser("gather")
    s.add_argument("--kind", required=True,
                   choices=["internal-code", "internal-history", "external",
                            "ci-log", "pr-state", "test-output",
                            "dependency-state"])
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
    s.add_argument("--objective", metavar="ID@VERSION", default=None,
                   help="bind this design to a workspace objective version "
                        "(investigate objective show); the binding records "
                        "the objective's digest and refuses stale versions")
    s.set_defaults(func=cmd_decide)

    s = sub.add_parser(
        "objective",
        help="persistent engineering objective: one stable, digested "
             "statement of what 'better' means, shared by every "
             "investigation under this workspace")
    s.add_argument("action", choices=["create", "show", "revise",
                                      "advance-baseline", "opportunity",
                                      "report"])
    s.add_argument("--spec", metavar="FILE",
                   help="objective spec JSON (create; full or partial "
                        "overlay for revise)")
    s.add_argument("--note", default="",
                   help="revision note (revise) or context (advance-baseline)")
    s.add_argument("--config",
                   help="new preferred baseline configuration "
                        "(advance-baseline)")
    s.add_argument("--investigation",
                   help="investigation directory under this workspace whose "
                        "decision advances the baseline (advance-baseline)")
    s.add_argument("--evidence", action="append", default=None,
                   help="evidence reference supporting the advancement "
                        "(repeatable; ledger-entry refs like observation:4 "
                        "must resolve in --investigation's ledger)")
    s.add_argument("--decision", default=None, metavar="CLOSE_REF",
                   help="the advancing decision as close:<id> in "
                        "--investigation's ledger (advance-baseline)")
    s.add_argument("--operator-reported", dest="operator_reported",
                   action="store_true",
                   help="record the adoption explicitly as unverified when "
                        "the referenced decision or evidence does not "
                        "resolve — the report keeps operator-reported "
                        "adoption distinct from verified adoption")
    s.add_argument("--hypothesis",
                   help="what the opportunity would establish (opportunity)")
    s.add_argument("--discriminator",
                   help="what result would refute it (opportunity)")
    s.add_argument("--est-cost", dest="est_cost",
                   help="rough cost estimate (opportunity)")
    s.add_argument("--expected-benefit", dest="expected_benefit",
                   default=None,
                   help="expected benefit if it holds (opportunity; "
                        "default 'unknown')")
    s.add_argument("--set-status", dest="set_status", default=None,
                   choices=["selected", "deferred", "dismissed", "proposed"],
                   help="update an opportunity's status — selection is a "
                        "recorded decision, distinct from any dispatch")
    s.add_argument("--opportunity-id", dest="opportunity_id", default=None)
    s.add_argument("--rationale", default="",
                   help="why the status was set (opportunity --set-status)")
    s.set_defaults(func=cmd_objective)

    s = sub.add_parser("challenge")
    s.add_argument("--render-prompt", action="store_true")
    s.add_argument("--auto-review", action="store_true", dest="auto_review",
                   help="have the configured reviewer (INVESTIGATE_REVIEWER_* "
                        "env) run the challenge and record the verdict")
    s.add_argument("--submit", metavar="FILE")
    s.add_argument("--actor", default=None,
                   help="who filed this challenge (default: agent)")
    s.set_defaults(func=cmd_challenge)

    s = sub.add_parser("arm"); s.add_argument("name")
    s.add_argument("--source"); s.add_argument("--base")
    s.set_defaults(func=cmd_arm)

    s = sub.add_parser("dispatch"); s.add_argument("--arm", required=True)
    s.add_argument("--label"); s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true",
                   help="dispatch another hand even if the arm already has "
                        "a completed hand under the active pre-registration")
    s.add_argument("--reconcile", action="store_true",
                   help="operator override: record dispatch(es) whose "
                        "liveness cannot be verified here (foreign host, "
                        "stale lock) as interrupted before dispatching")
    s.add_argument("--timeout", type=int, default=3600)
    s.set_defaults(func=cmd_dispatch)

    s = sub.add_parser("score"); s.add_argument("--file", required=True)
    s.set_defaults(func=cmd_score)

    s = sub.add_parser("receipt"); s.add_argument("evidence")
    s.add_argument("--claim", action="append", required=True)
    s.add_argument("--scope", required=True)
    s.add_argument("--instrument")
    s.add_argument("--rung", type=int, default=None,
                   help="ladder rung this receipt grounds")
    s.add_argument("--validity", action="append", default=None,
                   help="condition under which the claims hold (repeatable)")
    s.add_argument("--revalidate", action="append", default=None,
                   help="what would warrant re-doing this work (repeatable)")
    s.add_argument("--design", default=None,
                   help="committed design version the work was performed "
                        "under (default: the active locked prereg)")
    s.add_argument("--execution-ref", dest="execution_ref", default=None,
                   help="ledger execution that produced this evidence "
                        "(direct_execution:<id> or external_execution:<id>)")
    s.set_defaults(func=cmd_receipt)

    s = sub.add_parser("record-external",
                       help="record an execution that happened outside this "
                            "process (your own pytest/CI run) as ledger work")
    s.add_argument("--command", required=True,
                   help="full command line (shlex-parsed: quoted values "
                        "preserved), e.g. --command \"pytest -q -k 'x y'\"")
    s.add_argument("--actor", required=True,
                   help="who ran it (e.g. developer, ci:github-actions)")
    s.add_argument("--exit", type=int, required=True,
                   help="exit code as observed — a failure is recorded as "
                        "an attempt, never a completion")
    s.add_argument("--rung", type=int, default=None)
    s.add_argument("--execution-provenance", dest="execution_provenance",
                   default="actor_reported",
                   choices=["directly_observed", "tool_attested",
                            "actor_reported"],
                   help="how the recorded facts are known (default "
                        "actor_reported: preserving what was supplied is "
                        "not the same as having observed it)")
    s.add_argument("--design", default=None,
                   help="committed design version (preregistration:<id>) "
                        "the work was performed under")
    s.add_argument("--wall-seconds", type=float, default=None, dest="wall_seconds")
    s.add_argument("--note", default=None)
    s.set_defaults(func=cmd_record_external)

    s = sub.add_parser("run")
    s.add_argument("argv", nargs="+",
                   help="exact argv to execute (recorded with provenance)")
    s.add_argument("--actor", default=None)
    s.add_argument("--rung", type=int, default=None,
                   help="ladder rung this execution satisfies")
    s.add_argument("--design", default=None,
                   help="committed design version (default: active locked prereg)")
    s.add_argument("--timeout", type=int, default=3600)
    s.set_defaults(func=cmd_run)
    s = sub.add_parser("verify"); s.set_defaults(func=cmd_verify)
    s = sub.add_parser(
        "budget",
        help="resource ceilings: pre-register, charge, amend, review")
    s.add_argument("action", choices=["set", "estimate", "amend",
                                      "charge", "status"])
    s.add_argument("resource", nargs="?",
                   help="stable resource name (e.g. subagents, usd, "
                        "wall_hours, challenge_rounds)")
    s.add_argument("value", type=float, nargs="?",
                   help="ceiling / estimate / amount / new ceiling")
    s.add_argument("--note",
                   help="what consumed it (charge) or why this number (set/"
                        "estimate/amend); required for charges")
    s.add_argument("--reason",
                   help="required reason when amending a pre-registered "
                        "ceiling")
    s.add_argument("--authorized-by", default=None, dest="authorized_by",
                   help="who authorizes the ceiling increase (human or "
                        "controlling orchestrator). WITHOUT this flag the "
                        "amendment is recorded as a PROPOSAL that does not "
                        "change the enforced ceiling — a reason is intent, "
                        "not authority")
    s.set_defaults(func=cmd_budget)
    s = sub.add_parser("verify-binding",
                       help="verify a challenge binding's sha256 against "
                            "the ledger-stored design (the canonicalization "
                            "is published in the output)")
    s.add_argument("prereg_id", type=int,
                   help="pre-registration id (the <n> in preregistration:<n>)")
    s.add_argument("sha256",
                   help="the digest a verdict or artifact cites")
    s.set_defaults(func=cmd_verify_binding)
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
    s = sub.add_parser("export-lc",
                       help="export investigation into a Learning Contract store")
    s.add_argument("--dest", default=None,
                   help="output directory (default: ./learning_contract/)")
    s.add_argument("--include-bundle", action="append", dest="include_bundle",
                   help="path to another investigation's LC store to include "
                        "(resolves cross-investigation claim refs; repeatable)")
    s.add_argument("--no-auto-discover", action="store_true", dest="no_auto_discover",
                   help="disable automatic discovery of referenced bundles from the registry")
    s.add_argument("--scan-dir", action="append", dest="export_scan_dir",
                   help="directory to scan for prior knowledge (repeatable; "
                        "used for auto-discovery)")
    s.set_defaults(func=cmd_export_lc)
    s = sub.add_parser("share")
    s.add_argument("--publish-gist", action="store_true", dest="publish_gist",
                   help="upload the bundle as a GitHub gist (default: local "
                        "artifacts only — nothing leaves the machine)")
    s.add_argument("--public", action="store_true",
                   help="with --publish-gist: create a public gist (default: secret)")
    s.add_argument("--no-inline", action="store_true",
                   help="skip the self-contained HTML generation")
    s.set_defaults(func=cmd_share)

    s = sub.add_parser("brief-verify",
                       help="verify a brief's pinned facts against primary "
                            "sources before freezing (arxiv id/title, repo "
                            "pins, license, core-file import closure, "
                            "path-aware upstream absence)")
    s.add_argument("brief", help="brief JSON file with pinned facts")
    s.set_defaults(func=cmd_brief_verify)

    s = sub.add_parser("observe",
                       help="record an explicit measurement with scope")
    s.add_argument("value", help="the measured value (number or JSON)")
    s.add_argument("--property", required=True,
                   help="what was measured (e.g. sequential_coverage)")
    s.add_argument("--conditions", required=True,
                   help="conditions under which the measurement was taken")
    s.add_argument("--instrument", required=True,
                   help="what tool/method produced the measurement")
    s.add_argument("--provenance", default="directly_observed",
                   choices=["directly_observed", "tool_attested", "actor_reported"])
    s.add_argument("--scope", default=None,
                   help="what this measurement actually establishes")
    s.add_argument("--intervention-ref", dest="intervention_ref", default=None,
                   help="the execution that produced it (direct_execution:N)")
    s.add_argument("--decision-ref", dest="decision_ref", action="append",
                   default=None,
                   help="recorded decision this measurement speaks to "
                        "(close:<id>; repeatable) — the structured link "
                        "that attributes a post-adoption observation to "
                        "the adoption it measures")
    s.add_argument("--supersedes", type=int, default=None,
                   help="ENTRY_ID of the mis-captured observation this "
                        "corrects; the original is preserved with a "
                        "superseded_by link and claims citing it are "
                        "surfaced for reassessment")
    s.set_defaults(func=cmd_observe)

    s = sub.add_parser("void",
                       help="mark an observation unusable without a "
                            "replacement (audited; original preserved)")
    s.add_argument("entry", type=int,
                   help="ENTRY_ID of the observation to void")
    s.add_argument("--reason", required=True,
                   help="why the observation is unusable")
    s.set_defaults(func=cmd_void)

    s = sub.add_parser("claim",
                       help="record a scoped knowledge claim")
    s.add_argument("statement", help="the finding")
    s.add_argument("--type", required=True,
                   choices=["raw_observation", "scoped_finding", "mechanism",
                            "general_principle", "applicability_condition",
                            "hard_negative", "suggested_intervention"])
    s.add_argument("--sources", action="append",
                   help="supporting evidence refs (repeatable)")
    s.add_argument("--scope", default=None,
                   help="what the supporting evidence establishes")
    s.add_argument("--claim-scope", dest="claim_scope", default=None,
                   help="what the finding asserts (may be broader)")
    s.add_argument("--applicability", default=None)
    s.add_argument("--exclusions", default=None)
    s.add_argument("--category", default=None,
                   choices=["empirical", "explanatory", "methodological",
                            "normative", "intervention", "economic"])
    s.add_argument("--authority-class", dest="authority_class", default=None)
    s.add_argument("--authority-ref", dest="authority_ref", default=None)
    s.add_argument("--supersedes", default=None,
                   help="entry ID of the local claim this supersedes, or a "
                        "stable LC claim id (lc_kc_...) from another "
                        "investigation")
    s.set_defaults(func=cmd_claim)

    s = sub.add_parser("reconcile-claims",
                       help="reconcile duplicate claim captures")
    s.set_defaults(func=cmd_reconcile_claims)

    s = sub.add_parser("apply",
                       help="record which prior finding influenced a decision")
    s.add_argument("--claim", required=True,
                   help="ENTRY_ID or ENTRY_ID:VERSION of the claim")
    s.add_argument("--decision", required=True,
                   help="decision ID this influenced")
    s.add_argument("--applicability", required=True,
                   choices=["applicable", "inapplicable", "uncertain"])
    s.add_argument("--rationale", required=True)
    s.add_argument("--influenced", required=True,
                   help="how the claim influenced the decision")
    s.add_argument("--revalidation", required=True,
                   help="what would warrant re-assessing applicability")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("decide-apply",
                       help="record an explicit decision for knowledge application")
    s.add_argument("label", help="short description of the decision")
    s.set_defaults(func=lambda args: (
        _print_json(K.record_decision(args.label)) or 0
    ))

    s = sub.add_parser("ledger"); s.set_defaults(func=cmd_ledger)

    s = sub.add_parser("registry",
                       help="build or query the local knowledge registry")
    s.add_argument("--scan-dir", action="append", dest="scan_dir",
                   help="directory to scan for LC stores (repeatable)")
    s.add_argument("--query", default=None,
                   help="find investigations relevant to this question")
    s.add_argument("--output", default=None,
                   help="write registry to this file")
    s.set_defaults(func=cmd_registry)
    s = sub.add_parser("episodes",
                       help="export the learning record (episodes + "
                            "eligibility counts)")
    s.add_argument("--jsonl", default=None,
                   help="write one episode per line to this path instead of "
                        "printing the full JSON export")
    s.set_defaults(func=cmd_episodes)
    s = sub.add_parser("context")
    s.add_argument("--format", choices=["json", "yaml", "markdown"],
                   default="json")
    s.add_argument("--out", default=None,
                   help="atomically write the generated context")
    s.add_argument("--force", action="store_true",
                   help="replace an existing --out file")
    s.add_argument("--ref", default=None,
                   help="resolve one stable reference through the safe allowlist")
    s.add_argument("--with-knowledge", action="store_true", dest="with_knowledge",
                   help="include relevant prior claims from the local registry")
    s.add_argument("--scan-dir", action="append", dest="context_scan_dir",
                   help="directory to scan for prior knowledge (repeatable; "
                        "used with --with-knowledge)")
    s.set_defaults(func=cmd_context)
    s = sub.add_parser("resume"); s.set_defaults(func=cmd_resume)
    s = sub.add_parser("close"); s.add_argument("--outcome", required=True)
    s.add_argument("--rationale", default=None,
                   help="why this outcome (recorded with the close)")
    s.add_argument("--limitations", default=None,
                   help="caveats and unresolved questions")
    s.add_argument("--evidence-refs", nargs="+", default=None,
                   dest="evidence_refs", metavar="REF",
                   help="records this conclusion rests on, cited explicitly "
                        "(observation:N receipt:N evidence:N). Existence is "
                        "not sufficiency: the close's evidence basis "
                        "reports cited vs merely-active records; citing an "
                        "inactive record refuses")
    s.set_defaults(func=cmd_close)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
