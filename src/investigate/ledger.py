"""Sqlite investigation ledger — the spine of an expdesign investigation.

Every investigation lives in a `.expdesign/` directory containing `ledger.db`.
State is append-mostly: hands and ledger entries are records of what happened;
the pre-registration is the one document whose lifecycle (draft -> locked) is
gated, because dispatch refuses to run against an unlocked pre-registration.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS gather(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref TEXT NOT NULL,
  note TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prereg(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc TEXT NOT NULL, status TEXT NOT NULL,
  created_at TEXT NOT NULL, locked_at TEXT);
CREATE TABLE IF NOT EXISTS challenges(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS arms(
  name TEXT PRIMARY KEY, path TEXT NOT NULL, kind TEXT NOT NULL, pinned TEXT,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions(
  id TEXT PRIMARY KEY, label TEXT NOT NULL, status TEXT NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hands(
  id INTEGER PRIMARY KEY AUTOINCREMENT, decision TEXT NOT NULL, arm TEXT NOT NULL,
  prompt TEXT NOT NULL, raw TEXT, parsed TEXT, wall_seconds REAL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entries(
  id INTEGER PRIMARY KEY AUTOINCREMENT, decision TEXT, arm TEXT, kind TEXT NOT NULL,
  value REAL, notes TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gate(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, source TEXT,
  resolved INTEGER NOT NULL DEFAULT 0, resolution_note TEXT,
  created_at TEXT NOT NULL, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS episodes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  investigation_id TEXT, doc TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS episodes_kind_idx ON episodes(kind);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, phase TEXT NOT NULL,
  investigation_id TEXT, ref TEXT, started_at TEXT NOT NULL,
  ended_at TEXT NOT NULL, wall_seconds REAL, status TEXT NOT NULL,
  actor TEXT);
CREATE INDEX IF NOT EXISTS events_phase_idx ON events(phase);
CREATE TABLE IF NOT EXISTS claim_identity(
  capture_identity TEXT PRIMARY KEY,
  entry_id INTEGER NOT NULL);
"""

ROOT_DIRNAME = ".investigate"


# The canonicalization the design digest hashes — published so out-of-band
# verification never needs to reverse-engineer it (the W#3 challenge arc's
# reviewers had to). Do not change: every recorded binding and every
# historical verdict depends on this exact recipe.
DESIGN_DIGEST_RECIPE = (
    "sha256 over the UTF-8 encoding of the LEDGER-STORED pre-registration "
    "document serialized as compact JSON: json.dumps(doc, ensure_ascii=False,"
    " sort_keys=True, separators=(',', ':')). Server-injected bookkeeping "
    "keys (_provenance, _amendment_note) are INCLUDED — they are part of the "
    "stored document the binding was computed over. The on-disk authoring "
    "file is NOT the hashed object; verify against the ledger copy "
    "(preregistration:<id>).")


