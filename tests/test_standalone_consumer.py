"""Duplicate-capture interoperability — the standalone-consumer acceptance test.

Acceptance requirement: "Reconcile historical duplicates, export, and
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
    """Reproduce the pre-reconciliation ledger state (the legacy defect shape)."""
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
                    reason="paired learning-contract release with the "
                           "duplicate lifecycle (active_claims) not installed")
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


# ── Scan-order and lifecycle-edge regressions ────────────────────────────
# Defect A: replacing seen_claims[key] left the stale record already
# appended to the returned registry — scanning a stale store FIRST and a
# reconciled store SECOND kept the stale claim active.
# Defect B: edge-count comparison accepted a record that gained
# duplicate_of while CHANGING an existing supersession target.


def _make_two_stores(tmp_path):
    """Two PHYSICAL stores holding the same claim pair: one stale (the
    twin unreconciled — the defect's footprint), one reconciled (the
    duplicate_of edge materialized)."""
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "scan-order finding", src)
    _forge_legacy_twin(tmp_path)
    dest = tmp_path / "lc"
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0  # stale: both unmarked
    stale = tmp_path / "store_stale"
    shutil.copytree(dest, stale)
    assert run("reconcile-claims", cwd=tmp_path).returncode == 0
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0  # reconciled: one marked
    reconciled = tmp_path / "store_reconciled"
    shutil.copytree(dest, reconciled)
    return stale, reconciled, tmp_path


def _scan_view(store_dirs):
    from investigate.registry import scan
    reg = scan(list(store_dirs))
    claims = [c for inv in reg for c in inv.get("claims", [])]
    active = {c["id"] for c in claims
              if not (c.get("superseded_by") or c.get("duplicate_of"))}
    return active, claims, reg


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_scan_order_never_leaves_stale_active_claim(tmp_path):
    """Defect A regression: stale store and reconciled store scanned in
    BOTH orders must yield the identical active set — exactly one active
    finding, the duplicate marked exactly once."""
    stale, reconciled, _ = _make_two_stores(tmp_path)

    forward_active, forward_claims, _ = _scan_view([stale, reconciled])
    reverse_active, reverse_claims, _ = _scan_view([reconciled, stale])

    assert forward_active == reverse_active, \
        f"scan order changed the active set: {forward_active} vs {reverse_active}"
    assert len(forward_active) == 1, forward_active
    for claims in (forward_claims, reverse_claims):
        assert len(claims) == 2, "both records present (audit trail)"
        marked = [c for c in claims if c.get("duplicate_of")]
        assert len(marked) == 1, \
            f"exactly one marked duplicate per scan, got {len(marked)}"
        assert marked[0]["id"] not in {
            cid for cid in (forward_active | reverse_active)}


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_scan_order_via_actual_consultation_surfaces(tmp_path):
    """The same property through the surfaces consumers actually use:
    the `investigate registry` CLI across both scan dirs, the
    fresh-session `context` projection in the reconciled store, and MCP
    `investigate_context` retrieval."""
    stale, reconciled, inv_dir = _make_two_stores(tmp_path)

    r = run("registry", "--scan-dir", str(stale),
            "--scan-dir", str(reconciled), cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    reg = json.loads(r.stdout)["registry"]
    claims = [c for inv in reg for c in inv.get("claims", [])
              if isinstance(c, dict)]
    active = [c for c in claims
              if not (c.get("superseded_by") or c.get("duplicate_of"))]
    assert len(active) == 1, \
        f"CLI registry consultation must see ONE active claim, got {active}"
    assert len([c for c in claims if c.get("duplicate_of")]) == 1

    ctx = run("context", cwd=inv_dir)
    assert ctx.returncode == 0, ctx.stderr
    cj = json.loads(ctx.stdout)
    kc = cj.get("knowledge_claims") or cj.get("continuation", {}).get(
        "knowledge_claims")
    assert kc is not None and len(kc) == 1, \
        f"fresh-session context must list ONE active claim, got {kc}"

    # MCP retrieval: the same context through the protocol surface.
    from test_mcp_server import _run_server  # noqa: E402

    import re as _re
    line0 = (reconciled / "knowledge_claims.jsonl").read_text().splitlines()[0]
    # claim ids look like lc_kc_<investigation_id>_<n> — the id IS the map
    cid = json.loads(line0)["id"]
    iid = _re.match(r"lc_kc_(.+)_[0-9]+$", cid).group(1)

    def via_mcp():
        async def go(srv):
            # same arg shape as the existing MCP tests
            return await srv.call(
                "investigate_context", {"investigation_id": iid,
                                        "format": "json"})
        return _run_server(inv_dir, go)

    mcp_out = via_mcp()
    mcp_claims = None
    if isinstance(mcp_out, dict):
        cont = mcp_out.get("context") or mcp_out
        mcp_claims = (cont.get("knowledge_claims")
                      or cont.get("continuation", {}).get("knowledge_claims"))
    if mcp_claims is None:
        mcp_text = mcp_out if isinstance(mcp_out, str) else json.dumps(mcp_out)
        assert "scan-order finding" in mcp_text, mcp_text[:400]
        assert mcp_text.count("scan-order finding") == 1, \
            f"MCP retrieval must not double-list the finding: {mcp_text[:400]}"
    else:
        assert len(mcp_claims) == 1, \
            f"MCP retrieval must list ONE active claim, got {mcp_claims}"


def test_compatible_update_rejects_changed_edge_target():
    """Defect B regression: gaining duplicate_of while CHANGING an
    existing supersession target is a competing assertion, not a
    compatible materialization — no matter the edge count."""
    from investigate.registry import _compatible_lifecycle_update as compat
    base = {"id": "kc-1", "version": 1, "statement": "s"}
    prior = dict(base, superseded_by="claim-2")
    later = dict(base, superseded_by="claim-3", duplicate_of="claim-4")
    assert not compat(prior, later), \
        "changed supersession target + new edge must NOT be compatible"
    assert not compat(later, prior)
    # monotonic materialization still works
    assert compat(prior, dict(base, superseded_by="claim-2",
                              duplicate_of="claim-4"))
    assert compat(base, dict(base, duplicate_of="claim-9"))


def _rewrite_edge(store: Path, claim_id: str, new_edges: dict) -> None:
    """Rewrite one claim record's lifecycle edges in an exported store."""
    import json as _json
    f = store / "knowledge_claims.jsonl"
    lines = []
    for line in f.read_text().splitlines():
        rec = _json.loads(line)
        if rec.get("id") == claim_id:
            for e in ("superseded_by", "duplicate_of"):
                rec.pop(e, None)
            rec.update(new_edges)
        lines.append(_json.dumps(rec))
    f.write_text("\n".join(lines) + "\n")


