"""Pluggable adversarial reviewer — the challenge pass, executed by a model.

The reviewer is a pluggable OpenAI-compatible chat endpoint; no vendor is
hard-coded. Configuration (all three required, else no reviewer is configured):

  INVESTIGATE_REVIEWER_BASE_URL   e.g. http://localhost:11434/v1 or a hosted
                                  OpenAI-compatible endpoint (no /chat/completions)
  INVESTIGATE_REVIEWER_API_KEY    bearer token ("none" accepted for local servers)
  INVESTIGATE_REVIEWER_MODEL      model name at that endpoint

Stdlib only (urllib), so the zero-dependency core stays dependency-free.
A failed or malformed review raises before anything is recorded: an
unreviewed verdict is never committed to the ledger.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class ReviewerConfig:
    base_url: str
    api_key: str
    model: str


def reviewer_from_env(env: Optional[dict] = None) -> Optional[ReviewerConfig]:
    env = os.environ if env is None else env
    base = env.get("INVESTIGATE_REVIEWER_BASE_URL")
    key = env.get("INVESTIGATE_REVIEWER_API_KEY")
    model = env.get("INVESTIGATE_REVIEWER_MODEL")
    if not (base and key and model):
        return None
    return ReviewerConfig(base.rstrip("/"), key, model)


def extract_json(text: str) -> dict:
    """First JSON object in the response; models wrap JSON in prose or fences."""
    if not text or not text.strip():
        raise ValueError("reviewer returned an empty response")
    try:
        doc = json.loads(text)
        if isinstance(doc, dict):
            return doc
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{", text)
    if not match:
        raise ValueError("reviewer response contains no JSON object")
    depth = 0
    for i in range(match.start(), len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    doc = json.loads(text[match.start():i + 1])
                except json.JSONDecodeError as e:
                    raise ValueError(f"reviewer JSON is malformed: {e}") from e
                if not isinstance(doc, dict):
                    raise ValueError("reviewer JSON is not an object")
                return doc
    raise ValueError("reviewer JSON is truncated")


def call_reviewer(config: ReviewerConfig, prompt: str,
                  timeout: int = 300) -> str:
    """POST one chat completion; returns the assistant text."""
    payload = json.dumps({
        "model": config.model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
    }).encode()
    request = urllib.request.Request(
        f"{config.base_url}/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {config.api_key}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise ValueError(f"reviewer endpoint returned HTTP {e.code}: {detail}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ValueError(f"reviewer endpoint unreachable: {e}") from e
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise ValueError(f"reviewer response has no choices[0].message.content") from e
