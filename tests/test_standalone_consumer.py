"""REMYX-442 interoperability — the standalone-consumer acceptance test.

F8 (approver, 2027-01-01): "Reconcile historical duplicates, export, and
consult from a standalone fresh consumer with NO access to the source
ledger. Exactly one active finding; historical duplicate remains
inspectable; repeated export and cross-store stale-copy reconciliation
preserve that state."

The consumer here is the learning_contract package reading ONLY the
exported contract directory (copied away from the investigation, so no
ledger is reachable even by accident). The lifecycle policy is owned by
the LC package (active()/is_active) — the registry projects duplicate_of
so both views agree.
"""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_claim_idempotency import _claim, _receipt_ref  # noqa: E402
from test_context import run  # noqa: E402

try:
    from learning_contract.contract import Contract
    HAS_LC = True
    HAS_ACTIVE = hasattr(Contract, "active_claims")
except ImportError:
    HAS_LC = False
    HAS_ACTIVE = False


def _isolate_contract(dest: Path) -> Path:
    """Copy ONLY the contract records where no ledger can be reached."""
    isolated = dest.parent / "isolated_contract"
    if isolated.exists():
        shutil.rmtree(isolated)
    isolated.mkdir()
    for p in dest.iterdir():
        if p.suffix == ".jsonl":
            shutil.copy(p, isolated / p.name)
    assert not any(isolated.rglob("ledger.db")), "ledger leaked into isolation"
    return isolated


def _forge_legacy_twin(tmp_path: Path) -> None:
    """Reproduce the pre-REMYX-442 ledger state (the W#4 defect shape)."""
    import sqlite3
    db = sqlite3.connect(tmp_path / ".investigate" / "ledger.db")
    with db:
        db.execute(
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


def _active_ids(consumer):
    """One active view: the package's own policy when available, else the
    record-level fallback (same semantics) so the marker itself is always
    asserted, independent of the installed LC version.

    (No type annotation: Contract is undefined when learning-contract is
    not installed, and annotations evaluate at collection time.)"""
    if hasattr(consumer, "active_claims"):
        return {c["id"] for c in consumer.active_claims()}
    return {c["id"] for c in consumer.all("knowledge_claim")
            if not (c.get("superseded_by") or c.get("duplicate_of"))}


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_standalone_consumer_sees_one_active_finding(tmp_path):
    """The F8 acceptance: reconciled duplicates, exported, read by a
    consumer that has no path to the originating ledger."""
    src = _receipt_ref(tmp_path)
    r = _claim(tmp_path, "portable finding", src)
    assert r.returncode == 0, r.stderr
    _forge_legacy_twin(tmp_path)

    dest = tmp_path / "lc"
    r0 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
             cwd=tmp_path)
    assert r0.returncode == 0, r0.stderr
    pre = Contract(dest)
    assert len(list(pre.all("knowledge_claim"))) == 2, \
        "pre-reconciliation export carries both (the defect footprint)"

    assert run("reconcile-claims", cwd=tmp_path).returncode == 0
    r1 = run("export-lc", "--dest", str(dest), "--no-auto-discover",
             cwd=tmp_path)
    assert r1.returncode == 0, r1.stderr

    isolated = _isolate_contract(dest)
    consumer = Contract(isolated)
    records = list(consumer.all("knowledge_claim"))
    assert len(records) == 2, "audit trail: both records remain in the contract"
    marked = [c for c in records if c.get("duplicate_of")]
    assert len(marked) == 1, "exactly one record carries duplicate_of"

    active = _active_ids(consumer)
    assert len(active) == 1, \
        f"standalone consumer must see exactly ONE active finding, got {active}"
    assert active == {c["id"] for c in records if not c.get("duplicate_of")}
    canonical = active.pop()
    assert consumer.get("knowledge_claim", canonical) is not None
    assert consumer.get("knowledge_claim", marked[0]["id"]) is not None, \
        "the historical duplicate stays inspectable"

    if HAS_ACTIVE:
        assert {c["id"] for c in consumer.active_claims()} == {canonical}, \
            "the LC package's own lifecycle policy agrees"


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_repeated_export_preserves_standalone_state(tmp_path):
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "stable finding", src)
    _forge_legacy_twin(tmp_path)
    assert run("reconcile-claims", cwd=tmp_path).returncode == 0

    dest = tmp_path / "lc"
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0
    snapshot = {p.name: p.read_bytes() for p in dest.rglob("*.jsonl")}
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0
    assert {p.name: p.read_bytes() for p in dest.rglob("*.jsonl")} == snapshot, \
        "repeated export is byte-stable"

    isolated = _isolate_contract(dest)
    consumer = Contract(isolated)
    assert len(_active_ids(consumer)) == 1
    assert len(list(consumer.all("knowledge_claim"))) == 2


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_cross_store_stale_copy_keeps_one_active(tmp_path):
    """A stale destination exported BEFORE reconciliation must not resurrect
    the duplicate when the reconciled store is exported again over it."""
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "cross-store finding", src)
    _forge_legacy_twin(tmp_path)

    dest = tmp_path / "lc"
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0  # stale: both unmarked
    assert run("reconcile-claims", cwd=tmp_path).returncode == 0
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0  # re-export reconciles the dest

    isolated = _isolate_contract(dest)
    consumer = Contract(isolated)
    records = list(consumer.all("knowledge_claim"))
    assert len(records) == 2
    assert len(_active_ids(consumer)) == 1, \
        "stale-copy reconciliation must leave exactly one active finding"


@pytest.mark.skipif(not HAS_ACTIVE,
                    reason="paired learning-contract REMYX-442 interop "
                           "release (active_claims) not installed")
def test_lc_package_policy_is_the_single_source(tmp_path):
    """When the paired LC release is present, its owned policy and the
    registry projection must agree — the explicit producer-consumer
    contract (not two independent re-derivations)."""
    from investigate.registry import scan  # noqa: F401
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "registry agreement", src)
    _forge_legacy_twin(tmp_path)
    assert run("reconcile-claims", cwd=tmp_path).returncode == 0

    dest = tmp_path / "lc"
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0

    consumer = Contract(_isolate_contract(dest))
    package_active = {c["id"] for c in consumer.active_claims()}

    reg = scan([tmp_path])
    reg_active = {c["id"]
                  for inv in reg for c in inv.get("claims", [])
                  if not (c.get("superseded_by") or c.get("duplicate_of"))}
    assert reg_active == package_active, \
        "registry projection and LC lifecycle policy must agree"
