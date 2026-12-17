"""The shipped MCP walkthrough must keep working: it is the "verify your
install" path for every client, so CI runs it as-is against the real server."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WALKTHROUGH = REPO / "examples" / "mcp-walkthrough" / "walkthrough.py"


def test_walkthrough_runs_the_full_lifecycle(tmp_path):
    r = subprocess.run([sys.executable, str(WALKTHROUGH)],
                       cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr or r.stdout
    for marker in ("server initialized over stdio",
                   "challenge: round 1, verdict upheld",
                   "close: outcome 'adopt'",
                   "OK: full lifecycle over MCP"):
        assert marker in r.stdout, marker
    demo = tmp_path / "walkthrough-demo"
    assert (demo / "investigation_bundle.json").exists()
    assert (demo / ".investigate" / "ledger.db").exists()
    assert (demo / "investigation.html").exists()


def test_walkthrough_refuses_to_overwrite(tmp_path):
    subprocess.run([sys.executable, str(WALKTHROUGH)],
                   cwd=tmp_path, capture_output=True, text=True, timeout=120)
    r = subprocess.run([sys.executable, str(WALKTHROUGH)],
                       cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 2
    assert "already exists" in r.stdout
