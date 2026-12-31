"""Verify a brief's pinned facts against primary sources before freezing.

The campaign's three batches each shipped briefs with factual errors the
assessment arms then had to catch (omitted mechanism terms, wrong API
era, wrong license, wrong portable-core file list, dismissed-then-real
upstream signals — five in three batches). This module makes those
checks deterministic: a brief cannot be frozen until its pinned facts
match the authoritative sources.

Checks: arXiv id/title/author-set/venue; reference+host+fork exist at pinned
SHAs; reference LICENSE matches the claimed SPDX; named portable-core files
exist, are unambiguous (duplicate basename -> pin an exact path) AND the
import closure matches (instantiated-but-unused modules flagged; relative
imports counted; undeclared third-party deps flagged); upstream absence is
path- and word-boundary-aware (source hits fail, substring/docs noise is
reported, a failed search is never silent); mechanism claims with zero term
overlap against the paper's own title+abstract are noted before freeze.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from html import unescape
from pathlib import Path
from typing import Optional

# torch/numpy-family plus common stdlib the core files lean on; anything
# else must either exist in the reference repo or be declared via the
# brief's third_party_deps.
_ALLOW = re.compile(
    r"^(torch|numpy|math|os|sys|re|time|json|typing|copy|warnings"
    r"|collections|itertools|functools|dataclasses)")

# Small inline stopword set for mechanism-claim overlap (kept conservative:
# only glue words, never domain nouns).
_STOPWORDS = frozenset("""
a an the of for to in on with and or is are as by from at into via one we our
this that these those based using than not no nor its it be been can could
would should may might will do does did so if else per over under between
within across during after before about against because while through their
there here all any some has have had was were when where which such both each
then also only very more most other same well just up down out off
""".split())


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


_ARXIV_HTML: dict[str, Optional[str]] = {}


def _arxiv_html(aid: str) -> tuple[Optional[str], str]:
    """Fetch (and memoize) the abs page; returns (html, fetch-error)."""
    if aid not in _ARXIV_HTML:
        import urllib.request
        try:
            _ARXIV_HTML[aid] = urllib.request.urlopen(
                f"https://arxiv.org/abs/{aid}", timeout=20).read().decode(
                "utf-8", "ignore")
        except Exception as e:
            return None, str(e)
    return _ARXIV_HTML[aid], ""


def _name_tokens(name: str) -> frozenset[str]:
    """Order-insensitive name key: 'Heurtebise, Ambroise' == 'Ambroise
    Heurtebise'; initials and punctuation are dropped."""
    return frozenset(w for w in re.findall(r"[a-z0-9]+", name.lower())
                     if len(w) > 1)


def _arxiv_venue_fields(html: str) -> tuple[str, str]:
    """(comments, journal_ref) as shown on the abs page."""
    m = (re.search(r'citation_comments"\s+content="([^"]*)"', html)
         or re.search(r'class="tablecell comments[^"]*"[^>]*>(.*?)</td>',
                      html, re.S))
    comments = unescape(re.sub(r"<[^>]+>", " ", m.group(1))).strip() if m else ""
    j = re.search(r'class="tablecell jref[^"]*"[^>]*>(.*?)</td>', html, re.S)
    jref = unescape(re.sub(r"<[^>]+>", " ", j.group(1))).strip() if j else ""
    return comments, jref


