"""REMYX-442 — deterministic claim-capture identity.

Observed live during the W#4 canary (2027-01-01): an identical `investigate
claim` retry stored a SECOND active knowledge_claim (entries 4+5, both v1,
no dedupe marker), inflating apparent support. Required behavior: identical
capture retries return the original claim ID with duplicate_of metadata;
distinct applicability/exclusions/sources stay distinct records (distinct
source provenance is preserved separately — and is NOT a claim of
independent corroboration); historical duplicates reconcile explicitly and
are excluded from active projections without being deleted.
"""
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_context import init_with_prereg, run  # noqa: E402

try:
    from learning_contract.contract import Contract
    HAS_LC = True
except ImportError:
    HAS_LC = False


def _receipt_ref(tmp_path):
    """A claim-source ref that exports resolvably: a receipted execution
    (the same shape the passing LC-export tests use)."""
    init_with_prereg(tmp_path, lock=True)
    r = run("run", "--rung", "0", "--timeout", "5", "echo", "probe",
            cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    exec_id = json.loads(r.stdout)["entry"]
    ev = tmp_path / "results.json"
    ev.write_text(json.dumps({"observations": [{"coverage": 0.9}]}))
    r = run("ingest", str(ev), cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    r = run("receipt", str(ev), "--claim", "coverage measured",
            "--scope", "{}", "--rung", "0", "--design", "preregistration:1",
            "--validity", "v", "--revalidate", "r",
            "--execution-ref", f"direct_execution:{exec_id}",
            cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    import sqlite3
    db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
    rid = db.execute(
        "select id from entries where kind='receipt' order by id"
    ).fetchone()[0]
    db.close()
    return f"receipt:{rid}"


CLAIM = ["--type", "scoped_finding", "--category", "empirical",
         "--applicability", "applies here", "--exclusions", "not there"]


def _claim(tmp_path, statement, sources, extra=()):
    return run("claim", statement, *CLAIM, "--sources", sources, *extra,
               cwd=tmp_path)


def _entries(tmp_path, kind="knowledge_claim"):
    import sqlite3
    db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
    rows = db.execute(
        "select id, notes from entries where kind=? order by id",
        (kind,)).fetchall()
    db.close()
    return [(i, json.loads(n)) for i, n in rows]


def test_identical_retry_returns_original_with_duplicate_of(tmp_path):
    src = _receipt_ref(tmp_path)
    r1 = _claim(tmp_path, "finding one", src)
    assert r1.returncode == 0, r1.stderr
    r2 = _claim(tmp_path, "finding one", src)
    assert r2.returncode == 0, r2.stderr
    j1, j2 = json.loads(r1.stdout), json.loads(r2.stdout)
    assert j1["entry"] == j2["entry"], "retry must return the ORIGINAL id"
    assert j2["idempotent_retry"] is True
    assert j2["duplicate_of"] == j1["entry"]
    entries = _entries(tmp_path)
    assert len(entries) == 1, "identical retry must not add an active claim"


def test_distinct_applicability_preserved_separately(tmp_path):
    src = _receipt_ref(tmp_path)
    a = _claim(tmp_path, "finding", src,
               extra=("--applicability", "context A"))
    b = _claim(tmp_path, "finding", src,
               extra=("--applicability", "context B"))
    assert a.returncode == 0 and b.returncode == 0, (a.stderr, b.stderr)
    ja, jb = json.loads(a.stdout), json.loads(b.stdout)
    assert ja["entry"] != jb["entry"], \
        "different applicability is a different capture, not a duplicate"


def test_distinct_sources_preserved_separately(tmp_path):
    """Distinct source provenance is preserved as separate claims — and
    is not, by itself, independent corroboration (identity deliberately
    includes sources)."""
    init_with_prereg(tmp_path)
    for i in (1, 2):
        run("record-external", "--command", f"c{i}", "--actor", "t",
            "--exit", "0", cwd=tmp_path)
        run("observe", "--property", "p", str(i), "--conditions", "c",
            "--instrument", "i", "--intervention-ref",
            f"external_execution:{i}", cwd=tmp_path)
    a = _claim(tmp_path, "finding", "observation:1")
    b = _claim(tmp_path, "finding", "observation:2")
    assert a.returncode == 0 and b.returncode == 0, (a.stderr, b.stderr)
    assert json.loads(a.stdout)["entry"] != json.loads(b.stdout)["entry"]
    assert len(_entries(tmp_path)) == 2


def test_superseded_identical_recapture_refused_with_guidance(tmp_path):
    src = _receipt_ref(tmp_path)
    a = _claim(tmp_path, "v1 finding", src)
    ja = json.loads(a.stdout)
    b = run("claim", "v1 finding corrected", *CLAIM, "--sources", src,
            "--supersedes", str(ja["entry"]), cwd=tmp_path)
    assert b.returncode == 0, b.stderr
    c = _claim(tmp_path, "v1 finding", src)  # byte-identical to superseded
    assert c.returncode != 0
    assert "not re-activated" in c.stderr


def test_concurrent_identical_captures_yield_one_active(tmp_path):
    src = _receipt_ref(tmp_path)
    results = []

    def capture():
        results.append(_claim(tmp_path, "race finding", src))

    threads = [threading.Thread(target=capture) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    oks = [r for r in results if r.returncode == 0]
    assert len(oks) >= 1
    entries = _entries(tmp_path)
    assert len(entries) == 1, f"concurrent identical captures must land on " \
                              f"ONE claim, got {len(entries)}"
    ids = {json.loads(r.stdout)["entry"] for r in oks}
    assert ids == {entries[0][0]}


def test_reconcile_marks_historical_duplicates_without_deleting(tmp_path):
    """The observed W#4 defect: two byte-identical claims recorded before
    identity existed. Reconcile keeps the first, marks the later
    duplicate_of it — both records preserved, only one active."""
    src = _receipt_ref(tmp_path)
    import sqlite3
    # Record one claim through the CLI (gets identity), then forge a
    # pre-REMYX-442 twin by stripping identity and clearing the table —
    # reproducing the legacy ledger state.
    r = _claim(tmp_path, "legacy dup", src)
    assert r.returncode == 0, r.stderr
    db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
    twin = None
    with db:
        cur = db.execute(
            "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
            " SELECT decision,arm,kind,value,notes,created_at FROM entries"
            " WHERE kind='knowledge_claim'")
        twin = cur.lastrowid
        db.execute("DELETE FROM claim_identity")
        for eid, in db.execute(
                "select id from entries where kind='knowledge_claim'").fetchall():
            notes = json.loads(db.execute(
                "select notes from entries where id=?", (eid,)).fetchone()[0])
            notes.pop("capture_identity", None)
            db.execute("UPDATE entries SET notes=? WHERE id=?",
                       (json.dumps(notes), eid))
    db.close()

    rc = run("reconcile-claims", cwd=tmp_path)
    assert rc.returncode == 0, rc.stderr
    j = json.loads(rc.stdout)
    assert j["reconciled"] == 1 and j["pairs"][0]["kept"] < j["pairs"][0]["duplicate"]

    entries = _entries(tmp_path)
    assert len(entries) == 2, "both records preserved as audit evidence"
    dupes = [e for e in entries if e[1].get("duplicate_of")]
    assert len(dupes) == 1, "exactly the later capture is the duplicate"

    # Idempotent rerun
    rc2 = run("reconcile-claims", cwd=tmp_path)
    assert rc2.returncode == 0 and json.loads(rc2.stdout)["reconciled"] == 0

    # Active surface counts ONE: fresh-session context
    ctx = run("context", cwd=tmp_path)
    assert ctx.returncode == 0, ctx.stderr
    cj = json.loads(ctx.stdout)
    claims = cj.get("knowledge_claims") or cj.get("continuation", {}).get(
        "knowledge_claims")
    assert claims is not None and len(claims) == 1, \
        f"active projection must exclude the duplicate, got {claims}"


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_repeated_export_emits_one_active_claim(tmp_path):
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "exported finding", src)
    _claim(tmp_path, "exported finding", src)  # retry: no new record
    dest = tmp_path / "lc"
    r1 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
             cwd=tmp_path)
    assert r1.returncode == 0, r1.stderr
    store1 = Contract(dest)
    claims1 = list(store1.all("knowledge_claim"))
    assert len(claims1) == 1, "export must not double-count the finding"
    # Re-export stays byte-stable
    before = {p.name: p.read_bytes()
              for p in dest.rglob("*.json") if p.is_file()}
    r2 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
             cwd=tmp_path)
    assert r2.returncode == 0, r2.stderr
    after = {p.name: p.read_bytes()
             for p in dest.rglob("*.json") if p.is_file()}
    assert before == after, "repeated export must be idempotent"


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_reconciled_twin_exports_marked_and_cannot_double_count(tmp_path):
    """The observed W#4 shape: a duplicate exported BEFORE reconciliation.
    Re-export must mark the stale destination copy (lifecycle-only gain,
    supersession-symmetric) — audit evidence preserved, exactly one ACTIVE
    claim in the store."""
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "twinned finding", src)
    import sqlite3
    db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
    with db:
        cur = db.execute(
            "INSERT INTO entries(decision,arm,kind,value,notes,created_at)"
            " SELECT decision,arm,kind,value,notes,created_at FROM entries"
            " WHERE kind='knowledge_claim'")
        db.execute("DELETE FROM claim_identity")
        for eid, in db.execute(
                "select id from entries where kind='knowledge_claim'"
        ).fetchall():
            notes = json.loads(db.execute(
                "select notes from entries where id=?", (eid,)).fetchone()[0])
            notes.pop("capture_identity", None)
            db.execute("UPDATE entries SET notes=? WHERE id=?",
                       (json.dumps(notes), eid))
    db.close()
    dest = tmp_path / "lc"
    r0 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
             cwd=tmp_path)
    assert r0.returncode == 0, r0.stderr
    s0 = Contract(dest)
    assert len(list(s0.all("knowledge_claim"))) == 2, \
        "pre-reconciliation export carries both (the defect's footprint)"

    assert run("reconcile-claims", cwd=tmp_path).returncode == 0
    r1 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
             cwd=tmp_path)
    assert r1.returncode == 0, r1.stderr
    s1 = Contract(dest)
    recs = list(s1.all("knowledge_claim"))
    assert len(recs) == 2, "audit evidence preserved, not deleted"
    active = [r for r in recs
              if not r.get("duplicate_of") and not r.get("superseded_by")]
    marked = [r for r in recs if r.get("duplicate_of")]
    assert len(active) == 1 and len(marked) == 1
    assert marked[0]["duplicate_of"] == active[0]["id"]
