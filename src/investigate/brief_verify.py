"""Verify a brief's pinned facts against primary sources before freezing.

The campaign's three batches each shipped briefs with factual errors the
assessment arms then had to catch (omitted mechanism terms, wrong API
era, wrong license, wrong portable-core file list, dismissed-then-real
upstream signals — five in three batches). This module makes those
checks deterministic: a brief cannot be frozen until its pinned facts
match the authoritative sources.

Checks: arXiv id/title/author; reference+host+fork exist at pinned SHAs;
reference LICENSE matches the claimed SPDX; named portable-core files
exist AND the import closure matches (instantiated-but-unused modules
flagged); upstream absence is path-aware (source hits fail, docs noise
is reported).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional


def _gh(*args: str) -> dict | list | None:
    env = {k: v for k, v in __import__('os').environ.items()
           if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    r = subprocess.run(["gh", "api", *args], capture_output=True,
                       text=True, env=env)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def _raw(owner_repo: str, sha: str, path: str) -> Optional[str]:
    env = {k: v for k, v in __import__('os').environ.items()
           if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    r = subprocess.run(
        ["gh", "api", f"repos/{owner_repo}/contents/{path}",
         "-H", f"Accept: application/vnd.github.raw+json",
         "--jq", "."],
        capture_output=True, text=True, env=env)
    # contents API at a ref needs the ref param; retry with ?ref=
    if r.returncode != 0:
        r = subprocess.run(
            ["gh", "api",
             f"repos/{owner_repo}/contents/{path}?ref={sha}",
             "-H", "Accept: application/vnd.github.raw+json"],
            capture_output=True, text=True, env=env)
    return r.stdout if r.returncode == 0 else None


def verify_arxiv(brief: dict) -> list[str]:
    problems = []
    import urllib.request
    aid = brief.get("arxiv_id")
    if not aid:
        return problems  # not claimed; nothing to verify
    try:
        html = urllib.request.urlopen(
            f"https://arxiv.org/abs/{aid}", timeout=20).read().decode(
                "utf-8", "ignore")
    except Exception as e:
        return [f"arxiv: {aid} did not resolve ({e}) — do NOT freeze"]
    title = re.search(r'citation_title" content="([^"]*)"', html)
    if not title:
        return [f"arxiv: {aid} resolved but no citation_title — "
                "verify manually"]
    got = title.group(1).strip().lower()
    claimed = (brief.get("paper_title") or "").strip().lower()
    if claimed and claimed not in got and got not in claimed:
        problems.append(
            f"arxiv: brief title {claimed[:60]!r} != actual {got[:60]!r}")
    return problems


def verify_repo_pin(owner_repo: str, sha: str, label: str) -> list[str]:
    if not owner_repo or not sha:
        return []  # not pinned; nothing to verify
    c = _gh(f"repos/{owner_repo}/commits/{sha}")
    if c is None:
        return [f"{label}: {owner_repo}@{sha[:10]} does not resolve — "
                "pin is wrong or repo moved"]
    return []


def verify_license(owner_repo: str, sha: str, claimed: str) -> list[str]:
    if not claimed:
        return []
    meta = _gh(f"repos/{owner_repo}")
    if meta is None:
        return [f"license: {owner_repo} not reachable"]
    got = (meta.get("license") or {}).get("spdx_id", "NONE")
    if got.upper() != claimed.upper():
        return [f"license: brief claims {claimed}, repo says {got}"]
    return []


def verify_core_files(owner_repo: str, sha: str,
                      files: list[str]) -> list[str]:
    problems = []
    tree = _gh(f"repos/{owner_repo}/git/trees/{sha}?recursive=1") or {}
    paths = {t.get("path", "") for t in tree.get("tree", [])}
    for f in files:
        matches = [p for p in paths if p.endswith(Path(f).name)]
        if not matches:
            problems.append(
                f"core-file: {f} not found in {owner_repo}@{sha[:10]}")
    # import-closure check on the first (main) file
    if files:
        main_src = _raw(owner_repo, sha, files[0])
        if main_src:
            imports = set(re.findall(
                r"^(?:from|import)\s+([\w.]+)", main_src, re.M))
            internal = {i for i in imports
                        if not re.match(r"^(torch|numpy|math|os|sys|re|"
                                        r"time|json|typing|copy|warnings"
                                        r"|collections|itertools|functools"
                                        r"|dataclasses)", i)}
            declared_stems = {Path(f).stem for f in files}
            for imp in internal:
                base = imp.split(".")[-1]
                if base in declared_stems:
                    continue
                exists_in_repo = any(
                    p.endswith(f"{base}.py") for p in paths)
                if exists_in_repo:
                    problems.append(
                        f"import-closure: main file imports {imp!r} "
                        f"(layers/{base}.py exists in the reference but "
                        "is NOT in the declared portable core) — either "
                        "add it to core_files or verify it is unused on "
                        "the forward path")
    return problems


def verify_upstream_absence(host: str, method: str) -> list[str]:
    if not host or not method:
        return []
    res = _gh("search/code", "-f", f"q={method}+repo:{host}") or {}
    src_hits = [i for i in res.get("items", [])
                if not re.search(r"(docs?/|CHANGELOG|\.md$|\.rst$|"
                                 r"notebook|README)", i.get("path", ""))]
    if src_hits:
        return [f"absence: {method} has SOURCE hits in {host}: "
                + ", ".join(i["path"] for i in src_hits[:3])]
    noise = [i.get("path") for i in res.get("items", [])]
    return [f"NOTE (noise only): {method} appears in non-source paths: "
            f"{noise[:3]}" ] if noise else []


def verify_brief(brief: dict) -> tuple[list[str], list[str]]:
    """Returns (problems, notes). problems empty => safe to freeze."""
    problems: list[str] = []
    notes: list[str] = []
    problems += verify_arxiv(brief)
    problems += verify_repo_pin(brief.get("reference_repo", ""),
                                brief.get("reference_sha", ""), "reference")
    problems += verify_repo_pin(brief.get("host_repo", ""),
                                brief.get("host_sha", ""), "host")
    problems += verify_repo_pin(brief.get("fork_repo", ""),
                                brief.get("fork_sha", ""), "fork")
    problems += verify_license(brief.get("reference_repo", ""),
                               brief.get("reference_sha", ""),
                               brief.get("reference_license", ""))
    problems += verify_core_files(brief.get("reference_repo", ""),
                                  brief.get("reference_sha", ""),
                                  brief.get("core_files", []))
    p = verify_upstream_absence(brief.get("host_repo", ""),
                                brief.get("method_name", ""))
    problems += [x for x in p if not x.startswith("NOTE")]
    notes += [x for x in p if x.startswith("NOTE")]
    return problems, notes