def verify_arxiv(brief: dict) -> list[str]:
    problems = []
    aid = brief.get("arxiv_id")
    if not aid:
        return problems  # not claimed; nothing to verify
    html, err = _arxiv_html(aid)
    if html is None:
        return [f"arxiv: {aid} did not resolve ({err}) — do NOT freeze"]
    title = re.search(r'citation_title" content="([^"]*)"', html)
    if not title:
        return [f"arxiv: {aid} resolved but no citation_title — "
                "verify manually"]
    got = title.group(1).strip().lower()
    claimed = (brief.get("paper_title") or "").strip().lower()
    if claimed and claimed not in got and got not in claimed:
        problems.append(
            f"arxiv: brief title {claimed[:60]!r} != actual {got[:60]!r}")
    claimed_authors = brief.get("authors") or []
    if claimed_authors:
        page_authors = re.findall(
            r'citation_author" content="([^"]*)"', html)
        brief_set = {t for t in (_name_tokens(a) for a in claimed_authors) if t}
        page_set = {t for t in (_name_tokens(a) for a in page_authors) if t}
        if page_set and brief_set != page_set:
            problems.append(
                f"arxiv: author set mismatch — brief lists "
                f"{list(claimed_authors)}, {aid} lists {page_authors}")
    claimed_venue = brief.get("venue")
    if claimed_venue:
        comments, jref = _arxiv_venue_fields(html)
        if not (claimed_venue.lower() in comments.lower()
                or claimed_venue.lower() in jref.lower()):
            problems.append(
                f"arxiv: venue claim {claimed_venue!r} not found in {aid} "
                f"comments {comments[:80]!r} or journal_ref {jref[:60]!r}")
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


def verify_core_files(owner_repo: str, sha: str, files: list[str],
                      third_party_deps: list[str] | None = None) -> list[str]:
    problems = []
    tree = _gh(f"repos/{owner_repo}/git/trees/{sha}?recursive=1") or {}
    paths = {t.get("path", "") for t in tree.get("tree", [])}
    for f in files:
        name = Path(f).name
        matches = [p for p in paths if p.lower().endswith(name.lower())]
        if not matches:
            problems.append(
                f"core-file: {f} not found in {owner_repo}@{sha[:10]}")
        elif len(matches) > 1 and not ("/" in f and f in matches):
            # duplicate basename: an un-disambiguated claim resolves to
            # several byte-different files (E1: three adampm.py copies)
            problems.append(
                f"core-file: {len(matches)} paths match {name} — pin an "
                f"exact path ({', '.join(sorted(matches)[:3])})")
    # import-closure check on the first (main) file
    if files:
        main_src = _raw(owner_repo, sha, files[0])
        if main_src:
            imports = {i for i in re.findall(
                r"^(?:from|import)\s+([\w.]+)", main_src, re.M)
                if not i.startswith(".")}
            # relative imports ('from .AUG import', 'from ..x import') are
            # repo-internal by construction; their stems join the closure
            # check (E9: KGO's core is eleven relative imports deep)
            rel_stems = {m.rsplit(".", 1)[-1] for m in re.findall(
                r"^\s*from\s+(\.+[\w.]*)\s+import", main_src, re.M)} - {""}
            absolute = {i for i in imports if not _ALLOW.match(i)}
            internal = absolute | rel_stems
            declared_stems = {Path(f).stem for f in files}
            declared_deps = {(d or "").strip().lower()
                             for d in (third_party_deps or [])}
            for imp in sorted(internal):
                base = imp.split(".")[-1]
                if base in declared_stems:
                    continue
                exists_in_repo = any(
                    p == f"{base}.py" or p.endswith(f"/{base}.py")
                    for p in paths)
                if exists_in_repo:
                    problems.append(
                        f"import-closure: main file imports {imp!r} "
                        f"({base}.py exists in the reference but "
                        "is NOT in the declared portable core) — either "
                        "add it to core_files or verify it is unused on "
                        "the forward path")
            # third-party deps: absolute imports outside the allowlist and
            # the repo itself must be declared (E7: scipy in bernoulli.py)
            for imp in sorted(absolute):
                base = imp.split(".")[-1]
                top = imp.split(".")[0]
                if (base in declared_stems or top in declared_deps
                        or top in getattr(sys, "stdlib_module_names", ())
                        or any(top in p.split("/")
                               or p == f"{top}.py"
                               or p.endswith(f"/{top}.py")
                               for p in paths)):
                    continue
                problems.append(
                    f"undeclared-third-party-dep: {top} used by "
                    "core file but not declared (add it to "
                    "third_party_deps)")
    return problems


