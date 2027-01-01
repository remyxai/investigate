"""brief-verify regression tests (offline): the checks that historically
no-op'd or under-matched are exercised against canned primary sources —
author-set/venue parsing, duplicate-path basenames, relative-import
closure, undeclared third-party deps, word-boundary upstream filtering,
and the conservative mechanism-overlap note."""
from __future__ import annotations

import pytest

import investigate.brief_verify as bv


class _Page:
    def __init__(self, text: str):
        self._text = text.encode("utf-8")

    def read(self) -> bytes:
        return self._text


ABS_2502 = """<html><head>
<meta name="citation_title" content="Multi-View Causal Discovery without Non-Gaussianity: Identifiability and Algorithms">
<meta name="citation_author" content="Heurtebise, Ambroise">
<meta name="citation_author" content="Chehab, Omar">
<meta name="citation_author" content="Ablin, Pierre">
<meta name="citation_author" content="Gramfort, Alexandre">
<meta name="citation_author" content="Hyvärinen, Aapo">
<meta name="citation_abstract" content="Causal discovery is a difficult problem. We derive multi-view identifiability without non-Gaussianity.">
</head><body>
<td class="tablecell comments mathjax">Accepted at the 43rd International Conference on Machine Learning (ICML 2026)</td>
</body></html>"""