@pytest.mark.skipif(not HAS_LC, reason="learning-contract not installed")
def test_compatible_update_rejects_incomparable_edge_sets(tmp_path):
    """Review round 2: two physically separate stores holding the same
    claim with INCOMPARABLE lifecycle edges (one superseded_by, the other
    duplicate_of) are competing assertions — never silently resolved by
    scan order. Both scan orders must surface the conflict and exclude the
    claim from automatic selection."""
    from investigate.registry import scan
    src = _receipt_ref(tmp_path)
    _claim(tmp_path, "incomparable edges finding", src)
    _forge_legacy_twin(tmp_path)
    assert run("reconcile-claims", cwd=tmp_path).returncode == 0
    dest = tmp_path / "lc"
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0

    import json as _json
    marked = next(_json.loads(l) for l in
                  (dest / "knowledge_claims.jsonl").read_text().splitlines()
                  if _json.loads(l).get("duplicate_of"))
    mid = marked["id"]

    # Store A: the same claim, but retired by supersession instead.
    st_a = tmp_path / "store_superseded"
    shutil.copytree(dest, st_a)
    _rewrite_edge(st_a, mid, {"superseded_by": "lc_kc_elsewhere_1"})
    # Store B: the reconciled export (retired by duplicate_of).
    st_b = tmp_path / "store_duplicate"
    shutil.copytree(dest, st_b)

    results = []
    for order in ([st_a, st_b], [st_b, st_a]):
        reg = scan(list(order))
        claims = [c for inv in reg for c in inv.get("claims", [])
                  if c.get("id") == mid]
        conflicts = [cf for inv in reg for cf in inv.get("conflicts", [])
                     if cf.get("claim_id") == mid]
        results.append((claims, conflicts))

    for claims, conflicts in results:
        assert claims == [], \
            f"incomparable-edge claim must be excluded from selection, got {claims}"
        assert conflicts, \
            "the competing assertion must surface as a conflict"
    assert results[0] == results[1], "scan order must not change the outcome"


@pytest.mark.skipif(
    not HAS_ACTIVE,
    reason="paired learning-contract release with the duplicate lifecycle "
           "(active_claims) not installed")
def test_producer_consumer_identity_parity(tmp_path):
    """Producer-consumer identity agreement (review round 3): investigate's
    claim_capture_identity decides what becomes a duplicate; LC's portable
    validator must agree — reordered source refs are the SAME capture
    (folds, exports, validates clean), a different category is a
    DIFFERENT capture (no duplicate edge, two active claims)."""
    from investigate.core import claim_capture_identity

    # The producer's own semantics, verified first: sorting + full field set.
    same = (claim_capture_identity("s", "scoped_finding", ["o1", "o2"], "a", "e")
            == claim_capture_identity("s", "scoped_finding", ["o2", "o1"], "a", "e"))
    diff = (claim_capture_identity("s", "scoped_finding", ["o1"], "a", "e",
                                   category="empirical")
            != claim_capture_identity("s", "scoped_finding", ["o1"], "a", "e",
                                      category="methodological"))
    assert same and diff

    # End-to-end: the CLI capture path applies that identity, and the LC
    # export of the reconciled store validates clean with the same view.
    src = _receipt_ref(tmp_path)
    r1 = _claim(tmp_path, "parity finding", src)
    r2 = _claim(tmp_path, "parity finding", src)  # identical -> duplicate
    assert r1.returncode == 0 and r2.returncode == 0

    dest = tmp_path / "lc"
    assert run("export-lc", "--dest", str(dest), "--no-auto-discover",
               cwd=tmp_path).returncode == 0
    consumer = Contract(dest)
    assert not [p_ for p_ in consumer.validate() if "duplicate_of" in p_], \
        "the consumer must accept the producer's duplicate decision"
    assert len(consumer.active_claims()) == 1