def verify_upstream_absence(host: str, method: str) -> list[str]:
    """Absence must be proven by a search that actually ran and actually
    matches. The old `-f q=...` form made gh POST (HTTP 404) and the check
    silently contributed nothing; the quoted-URL GET form works. A hit only
    counts as a SOURCE hit when the method word-boundary-matches the item
    path — "mecha" inside "Mechanism" is noise, not a hit.
    """
    if not host or not method:
        return []
    import re as _re
    # GitHub code search parses '+' as the term separator, rejects %20
    # spaces AND parentheses (encoded or not) with HTTP 422
    # QUERY_PARSING_FATAL — a method name like "Online Rademacher Tree
    # (ORT)" must be reduced to word tokens, joined '+'-wise. Word-boundary
    # matching against result paths happens client-side below, so dropping
    # punctuation tokens loses nothing.
    tokens = _re.findall(r"[A-Za-z0-9_.-]+", method)
    if not tokens:
        return []
    term = "+".join(tokens)
    res = _gh(f"search/code?q={term}+repo:{host}")
    if res is None:
        return [f"absence: upstream code-search FAILED (did not run) for "
                f"{method} in {host} — do NOT treat as verified absence"]
    word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(method)}"
                      rf"(?![A-Za-z0-9_])", re.I)
    noise = re.compile(r"(docs?/|CHANGELOG|\.md$|\.rst$|notebook|README)",
                       re.I)
    src_hits, substring_only, other = [], [], []
    for i in res.get("items", []) or []:
        path = i.get("path", "")
        if word.search(path):
            if noise.search(path):
                other.append(path)  # word hit, but in docs/notebook noise
            else:
                src_hits.append(path)
        elif re.search(re.escape(method), path, re.I):
            substring_only.append(path)  # e.g. "mecha" inside "mechanism"
        else:
            other.append(path)  # matched content only; path says nothing
    if src_hits:
        return [f"absence: {method} has SOURCE hits in {host}: "
                + ", ".join(src_hits[:3])]
    notes = []
    if substring_only:
        notes.append(
            f"NOTE (substring only): {method} matched inside larger words "
            f"in {host} paths {substring_only[:3]} — not word-boundary hits")
    if other:
        notes.append(
            f"NOTE (noise only): {method} appears in {len(other)} {host} "
            f"paths with no word-boundary source match: {other[:3]}")
    return notes


def _content_words(text: str) -> set[str]:
    """Lowercased content tokens: stopwords, short tokens, numbers-only
    tokens and hyphen/slash joins are stripped."""
    return {w for w in re.findall(r"[a-z0-9]+", text.lower())
            if len(w) > 2 and w not in _STOPWORDS and not w.isdigit()}


def verify_mechanism_claims(brief: dict) -> list[str]:
    """Conservative mechanism entailment: a claim that shares ZERO content
    words with the paper's own title+abstract cannot have been read off
    the source (E8: 'kernel-guided' vs a Koopman paper). Zero overlap is
    a NOTE, never a problem — genuine synonyms would false-positive.
    """
    claims = brief.get("mechanism_claims") or []
    aid = brief.get("arxiv_id")
    if not claims or not aid:
        return []
    html, _err = _arxiv_html(aid)
    if not html:
        return []  # page un-fetchable: verify_arxiv already blocks freeze
    m = re.search(r'citation_title" content="([^"]*)"', html)
    title = unescape(m.group(1)) if m else ""
    m = (re.search(r'citation_abstract" content="([^"]*)"', html)
         or re.search(r'og:description" content="([^"]*)"', html))
    abstract = unescape(m.group(1)) if m else ""
    if not (title or abstract):
        return []
    source_words = _content_words(f"{title} {abstract}")
    notes = []
    for c in claims:
        words = _content_words(str(c))
        if words and not words & source_words:
            notes.append(
                f"mechanism: claim {str(c)!r} has no term overlap with "
                "paper title/abstract — verify against fulltext before "
                "freeze")
    return notes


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
                                  brief.get("core_files", []),
                                  brief.get("third_party_deps", []))
    p = verify_upstream_absence(brief.get("host_repo", ""),
                                brief.get("method_name", ""))
    problems += [x for x in p if not x.startswith("NOTE")]
    notes += [x for x in p if x.startswith("NOTE")]
    notes += verify_mechanism_claims(brief)
    return problems, notes