ABS_KOOPMAN = """<html><head>
<meta name="citation_title" content="Koopman Generative Operators for Efficient Probabilistic Time-Series Forecasting">
<meta name="citation_author" content="Azencot, Omri">
<meta property="og:description" content="We introduce the Koopman Generative Operator (KGO), integrating KoPE, KoFM and an Adaptive Uncertainty Gate.">
</head><body></body></html>"""


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Every test starts from a cold arXiv cache and a hermetic urlopen."""
    monkeypatch.setattr(bv, "_ARXIV_HTML", {})
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda url, timeout=None: _Page(ABS_2502))


# --- arXiv: author set ----------------------------------------------------

def test_author_set_mismatch_lists_both_sides():
    problems = bv.verify_arxiv({
        "arxiv_id": "2502.20115",
        "paper_title": "Multi-View Causal Discovery without Non-Gaussianity",
        "authors": ["Heurtebise", "Ambroise", "Chehab", "Gramfort",
                    "Hyvärinen"]})  # splits 'Ambroise', omits 'Ablin'
    assert len(problems) == 1
    assert "author" in problems[0]
    assert "Ablin" in problems[0] and "Ambroise" in problems[0]


def test_author_set_order_and_last_first_insensitive():
    assert bv.verify_arxiv({
        "arxiv_id": "2502.20115",
        "authors": ["Ambroise Heurtebise", "Omar Chehab", "Pierre Ablin",
                    "Alexandre Gramfort", "Aapo Hyvärinen"]}) == []


def test_missing_author_flagged_even_when_others_match():
    problems = bv.verify_arxiv({
        "arxiv_id": "2502.20115",
        "authors": ["Ambroise Heurtebise", "Omar Chehab", "Pierre Ablin",
                    "Alexandre Gramfort"]})  # drops Hyvärinen
    assert problems and "Hyvärinen" in problems[0]


# --- arXiv: venue ----------------------------------------------------------

def test_venue_mismatch_reports_actual_comments():
    problems = bv.verify_arxiv({"arxiv_id": "2502.20115",
                                "venue": "AISTATS 2026"})
    assert len(problems) == 1
    assert "venue" in problems[0] and "ICML 2026" in problems[0]


def test_venue_matching_comment_or_journal_ref_passes():
    assert bv.verify_arxiv({"arxiv_id": "2502.20115",
                            "venue": "ICML 2026"}) == []


def test_venue_journal_ref_fallback(monkeypatch):
    page = ABS_2502.replace(
        '<td class="tablecell comments mathjax">Accepted at the 43rd '
        'International Conference on Machine Learning (ICML 2026)</td>',
        '<td class="tablecell jref">J.MLR 26 (2025)</td>')
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=None: _Page(page))
    assert bv.verify_arxiv({"arxiv_id": "2502.20115",
                            "venue": "J.MLR 26"}) == []
    assert bv.verify_arxiv({"arxiv_id": "2502.20115",
                            "venue": "ICML 2026"})  # comments now empty


def test_venue_citation_comments_meta_preferred(monkeypatch):
    page = ABS_2502.replace(
        "<head>", '<head><meta name="citation_comments" content="NeurIPS 2026">')
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=None: _Page(page))
    assert bv.verify_arxiv({"arxiv_id": "2502.20115",
                            "venue": "NeurIPS 2026"}) == []


# --- core files: duplicate paths ------------------------------------------

def _tree(paths):
    return {"tree": [{"path": p} for p in paths]}


@pytest.fixture()
def gh_tree_and_src(monkeypatch):
    calls = {}

    def fake_gh(*args):
        calls["gh"] = args
        if args[0].startswith("repos/o/r/git/trees"):
            return _tree(calls["paths"])
        return {}

    def fake_raw(owner_repo, sha, path):
        return calls.get("src")

    monkeypatch.setattr(bv, "_gh", fake_gh)
    monkeypatch.setattr(bv, "_raw", fake_raw)
    return calls


def test_duplicate_basename_requires_exact_path(gh_tree_and_src):
    gh_tree_and_src["paths"] = [
        "GLUE_FineTuning/optimizer_torch/adampm.py",
        "LLaMA_PreTraining/optimizer_torch/adampm.py",
        "TinyLLava_Factory/tinyllava/optim/AdamPM.py"]
    problems = bv.verify_core_files("o/r", "main", ["adampm.py"])
    assert len(problems) == 1
    assert "3 paths match adampm.py" in problems[0]
    assert "pin an exact path" in problems[0]


def test_duplicate_basename_exact_path_declaration_exempt(gh_tree_and_src):
    gh_tree_and_src["paths"] = [
        "ProbTS/probts/model/forecaster/prob_forecaster/KGO.py",
        "ProbTS/probts/model/nn/prob/KGO/KGO.py"]
    assert bv.verify_core_files(
        "o/r", "main",
        ["ProbTS/probts/model/nn/prob/KGO/KGO.py"]) == []


def test_unique_basename_no_duplicate_problem(gh_tree_and_src):
    gh_tree_and_src["paths"] = ["limvam/direct_limvam.py"]
    gh_tree_and_src["src"] = "import numpy as np\nfrom .utils import x\n"
    assert bv.verify_core_files("o/r", "main",
                                ["limvam/direct_limvam.py"]) == []


# --- core files: import closure + deps -------------------------------------

def test_relative_imports_count_toward_closure(gh_tree_and_src):
    gh_tree_and_src["paths"] = [
        "prob/KGO/KGO.py", "prob/KGO/AUG.py", "prob/KGO/KoFM.py",
        "prob/KGO/utils.py"]
    gh_tree_and_src["src"] = (
        "import torch\n"
        "from .AUG import AUG\n"
        "from .KoFM import KoFM\n"
        "from .utils import helpers\n")
    problems = bv.verify_core_files("o/r", "main", ["prob/KGO/KGO.py"])
    # AUG, KoFM and utils all exist in the tree but none is declared
    assert len(problems) == 3
    assert all(p.startswith("import-closure") for p in problems)
    assert any("'AUG'" in p for p in problems)
    assert any("'KoFM'" in p for p in problems)
    assert any("'utils'" in p for p in problems)


def test_relative_import_declared_stem_not_flagged(gh_tree_and_src):
    gh_tree_and_src["paths"] = ["limvam/direct_limvam.py", "limvam/utils.py"]
    gh_tree_and_src["src"] = "import numpy as np\nfrom .utils import x\n"
    assert bv.verify_core_files("o/r", "main",
                                ["limvam/direct_limvam.py",
                                 "limvam/utils.py"]) == []


def test_undeclared_third_party_dep_flagged(gh_tree_and_src):
    gh_tree_and_src["paths"] = [
        "src/naive_bayes/algorithms/bernoulli.py",
        "src/naive_bayes/algorithms/base.py"]
    gh_tree_and_src["src"] = (
        "import scipy as sp\n"
        "import numpy as np\n"
        "from math import log\n")
    problems = bv.verify_core_files(
        "o/r", "main", ["src/naive_bayes/algorithms/bernoulli.py"])
    assert problems == [
        "undeclared-third-party-dep: scipy used by core file but not "
        "declared (add it to third_party_deps)"]


def test_declared_or_in_repo_deps_not_flagged(gh_tree_and_src):
    gh_tree_and_src["paths"] = [
        "src/naive_bayes/algorithms/bernoulli.py",
        "src/naive_bayes/utils.py"]
    gh_tree_and_src["src"] = (
        "import scipy as sp\n"
        "from naive_bayes.algorithms.base import Algorithm\n"
        "from dataclasses import dataclass\n")
    assert bv.verify_core_files(
        "o/r", "main", ["src/naive_bayes/algorithms/bernoulli.py"],
        third_party_deps=["scipy"]) == []


# --- upstream absence: GET form + word boundary ---------------------------

@pytest.fixture()
def gh_search(monkeypatch):
    calls = {}

    def fake_gh(*args):
        calls["args"] = args
        return calls.get("res")

    monkeypatch.setattr(bv, "_gh", fake_gh)
    return calls


def test_search_uses_single_arg_get_form(gh_search):
    gh_search["res"] = {"items": []}
    assert bv.verify_upstream_absence("owner/repo", "Mahalanobis Dis") == []
    assert gh_search["args"] == (
        "search/code?q=Mahalanobis+Dis+repo:owner/repo",)


def test_word_boundary_path_hit_is_a_problem(gh_search):
    gh_search["res"] = {"items": [{"path": "aeon/distances/mecha.py"},
                                  {"path": "docs/usage.md"}]}
    problems = bv.verify_upstream_absence("aeon-toolkit/aeon", "Mecha")
    assert len(problems) == 1
    assert problems[0].startswith("absence: Mecha has SOURCE hits")
    assert "aeon/distances/mecha.py" in problems[0]


def test_substring_inside_larger_word_is_a_note_not_a_problem(gh_search):
    gh_search["res"] = {"items": [{"path": "aeon/utils/mechanism.py"}]}
    notes = bv.verify_upstream_absence("aeon-toolkit/aeon", "mecha")
    assert notes and notes[0].startswith("NOTE (substring only)")
    assert "not" in notes[0] and "word-boundary" in notes[0]


def test_content_only_hits_are_noise_notes_never_silent(gh_search):
    gh_search["res"] = {"items": [{"path": "aeon/utils/tags/_tags.py"},
                                  {"path": "examples/base/base_classes.ipynb"}]}
    notes = bv.verify_upstream_absence("aeon-toolkit/aeon", "Mecha")
    assert len(notes) == 1
    assert notes[0].startswith("NOTE (noise only)")
    assert "_tags.py" in notes[0]


def test_docs_word_hit_is_noise_not_source(gh_search):
    gh_search["res"] = {"items": [{"path": "docs/mecha.md"}]}
    notes = bv.verify_upstream_absence("aeon-toolkit/aeon", "mecha")
    assert notes and notes[0].startswith("NOTE (noise only)")


def test_failed_search_is_never_a_silent_pass(gh_search):
    # _gh returns None on HTTP failure — the old POST-form no-op
    problems = bv.verify_upstream_absence("owner/repo", "AdamPM")
    assert problems == [
        "absence: upstream code-search FAILED (did not run) for AdamPM in "
        "owner/repo — do NOT treat as verified absence"]


def test_absent_host_or_method_skips():
    assert bv.verify_upstream_absence("", "Mecha") == []
    assert bv.verify_upstream_absence("owner/repo", "") == []


# --- mechanism overlap ------------------------------------------------------

def test_content_words_strips_stopwords_and_joins():
    assert bv._content_words("kernel-guided operators (X^T X) via one pool") \
        == {"kernel", "guided", "operators", "pool"}


def test_zero_overlap_claim_yields_conservative_note(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=None: _Page(ABS_KOOPMAN))
    notes = bv.verify_mechanism_claims({
        "arxiv_id": "2611.04760",
        "mechanism_claims": ["kernel-guided"]})
    assert notes == [
        "mechanism: claim 'kernel-guided' has no term overlap with paper "
        "title/abstract — verify against fulltext before freeze"]


def test_overlapping_claim_stays_silent(monkeypatch):
    # P7-style true claim: shares 'Bernoulli'/'multinomial' with the source
    page = ABS_2502.replace(
        "Causal discovery is a difficult problem. We derive multi-view "
        "identifiability without non-Gaussianity.",
        "We derive two similarity measures based on the Bernoulli and "
        "multinomial distributions.")
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=None: _Page(page))
    assert bv.verify_mechanism_claims({
        "arxiv_id": "2610.34402",
        "mechanism_claims": [
            "Bernoulli/multinomial MLE/MAP item-item weights from one "
            "X^T X co-occurrence product. Strictly cheaper than EASE "
            "(no dense matrix inverse)."]}) == []


def test_og_description_fallback_feeds_overlap(monkeypatch):
    # ABS_KOOPMAN has no citation_abstract, only og:description
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=None: _Page(ABS_KOOPMAN))
    assert bv.verify_mechanism_claims({
        "arxiv_id": "2611.04760",
        "mechanism_claims": ["Adaptive Uncertainty Gate"]}) == []


def test_stopword_only_claim_is_skipped():
    assert bv._content_words("the of and via one") == set()


def test_mechanism_check_needs_arxiv_id():
    assert bv.verify_mechanism_claims(
        {"mechanism_claims": ["kernel-guided"]}) == []


def test_unfetchable_page_adds_no_notes(monkeypatch):
    def boom(url, timeout=None):
        raise OSError("network down")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert bv.verify_mechanism_claims({
        "arxiv_id": "2611.04760",
        "mechanism_claims": ["kernel-guided"]}) == []


# --- wiring -----------------------------------------------------------------

def test_verify_brief_routes_notes_and_ignores_corpus_metadata(
        monkeypatch, gh_search):
    gh_search["res"] = {"items": [{"path": "aeon/utils/tags/_tags.py"}]}
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda url, timeout=None: _Page(ABS_KOOPMAN))
    brief = {
        "_corpus": {"entry": "E8", "verbatim": "kernel-guided operators",
                    "method_name": "Mecha", "core_files": ["x.py"],
                    "authors": ["Ghost Author"]},
        "arxiv_id": "2611.04760",
        "mechanism_claims": ["kernel-guided"],
        "host_repo": "aeon-toolkit/aeon",
        "method_name": "Mecha"}
    problems, notes = bv.verify_brief(brief)
    assert problems == []  # nothing pins reference/host, absence is noise
    assert len(notes) == 2
    assert any(n.startswith("NOTE (noise only)") for n in notes)
    assert any(n.startswith("mechanism:") for n in notes)


def test_multiword_method_name_searches_plus_joined_terms(monkeypatch):
    """A method name with spaces must produce a query GitHub can parse:
    '+' as the word separator, never %20 (HTTP 422 QUERY_PARSING_FATAL,
    found live by the W#3 brief with method 'Online Rademacher Tree')."""
    from investigate import brief_verify as B
    seen = {}

    def fake_gh(*args):
        seen["query"] = args[0]
        return {"total_count": 0, "items": []}

    monkeypatch.setattr(B, "_gh", fake_gh)
    problems = B.verify_upstream_absence("online-ml/river",
                                         "Online Rademacher Tree (ORT)")
    assert problems == []
    q = seen["query"]
    assert "%20" not in q
    assert q == "search/code?q=Online+Rademacher+Tree+ORT+repo:online-ml/river"


def test_failed_search_is_reported_not_treated_as_absence(monkeypatch):
    from investigate import brief_verify as B
    monkeypatch.setattr(B, "_gh", lambda *a: None)
    problems = B.verify_upstream_absence("online-ml/river",
                                         "Online Rademacher Tree")
    assert len(problems) == 1
    assert "FAILED (did not run)" in problems[0]
