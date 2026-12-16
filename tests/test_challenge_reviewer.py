"""The adversarial reviewer: a pluggable model endpoint behind the bound
challenge submit path. Tests run a real local OpenAI-compatible HTTP server
so the full render -> review -> bind -> record chain is exercised, not mocked
at the ledger layer.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from investigate.challenge_reviewer import (
    ReviewerConfig,
    call_reviewer,
    extract_json,
    reviewer_from_env,
)
from investigate.core import InvestigateError
from investigate import core as K

REPO = Path(__file__).resolve().parent.parent
PY = str(REPO / ".venv" / "bin" / "python") if (REPO / ".venv").exists() else sys.executable


def _run(cwd: Path, *argv) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-m", "investigate.cli", *argv],
                          cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(REPO / "src")})


def _inv(tmp_path: Path) -> None:
    assert _run(tmp_path, "init", "Is the incumbent baseline properly tuned?").returncode == 0
    assert _run(tmp_path, "gather", "--kind", "internal-code",
                "--ref", "src/baseline.py").returncode == 0
    assert _run(tmp_path, "decide", "--submit", _write(tmp_path, "design.json", {
        "question": "Is the incumbent baseline properly tuned?",
        "alternatives": [{"name": "candidate", "description": "new method"},
                         {"name": "baseline", "description": "tuned incumbent"}],
        "adversarial_baseline": {
            "name": "tuned incumbent",
            "description": "the existing method with tuned hyperparameters",
            "why_strongest": "fielded, maintained, and beats compositions in prior work",
            "rejected_candidates": [
                {"name": "prompt-only variant", "why_rejected": "weaker on structured inputs"}],
        },
        "critical_unknowns": ["does tuning alone close the gap?"],
        "experiment_ladder": [
            {"fidelity": 0, "description": "read tuning history from the repo",
             "est_cost": "0"},
            {"fidelity": 1, "description": "run tuned incumbent vs candidate",
             "est_cost": "15"},
        ],
        "budget": {"max_acquisition_minutes": 45, "max_wall_hours": 2},
        "stopping_rule": {"outcomes": [
            {"label": "adopt", "decision": "ship candidate", "condition": "candidate wins at matched budget"},
            {"label": "reject", "decision": "keep incumbent", "condition": "incumbent holds"},
            {"label": "inconclusive", "decision": "re-scope", "condition": "mixed"},
        ]},
    })).returncode == 0


def _write(tmp_path: Path, name: str, doc) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(doc, indent=1))
    return str(path)


class _FakeEndpoint:
    """Minimal OpenAI-compatible /chat/completions with scripted replies."""

    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.requests: list[dict] = []
        server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{server.server_port}/v1"
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        self._server = server

    def _handler(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.requests.append(json.loads(self.rfile.read(
                    int(self.headers["Content-Length"]))))
                reply = outer.replies.pop(0) if outer.replies else "{}"
                body = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        return H

    def stop(self):
        self._server.shutdown()


@pytest.fixture()
def endpoint():
    made = None

    def factory(replies):
        nonlocal made
        made = _FakeEndpoint(replies)
        return made

    yield factory
    if made:
        made.stop()


def _config(endpoint: _FakeEndpoint) -> ReviewerConfig:
    return ReviewerConfig(base_url=endpoint.url, api_key="test", model="fake-model")


def test_verdict_json_extraction_from_prose_and_fences():
    verdict = {"verdict": "upheld", "reasoning": "ok"}
    fenced = f"Here is my assessment:\n```json\n{json.dumps(verdict)}\n```\nDone."
    assert extract_json(fenced) == verdict
    assert extract_json(json.dumps(verdict)) == verdict
    with pytest.raises(ValueError):
        extract_json("no json here")
    with pytest.raises(ValueError):
        extract_json('{"truncated": [1, 2')


def test_auto_review_upheld_records_challenge(tmp_path, endpoint):
    ep = endpoint([json.dumps({"verdict": "upheld",
                               "reasoning": "baseline is genuinely strongest",
                               "strongest_alternative": "tuned incumbent",
                               "composition_question": "cache + tuned prompts"})])
    _inv(tmp_path)
    record = K.challenge_auto_review(_config(ep), root=tmp_path / ".investigate")
    assert record["record_type"] == "challenge_recorded"
    assert record["verdict"] == "upheld"
    assert record["reviewer"]["model"] == "fake-model"
    # the recorded challenge certifies the CURRENT design version
    led_rows = json.loads(
        subprocess.run([PY, "-c",
                        "import json,sys; from pathlib import Path; sys.path.insert(0,'src');"
                        "from investigate.ledger import Ledger;"
                        "led=Ledger(Path(sys.argv[1]));"
                        "print(json.dumps(led.challenges()))",
                        str(tmp_path / ".investigate")],
                       capture_output=True, text=True,
                       cwd=REPO).stdout)
    recorded_doc = json.loads(led_rows[0]["doc"])
    assert recorded_doc["verdict"] == "upheld"
    assert recorded_doc["_review_mode"] == "server-side reviewer"
    # and the sent prompt asked for the binding + JSON contract
    sent = ep.requests[0]["messages"][0]["content"]
    assert "_review_binding" in sent and "adversarial challenger" in sent.lower()
    # lock now proceeds (challenge upheld)
    locked = _run(tmp_path, "decide", "--lock")
    assert locked.returncode == 0 and "prereg_locked" in locked.stdout


def test_auto_review_overturned_blocks_lock(tmp_path, endpoint):
    ep = endpoint([json.dumps({"verdict": "overturned",
                               "reasoning": "a composition of cache+tuned prompts beats it",
                               "strongest_alternative": "composition baseline"})])
    _inv(tmp_path)
    record = K.challenge_auto_review(_config(ep), root=tmp_path / ".investigate")
    assert record["verdict"] == "overturned"
    refused = _run(tmp_path, "decide", "--lock")
    assert refused.returncode == 3
    assert "OVERTURNED" in refused.stderr


def test_malformed_review_records_nothing(tmp_path, endpoint):
    ep = endpoint(["I think the baseline is fine, but here are my thoughts..."])
    _inv(tmp_path)
    with pytest.raises(InvestigateError) as exc:
        K.challenge_auto_review(_config(ep), root=tmp_path / ".investigate")
    assert "nothing recorded" in str(exc.value)
    challenges = json.loads(
        subprocess.run([PY, "-c",
                        "import json,sys; from pathlib import Path; sys.path.insert(0,'src');"
                        "from investigate.ledger import Ledger;"
                        "led=Ledger(Path(sys.argv[1]));"
                        "print(json.dumps(led.challenges()))",
                        str(tmp_path / ".investigate")],
                       capture_output=True, text=True,
                       cwd=REPO).stdout)
    assert challenges == []


def test_unreachable_endpoint_raises_without_recording(tmp_path):
    cfg = ReviewerConfig(base_url="http://127.0.0.1:9/x", api_key="k", model="m")
    _inv(tmp_path)
    with pytest.raises(InvestigateError) as exc:
        K.challenge_auto_review(cfg, timeout=2, root=tmp_path / ".investigate")
    assert "unreachable" in str(exc.value)


def test_reviewer_from_env_requires_all_three():
    assert reviewer_from_env({}) is None
    assert reviewer_from_env({"INVESTIGATE_REVIEWER_BASE_URL": "http://x/v1",
                              "INVESTIGATE_REVIEWER_API_KEY": "k"}) is None
    cfg = reviewer_from_env({"INVESTIGATE_REVIEWER_BASE_URL": "http://x/v1/",
                             "INVESTIGATE_REVIEWER_API_KEY": "k",
                             "INVESTIGATE_REVIEWER_MODEL": "m"})
    assert cfg.base_url == "http://x/v1"


def test_cli_auto_review_without_config_is_usage_error(tmp_path):
    _inv(tmp_path)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("INVESTIGATE_REVIEWER")}
    r = subprocess.run([PY, "-m", "investigate.cli", "challenge", "--auto-review"],
                       cwd=tmp_path, capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "no reviewer configured" in r.stderr