def canonical_design_json(doc) -> str:
    """The exact serialization DESIGN_DIGEST_RECIPE names — the one shared
    canonicalization every digest computation and verification uses."""
    return json.dumps(doc, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def find_root(start: Optional[Path] = None) -> Path:
    """Walk up from `start` (default cwd) to find a .expdesign directory."""
    p = (start or Path.cwd()).resolve()
    while True:
        cand = p / ROOT_DIRNAME
        if cand.is_dir():
            return cand
        if p.parent == p:
            raise SystemExit("not inside an investigation: no .investigate/ found (run `expdesign init`)")
        p = p.parent


class Ledger:
    def __init__(self, root: Path):
        self.root = root
        self.db = sqlite3.connect(root / "ledger.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        """Release the SQLite handle (safe to call more than once)."""
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    # -- identity -------------------------------------------------------
    SCHEMA_VERSION = "2"

    def schema_version(self) -> Optional[str]:
        return self.meta("schema_version")

    def assign_investigation_id(self) -> str:
        """Stamp (or read) the stable opaque investigation identity.

        The id is bound to this one ledger at creation, never derived from
        the path or the question: a moved or renamed root keeps its id, two
        investigations with identical questions keep different ids. Old
        ledgers pre-dating stable ids adopt one on first write-path use
        (documented migration; reads stay read-only).
        """
        current = self.meta("investigation_id")
        if current:
            return current
        new_id = "inv_" + uuid.uuid4().hex[:20]
        self.set_meta("investigation_id", new_id)
        if not self.meta("schema_version"):
            self.set_meta("schema_version", self.SCHEMA_VERSION)
        return new_id

    def investigation_id(self) -> Optional[str]:
        return self.meta("investigation_id")

    # -- episodes (learning record; append-only, never updated) ---------
    def episode_add(self, kind: str, investigation_id: Optional[str],
                    doc: dict) -> int:
        cur = self.db.execute(
            "INSERT INTO episodes(kind,investigation_id,doc,created_at)"
            " VALUES(?,?,?,?)",
            (kind, investigation_id,
             json.dumps(doc, ensure_ascii=False, sort_keys=True), utc_now()))
        self.db.commit()
        return cur.lastrowid

    def episodes(self, kind: Optional[str] = None) -> list[dict]:
        sql = "SELECT * FROM episodes"
        args: tuple = ()
        if kind:
            sql += " WHERE kind=?"
            args = (kind,)
        sql += " ORDER BY id"
        rows = self.db.execute(sql, args).fetchall()
        out = []
        for r in rows:
            try:
                doc = json.loads(r["doc"])
            except json.JSONDecodeError:
                doc = None
            out.append({"id": r["id"], "kind": r["kind"],
                        "investigation_id": r["investigation_id"],
                        "created_at": r["created_at"], "doc": doc})
        return out

    # -- lifecycle timing events ----------------------------------------
    def event_add(self, phase: str, investigation_id: Optional[str],
                  ref: Optional[str], started_at: str, ended_at: str,
                  wall_seconds: Optional[float], status: str,
                  actor: Optional[str]) -> int:
        cur = self.db.execute(
            "INSERT INTO events(phase,investigation_id,ref,started_at,"
            "ended_at,wall_seconds,status,actor) VALUES(?,?,?,?,?,?,?,?)",
            (phase, investigation_id, ref, started_at, ended_at,
             wall_seconds, status, actor))
        self.db.commit()
        return cur.lastrowid

    def events(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events ORDER BY id")]

    # -- meta -----------------------------------------------------------
    def set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    def meta(self, key: str) -> Optional[str]:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    # -- gather ---------------------------------------------------------
    def gate_add(self, text: str, source: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO gate(text,source,created_at) VALUES(?,?,?)",
            (text, source, utc_now()))
        self.db.commit()
        return cur.lastrowid

    def gate_resolve(self, gid: int, note: str = "") -> bool:
        cur = self.db.execute(
            "UPDATE gate SET resolved=1, resolution_note=?, resolved_at=?"
            " WHERE id=?",
            (note, utc_now(), gid))
        self.db.commit()
        return cur.rowcount > 0

    def gate_all(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT id, text, source, resolved, resolution_note, created_at,"
            " resolved_at FROM gate ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def gate_open(self) -> list[dict]:
        return [g for g in self.gate_all() if not g["resolved"]]

    def gather_add(self, kind: str, ref: str, note: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO gather(kind,ref,note,created_at) VALUES(?,?,?,?)",
            (kind, ref, note, utc_now()))
        self.db.commit()
        return cur.lastrowid

    def gather_all(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM gather ORDER BY id")]

    # -- prereg ---------------------------------------------------------
    def prereg_submit(self, doc: dict) -> int:
        cur = self.db.execute(
            "INSERT INTO prereg(doc,status,created_at) VALUES(?,?,?)",
            (json.dumps(doc, indent=1, sort_keys=True), "draft", utc_now()))
        self.db.commit()
        return cur.lastrowid

    def preregs(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM prereg ORDER BY id")]

    def prereg_latest(self) -> Optional[dict]:
        rows = self.preregs()
        return rows[-1] if rows else None

    def prereg_get(self, prereg_id: int) -> Optional[dict]:
        row = self.db.execute(
            "SELECT * FROM prereg WHERE id=?", (prereg_id,)).fetchone()
        return dict(row) if row else None

    def prereg_lock(self, prereg_id: int) -> None:
        self.db.execute(
            "UPDATE prereg SET status='locked', locked_at=? WHERE id=?",
            (utc_now(), prereg_id))
        self.db.commit()

    def challenge_submit(self, doc: dict) -> int:
        cur = self.db.execute(
            "INSERT INTO challenges(doc,created_at) VALUES(?,?)",
            (json.dumps(doc, indent=1, sort_keys=True), utc_now()))
        self.db.commit()
        return cur.lastrowid

    def challenges(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM challenges ORDER BY id")]

    def challenge_latest(self) -> Optional[dict]:
        rows = self.challenges()
        return rows[-1] if rows else None

    def challenge_get(self, challenge_id: int) -> Optional[dict]:
        row = self.db.execute(
            "SELECT * FROM challenges WHERE id=?", (challenge_id,)).fetchone()
        return dict(row) if row else None

    # -- arms -----------------------------------------------------------
    def arm_add(self, name: str, path: str, kind: str, pinned: str = "") -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO arms(name,path,kind,pinned,created_at) "
            "VALUES(?,?,?,?,?)", (name, path, kind, pinned, utc_now()))
        self.db.commit()

    def arms(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM arms ORDER BY name")]

    # -- decisions / hands / entries ------------------------------------
    def decision_add(self, label: str) -> str:
        did = "d_" + uuid.uuid4().hex[:12]
        self.db.execute(
            "INSERT INTO decisions(id,label,status,created_at) VALUES(?,?,?,?)",
            (did, label, "open", utc_now()))
        self.db.commit()
        return did

    def orphan_decisions(self, arm: Optional[str] = None) -> list[dict]:
        """Decisions carrying a dispatch_started marker but no hand record
        — the durable signature of a dispatch whose outcome is not yet
        recorded. Liveness is NOT decided here: a marker without a hand is
        also the state of a dispatch currently running, so callers must
        check the lock (pid/hostname in the marker notes) before
        reconciling. Decisions already resolved by a hand_failure entry
        are terminal, not orphans."""
        sql = ("SELECT DISTINCT d.id, d.label, d.status, d.created_at, e.arm, "
               "e.notes AS marker_notes, e.id AS marker_entry "
               "FROM decisions d JOIN entries e ON e.decision = d.id "
               "WHERE e.kind = 'dispatch_started' AND d.id NOT IN "
               "(SELECT decision FROM hands) AND d.id NOT IN "
               "(SELECT decision FROM entries WHERE kind = 'hand_failure')")
        params: tuple = ()
        if arm is not None:
            sql += " AND e.arm = ?"
            params = (arm,)
        sql += " ORDER BY d.created_at"
        return [dict(r) for r in self.db.execute(sql, params)]

    def hands_since(self, since_ts: str, arm: Optional[str] = None) -> list[dict]:
        """Hands created after a timestamp — prereg binding is derived by
        time (hands carry no prereg column), which keeps recovery a pure
        derivation over existing tables."""
        sql = "SELECT * FROM hands WHERE created_at >= ?"
        params: list = [since_ts]
        if arm is not None:
            sql += " AND arm = ?"
            params.append(arm)
        sql += " ORDER BY id"
        return [dict(r) for r in self.db.execute(sql, params)]

    def decision_failure(self, decision: str) -> Optional[dict]:
        """The terminal hand_failure entry for a decision, if any. A hand
        whose decision carries this entry did not complete: it timed out,
        errored, or produced an unparseable hand, and re-dispatching it is
        ordinary recovery, not an idempotence violation."""
        row = self.db.execute(
            "SELECT * FROM entries WHERE kind='hand_failure' AND decision=? "
            "ORDER BY id DESC LIMIT 1", (decision,)).fetchone()
        return dict(row) if row else None

    def hand_record(self, decision: str, arm: str, prompt: str, raw: str,
                    parsed: dict, wall_seconds: float) -> int:
        cur = self.db.execute(
            "INSERT INTO hands(decision,arm,prompt,raw,parsed,wall_seconds,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (decision, arm, prompt, raw, json.dumps(parsed, indent=1),
             wall_seconds, utc_now()))
        self.db.commit()
        return cur.lastrowid

    def entry_add(self, kind: str, value: float, decision: str = "",
                  arm: str = "", notes: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (decision or "", arm or "", kind, value, notes, utc_now()))
        self.db.commit()
        return cur.lastrowid

    def entries(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM entries ORDER BY id")]

    def entry_get(self, entry_id: int) -> Optional[dict]:
        row = self.db.execute(
            "SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
        return dict(row) if row else None

    def close_add(self, data: dict) -> int:
        """Append a close and supersede active closes for the same pre-reg."""
        prereg_ref = data.get("prereg_ref")
        with self.db:
            rows = self.db.execute(
                "SELECT id, notes FROM entries WHERE kind='close' ORDER BY id"
            ).fetchall()
            pending = []
            for row in rows:
                try:
                    prior = json.loads(row["notes"] or "{}")
                except json.JSONDecodeError:
                    continue
                if prior.get("superseded_by"):
                    continue
                if prior.get("prereg_ref") not in (None, prereg_ref):
                    continue
                pending.append((row["id"], prior))
            cur = self.db.execute(
                "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("", "", "close", 0.0, json.dumps(data), utc_now()))
            close_id = cur.lastrowid
            for prior_id, prior in pending:
                prior["superseded_by"] = f"close:{close_id}"
                self.db.execute(
                    "UPDATE entries SET notes=? WHERE id=?",
                    (json.dumps(prior), prior_id))
        return close_id

    def revise_apply(self, close_data: dict,
                     presentation: dict, entry_notes: str) -> int:
        """Apply a revision atomically: close + presentation meta + entry.

        All three mutations commit in a single transaction; any failure rolls
        back so a revision can never leave a revised decision without its
        corresponding presentation (or vice versa).
        """
        presentation_json = json.dumps(presentation, ensure_ascii=False)
        try:
            self.db.execute("BEGIN IMMEDIATE")
            rows = self.db.execute(
                "SELECT id, notes FROM entries WHERE kind='close' ORDER BY id"
            ).fetchall()
            pending = []
            for row in rows:
                try:
                    prior = json.loads(row["notes"] or "{}")
                except json.JSONDecodeError:
                    continue
                if prior.get("superseded_by"):
                    continue
                if prior.get("prereg_ref") not in (None, close_data.get("prereg_ref")):
                    continue
                pending.append((row["id"], prior))
            cur = self.db.execute(
                "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("", "", "close", 0.0, json.dumps(close_data), utc_now()))
            close_id = cur.lastrowid
            for prior_id, prior in pending:
                prior["superseded_by"] = f"close:{close_id}"
                self.db.execute(
                    "UPDATE entries SET notes=? WHERE id=?",
                    (json.dumps(prior), prior_id))
            self.db.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("presentation",
                 json.dumps({**presentation, "_close_ref": f"close:{close_id}"},
                            ensure_ascii=False)))
            self.db.execute(
                "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
                " VALUES(?,?,?,?,?,?)",
                ("", "", "presentation", 0.0, entry_notes, utc_now()))
            self.db.commit()
            return close_id
        except Exception:
            self.db.rollback()
            raise
