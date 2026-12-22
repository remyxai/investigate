"""Dispatch recovery regression tests (PR #15 integration, post-refactor).

Covers the correctness blockers from review:
- live vs interrupted dispatches are distinguished by pid/hostname liveness;
  concurrent invocation must NOT reconcile live work or duplicate execution
- failed / timed-out / unparseable hands are ATTEMPTS, not completions, and
  ordinary re-dispatch is the recovery path (no --force)
- completed hands still refuse re-dispatch without --force
- interrupted-then-resumed ledgers end structurally equal to uninterrupted
  ones, with the interruption visible as history
"""
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from investigate import core as K
from investigate.ledger import Ledger


def lock_is_held(root, arm) -> bool:
    """Return True if the flock on the dispatch lock file is currently held.

    Uses a non-blocking exclusive attempt: success means no holder; failure
    (BlockingIOError) means a live process holds the flock.  The file must
    already exist — if it does not, no flock can be held.
    """
    path = K.dispatch_lock_path(root, arm)
    if not path.exists():
        return False
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg  # noqa: E402


def run(*argv, cwd):
    return subprocess.run(
        [sys.executable, "-m", "investigate.cli", *argv],
        cwd=str(cwd), capture_output=True, text=True,
    )


def ready_investigation(tmp_path):
    init_with_prereg(tmp_path, lock=True)
    led = Ledger(tmp_path / ".investigate")
    led.arm_add("main", str(tmp_path / "arm"), "dir")
    (tmp_path / "arm").mkdir(exist_ok=True)
    led.db.commit()
    return led


def orphan_marker(led, arm="main", pid=None, hostname=None):
    """Write a dispatch_started marker the way cmd_dispatch does."""
    did = led.decision_add(f"hand-{time.time()}")
    led.entry_add("dispatch_started", 0.0, decision=did, arm=arm,
                  notes=json.dumps({
                      "pid": pid if pid is not None else os.getpid(),
                      "hostname": hostname or os.uname().nodename,
                      "arm": arm, "started_at": "2026-01-01T00:00:00Z",
                      "note": "hand spawning; outcome pending"}))
    return did


class TestLiveness:
    def test_own_pid_is_live(self):
        marker = json.dumps({"pid": os.getpid(),
                             "hostname": os.uname().nodename})
        assert K.dispatch_liveness(marker) == "live"

    def test_dead_pid_is_dead(self):
        # spawn and reap a real process so the pid is genuinely gone
        p = subprocess.Popen(["true"])
        p.wait()
        marker = json.dumps({"pid": p.pid, "hostname": os.uname().nodename})
        assert K.dispatch_liveness(marker) == "dead"

    def test_foreign_host_is_foreign(self):
        marker = json.dumps({"pid": os.getpid(), "hostname": "other-host"})
        assert K.dispatch_liveness(marker) == "foreign"

    def test_legacy_marker_without_pid_is_dead(self):
        assert K.dispatch_liveness("prose note from the old format") == "dead"

    def test_recycled_pid_with_mismatched_start_ticks_is_dead(self):
        # our own pid, but stamped with a start time no live process has:
        # a recycled pid must not masquerade as live
        marker = json.dumps({"pid": os.getpid(),
                             "hostname": os.uname().nodename,
                             "start_ticks": 1})
        assert K.dispatch_liveness(marker) == "dead"

    def test_matching_start_ticks_is_live(self):
        ticks = K._process_start_ticks(os.getpid())
        marker = json.dumps({"pid": os.getpid(),
                             "hostname": os.uname().nodename,
                             "start_ticks": ticks})
        assert K.dispatch_liveness(marker) == "live"


class TestAtomicReservation:
    def test_lock_is_exclusive(self, tmp_path):
        ready_investigation(tmp_path)
        root = tmp_path / ".investigate"
        assert K.acquire_dispatch_lock(root, "main") is None
        holder = K.acquire_dispatch_lock(root, "main")
        assert holder is not None and holder.get("pid") == os.getpid()
        K.release_dispatch_lock(root, "main")
        assert K.acquire_dispatch_lock(root, "main") is None
        K.release_dispatch_lock(root, "main")

    def test_genuinely_concurrent_dispatch_spawns_once(self, tmp_path):
        """Two dispatches started SIMULTANEOUSLY: exactly one reserves the
        arm and spawns; the loser is refused before creating any decision
        or marker (the reservation is atomic, not check-then-act)."""
        ready_investigation(tmp_path)
        env = dict(os.environ)
        env["EXPDESIGN_AGENT_CMD"] = "sleep 3"
        procs = [
            subprocess.Popen(
                [sys.executable, "-m", "investigate.cli", "dispatch",
                 "--arm", "main"],
                cwd=str(tmp_path), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(2)
        ]
        outs = [p.communicate() for p in procs]
        rcs = [p.returncode for p in procs]
        led = Ledger(tmp_path / ".investigate")
        spawned = [i for i, rc in enumerate(rcs) if rc != 3]
        assert len(spawned) == 1, (rcs, [o[1] for o in outs])
        refused = [outs[i][1] for i in range(2) if i not in spawned]
        assert any("reserved" in e or "IN FLIGHT" in e for e in refused)
        # the loser never registered: one decision, one marker, one attempt
        markers = [e for e in led.entries()
                   if e["kind"] == "dispatch_started"]
        assert len(markers) == 1
        # cleanup: the spawned dispatcher exits after its agent, releasing
        # the flock (file remains on disk — that is correct).
        deadline = time.time() + 15
        while lock_is_held(tmp_path / ".investigate", "main") \
                and time.time() < deadline:
            time.sleep(0.5)
        assert not lock_is_held(tmp_path / ".investigate", "main")

    def test_reconcile_override_never_reconciles_live(self, tmp_path):
        led = ready_investigation(tmp_path)
        orphan_marker(led, pid=os.getpid())  # OUR pid: genuinely live
        out = K.reconcile_orphans(led, force=True)
        assert out["reconciled"] == []
        assert len(out["live"]) == 1

    def test_reconcile_flag_does_not_bypass_live_cli(self, tmp_path):
        led = ready_investigation(tmp_path)
        orphan_marker(led, pid=os.getpid())
        r = run("dispatch", "--arm", "main", "--reconcile", cwd=tmp_path)
        assert r.returncode == 3
        # the live dispatch was not reconciled despite the override
        orphan_id = led.orphan_decisions()[0]["id"]
        assert led.decision_failure(orphan_id) is None

    def test_lock_takeover_on_dead_holder(self, tmp_path):
        ready_investigation(tmp_path)
        root = tmp_path / ".investigate"
        p = subprocess.Popen(["true"])
        p.wait()
        (root / "locks").mkdir(exist_ok=True)
        (root / "locks" / "dispatch-main.lock").write_text(json.dumps(
            {"pid": p.pid, "hostname": os.uname().nodename,
             "arm": "main", "started_at": "2026-01-01T00:00:00Z"}))
        # a dead holder is stolen by the next dispatcher (its ledger
        # signature is reconciled by the orphan path if one exists)
        env = dict(os.environ)
        env["EXPDESIGN_AGENT_CMD"] = "true"
        r = subprocess.run(
            [sys.executable, "-m", "investigate.cli", "dispatch",
             "--arm", "main"],
            cwd=str(tmp_path), env=env, capture_output=True, text=True,
            timeout=60)
        assert r.returncode != 3, r.stderr
        assert not lock_is_held(root, "main"), \
            "flock must be released after dispatch exits"


class TestLegacyHands:
    def test_legacy_unparseable_hand_is_not_completed(self, tmp_path):
        """A pre-failure-recording hand with parse_ok=false must not count
        as completed (no hand_failure entry exists to exclude it)."""
        led = ready_investigation(tmp_path)
        did = led.decision_add("hand-legacy")
        led.hand_record(did, "main", "prompt", "raw",
                        {"parse_ok": False}, 1.0)
        assert K.completed_hands(led, "2000-01-01") == []
        assert len(K.failed_attempts(led, "2000-01-01")) == 1
        # and it does not block ordinary re-dispatch
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode != 3

    def test_legacy_parsed_hand_is_completed(self, tmp_path):
        led = ready_investigation(tmp_path)
        did = led.decision_add("hand-legacy-ok")
        led.hand_record(did, "main", "prompt", "raw",
                        {"parse_ok": True, "phase1": {}, "phase2": {}}, 1.0)
        assert len(K.completed_hands(led, "2000-01-01")) == 1


class TestConcurrentDispatch:
    def test_live_orphan_refused_no_duplicate(self, tmp_path):
        led = ready_investigation(tmp_path)
        orphan_marker(led, pid=os.getpid())  # OUR pid: genuinely live
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode == 3
        assert "IN FLIGHT" in r.stderr
        # the live dispatch was NOT reconciled and no new work spawned
        assert len(led.orphan_decisions()) == 1
        assert led.hands_since("2000-01-01") == []

    def test_live_orphan_not_reconciled_by_reconcile_orphans(self, tmp_path):
        led = ready_investigation(tmp_path)
        orphan_marker(led, pid=os.getpid())
        out = K.reconcile_orphans(led)
        assert out["reconciled"] == []
        assert len(out["live"]) == 1
        assert led.decision_failure(out["live"][0]["id"]) is None

    def test_foreign_orphan_refused_without_override(self, tmp_path):
        led = ready_investigation(tmp_path)
        orphan_marker(led, pid=os.getpid(), hostname="some-other-host")
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode == 3
        assert "another host" in r.stderr

    def test_foreign_orphan_reconciled_with_override(self, tmp_path):
        led = ready_investigation(tmp_path)
        did = orphan_marker(led, pid=os.getpid(), hostname="some-other-host")
        r = run("dispatch", "--arm", "main", "--reconcile", cwd=tmp_path)
        assert r.returncode != 3  # reconciled, then proceeds (spawn may fail
        # in CI without an agent, but the refusal must be gone)
        assert led.decision_failure(did) is not None
        assert "liveness" in led.decision_failure(did)["notes"]

    def test_dead_orphan_reconciled_automatically(self, tmp_path):
        led = ready_investigation(tmp_path)
        p = subprocess.Popen(["true"])
        p.wait()
        did = orphan_marker(led, pid=p.pid)
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert "reconciled interrupted dispatch" in r.stderr
        assert led.decision_failure(did) is not None
        assert "interrupted_dispatch" in led.decision_failure(did)["notes"]


class TestAttemptVsCompletion:
    def _completed_hand(self, led, tmp_path):
        did = led.decision_add("hand-done")
        led.hand_record(did, "main", "prompt", "raw",
                        {"parse_ok": True, "phase1": {}, "phase2": {}}, 1.0)
        return did

    def _failed_hand(self, led, kind):
        did = led.decision_add(f"hand-{kind}")
        led.hand_record(did, "main", "prompt", "raw",
                        {"parse_ok": kind == "timeout"}, 1.0)
        if kind == "timeout":
            notes = "hand x: __AGENT_TIMEOUT__ after 3600s"
        elif kind == "agent_error":
            notes = "hand x: __AGENT_ERROR__ crashed"
        else:
            notes = "hand x: unparseable hand — format miss, not agent failure"
        led.entry_add("hand_failure", 1.0, decision=did, arm="main",
                      notes=notes)
        return did

    def test_completed_hand_blocks_redispatch(self, tmp_path):
        led = ready_investigation(tmp_path)
        self._completed_hand(led, tmp_path)
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode == 3
        assert "completed hand" in r.stderr
        assert "--force" in r.stderr

    def test_timeout_does_not_block_redispatch(self, tmp_path):
        led = ready_investigation(tmp_path)
        self._failed_hand(led, "timeout")
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode != 3
        assert "ordinary recovery" in r.stderr
        assert "completed hand" not in r.stderr

    def test_agent_error_does_not_block_redispatch(self, tmp_path):
        led = ready_investigation(tmp_path)
        self._failed_hand(led, "agent_error")
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode != 3

    def test_unparseable_hand_does_not_block_redispatch(self, tmp_path):
        led = ready_investigation(tmp_path)
        self._failed_hand(led, "unparseable")
        r = run("dispatch", "--arm", "main", cwd=tmp_path)
        assert r.returncode != 3
        assert "ordinary recovery" in r.stderr

    def test_completed_vs_failed_classification(self, tmp_path):
        led = ready_investigation(tmp_path)
        done = self._completed_hand(led, tmp_path)
        failed = self._failed_hand(led, "timeout")
        completed = K.completed_hands(led, "2000-01-01")
        attempts = K.failed_attempts(led, "2000-01-01")
        assert [h["decision"] for h in completed] == [done]
        assert [h["decision"] for h in attempts] == [failed]


class TestResumeEquivalence:
    def test_interrupted_then_resumed_equals_uninterrupted(self, tmp_path):
        """An interrupted-then-recovered ledger ends structurally equal to
        an uninterrupted one: identical entry kinds plus exactly the
        recovery records, zero orphans remaining."""
        def build(interrupt: bool):
            d = tmp_path / ("i" if interrupt else "c")
            d.mkdir()
            led = ready_investigation(d)
            if interrupt:
                p = subprocess.Popen(["true"])
                p.wait()
                orphan_marker(led, pid=p.pid)
                K.reconcile_orphans(led)
            did = led.decision_add("hand-final")
            led.hand_record(did, "main", "prompt", "raw",
                            {"parse_ok": True, "phase1": {}, "phase2": {}},
                            1.0)
            return led

        clean, recovered = build(False), build(True)
        clean_kinds = [e["kind"] for e in clean.entries()]
        rec_kinds = [e["kind"] for e in recovered.entries()]
        extra = [k for k in rec_kinds if k not in clean_kinds]
        assert set(extra) <= {"dispatch_started", "hand_failure"}
        assert len(rec_kinds) - len(clean_kinds) == 2  # marker + reconciliation
        assert recovered.orphan_decisions() == []
        assert clean.orphan_decisions() == []

    def test_resume_surfaces_interrupted_hands_with_liveness(self, tmp_path):
        led = ready_investigation(tmp_path)
        p = subprocess.Popen(["true"])
        p.wait()
        orphan_marker(led, pid=p.pid)
        out = K.resume(root=tmp_path / ".investigate")
        assert len(out["interrupted_hands"]) == 1
        assert out["interrupted_hands"][0]["liveness"] == "dead"


class TestFlockLocking:
    def test_partially_initialized_lock_not_classified_as_dead(self, tmp_path):
        """An empty lock file (crash between file creation and metadata write)
        must not block acquisition: no flock is held, so the next caller
        takes it immediately via flock rather than classifying it as dead."""
        ready_investigation(tmp_path)
        root = tmp_path / ".investigate"
        lock_path = K.dispatch_lock_path(root, "main")
        lock_path.parent.mkdir(exist_ok=True)
        lock_path.write_text("")  # simulate crash-between-create-and-write
        result = K.acquire_dispatch_lock(root, "main")
        assert result is None, "empty lock with no flock held must be acquirable"
        K.release_dispatch_lock(root, "main")

    def test_simultaneous_stale_lock_recovery(self, tmp_path):
        """Two processes racing to take over a stale lock (no flock held)
        produce exactly one winner: the OS flock arbitrates atomically and
        the loser is refused before creating any duplicate work.

        Uses sleep 2 to hold the flock long enough that both processes
        genuinely overlap; without the overlap the second would still be
        blocked by the 'completed hand' guard."""
        ready_investigation(tmp_path)
        p = subprocess.Popen(["true"])
        p.wait()
        root = tmp_path / ".investigate"
        lock_path = K.dispatch_lock_path(root, "main")
        lock_path.parent.mkdir(exist_ok=True)
        lock_path.write_text(json.dumps({
            "pid": p.pid, "hostname": os.uname().nodename,
            "arm": "main", "started_at": "2026-01-01T00:00:00Z"}))
        env = dict(os.environ)
        env["EXPDESIGN_AGENT_CMD"] = "sleep 2"
        procs = [
            subprocess.Popen(
                [sys.executable, "-m", "investigate.cli", "dispatch",
                 "--arm", "main"],
                cwd=str(tmp_path), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(2)
        ]
        outs = [proc.communicate() for proc in procs]
        rcs = [proc.returncode for proc in procs]
        succeeded = [i for i, rc in enumerate(rcs) if rc != 3]
        assert len(succeeded) == 1, \
            f"exactly one recovery must win; got {rcs}: {[o[1] for o in outs]}"

    def test_liveness_nonlinux_platform(self, monkeypatch):
        """/proc is unavailable on non-Linux (os.kill(pid, 0) is the only
        check): a live process on the same host must remain 'live' even
        when start_ticks are stored but cannot be verified."""
        monkeypatch.setattr(K, "_process_start_ticks", lambda pid: None)
        # Marker carries start_ticks=1 (wrong value), but we cannot read
        # /proc to verify it — conservative: do not declare the process dead.
        marker = json.dumps({"pid": os.getpid(),
                              "hostname": os.uname().nodename,
                              "start_ticks": 1})
        assert K.dispatch_liveness(marker) == "live"
