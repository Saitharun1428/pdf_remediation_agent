"""
Tests for two auto-remediation features:

1. Bookmark outline generation (``tools/tag_writer._add_outline``) —
   exercised through the public ``tag_document`` entry point: H1/H2
   headings become nested bookmarks, an existing outline is never
   touched, and heading-free documents get no outline at all.

2. The Gemini model fallback chain in ``tools/llm_client.complete`` —
   quota errors (429) walk ``FALLBACK_MODELS`` in order, non-retryable
   errors (400) propagate immediately. Everything is mocked; no test in
   this module may ever reach the network.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import List, Tuple

import fitz  # PyMuPDF
import pytest

from agents.tagging_agent import tag_document
from tools import llm_client

try:  # the SDK is an optional dependency in some environments
    import google.genai as genai
    from google.genai import errors as genai_errors
except ImportError:  # pragma: no cover
    genai = None
    genai_errors = None

needs_genai = pytest.mark.skipif(
    genai is None, reason="google-genai SDK not installed"
)


# ---------------------------------------------------------------------------
# Part 1 — bookmark outline from heading structure
# ---------------------------------------------------------------------------


_BODY_LINE = (
    "This body paragraph line keeps the dominant font size at eleven points."
)


def _insert_body(page: fitz.Page, y: float) -> None:
    """Five 11pt lines — enough text weight to anchor the body size."""
    for i in range(5):
        page.insert_text((72, y + i * 16), _BODY_LINE, fontsize=11, fontname="helv")


def _build_heading_doc(doc: fitz.Document) -> None:
    """One page: a 24pt H1, body, an 18pt H2, body.

    Relative to the 11pt body, 24pt classifies as H1 (ratio >= 1.8) and
    18pt as H2 (1.5 <= ratio < 1.8); both are short, mid-page lines so
    they escape the artifact margins and the prose-length cutoff.
    """
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 110), "Introduction", fontsize=24, fontname="helv")
    _insert_body(page, 170)
    page.insert_text((72, 330), "Methodology Details", fontsize=18, fontname="helv")
    _insert_body(page, 390)


def _build_body_only_doc(doc: fitz.Document) -> None:
    """Two pages of uniform 11pt prose — nothing classifies as a heading."""
    for _ in range(2):
        page = doc.new_page(width=612, height=792)
        _insert_body(page, 120)
        _insert_body(page, 240)


def _toc(tagged_pdf) -> List[Tuple[int, str, int]]:
    with fitz.open(str(tagged_pdf)) as doc:
        return [(lvl, title.strip(), page) for lvl, title, page in doc.get_toc()]


def test_headings_become_nested_bookmarks(make_pdf, tmp_path):
    source = make_pdf("headings", _build_heading_doc)
    output = tmp_path / "tagged.pdf"
    tag_document(source, output_path=output)

    toc = _toc(output)
    assert toc, "expected an auto-generated outline for a document with headings"

    levels = {title: lvl for lvl, title, _ in toc}
    assert levels.get("Introduction") == 1
    assert levels.get("Methodology Details") == 2, (
        "H2 must nest under H1 in the outline: %r" % (toc,)
    )
    # Both bookmarks land on the page that carries the heading.
    assert all(page == 1 for _, _, page in toc)


def test_existing_outline_is_kept(make_pdf, tmp_path):
    def builder(doc: fitz.Document) -> None:
        _build_heading_doc(doc)
        doc.set_toc([[1, "Existing", 1]])

    source = make_pdf("existing_outline", builder)
    output = tmp_path / "tagged.pdf"
    tag_document(source, output_path=output)

    toc = _toc(output)
    titles = [title for _, title, _ in toc]
    assert "Existing" in titles, "pre-existing outline entry was lost: %r" % (toc,)
    assert len(titles) == len(set(titles)), "duplicate outline entries: %r" % (toc,)
    # The generator must stand down entirely — no heading-derived entries
    # appended next to the authored outline.
    assert "Introduction" not in titles
    assert "Methodology Details" not in titles


def test_document_without_headings_gets_no_outline(make_pdf, tmp_path):
    source = make_pdf("body_only", _build_body_only_doc)
    output = tmp_path / "tagged.pdf"
    tag_document(source, output_path=output)

    assert _toc(output) == []


# ---------------------------------------------------------------------------
# Part 2 — LLM fallback chain (fully mocked, never hits the network)
# ---------------------------------------------------------------------------


PRIMARY_MODEL = "gemini-2.5-flash"


def _api_error(code: int, status: str) -> "genai_errors.APIError":
    """Build an APIError exactly as the SDK would from an HTTP response."""
    return genai_errors.APIError(
        code,
        {"error": {"code": code, "message": "synthetic test error", "status": status}},
    )


def _fake_response(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=10, candidates_token_count=5
        ),
    )


def _install_fake_client(monkeypatch: pytest.MonkeyPatch, outcomes: dict) -> list:
    """Replace google.genai.Client with a stub.

    ``outcomes`` maps model name -> exception to raise or response to
    return; the returned list records every model attempted, in order.
    A model missing from ``outcomes`` fails the test loudly (KeyError)
    because it means ``complete()`` attempted a model it never should.
    """
    calls: list = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append(model)
            outcome = outcomes[model]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            self.models = _FakeModels()

    monkeypatch.setattr(genai, "Client", _FakeClient)
    # complete() refuses to run without a key; the client is a stub, so
    # this fake key can never leave the process.
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-never-used")
    return calls


@needs_genai
def test_quota_error_falls_back_to_next_model(monkeypatch):
    first_fallback = llm_client.FALLBACK_MODELS[0]
    calls = _install_fake_client(
        monkeypatch,
        {
            PRIMARY_MODEL: _api_error(429, "RESOURCE_EXHAUSTED"),
            first_fallback: _fake_response("answer from fallback"),
        },
    )

    response = llm_client.complete("hello", model=PRIMARY_MODEL)

    assert response.model == first_fallback
    assert response.text == "answer from fallback"
    assert response.input_tokens == 10
    assert response.output_tokens == 5
    assert calls == [PRIMARY_MODEL, first_fallback]


@needs_genai
def test_fallback_models_are_tried_in_declared_order(monkeypatch):
    # Every model but the last is quota-exhausted; the chain must walk
    # FALLBACK_MODELS in order and stop at the first success.
    last_model = llm_client.FALLBACK_MODELS[-1]
    outcomes = {PRIMARY_MODEL: _api_error(429, "RESOURCE_EXHAUSTED")}
    for model in llm_client.FALLBACK_MODELS[:-1]:
        outcomes[model] = _api_error(503, "UNAVAILABLE")
    outcomes[last_model] = _fake_response("third time lucky")
    calls = _install_fake_client(monkeypatch, outcomes)

    response = llm_client.complete("hello", model=PRIMARY_MODEL)

    assert response.model == last_model
    assert calls == [PRIMARY_MODEL] + list(llm_client.FALLBACK_MODELS)


@needs_genai
def test_non_retryable_error_propagates_without_fallback(monkeypatch):
    # 400 means the request itself is bad — retrying a sibling model
    # would only burn quota, so the error must surface immediately.
    calls = _install_fake_client(
        monkeypatch,
        {PRIMARY_MODEL: _api_error(400, "INVALID_ARGUMENT")},
    )

    with pytest.raises(genai_errors.APIError) as excinfo:
        llm_client.complete("hello", model=PRIMARY_MODEL)

    assert excinfo.value.code == 400
    assert calls == [PRIMARY_MODEL]


@needs_genai
def test_exhausted_chain_raises_last_quota_error(monkeypatch):
    outcomes = {PRIMARY_MODEL: _api_error(429, "RESOURCE_EXHAUSTED")}
    for model in llm_client.FALLBACK_MODELS:
        outcomes[model] = _api_error(429, "RESOURCE_EXHAUSTED")
    calls = _install_fake_client(monkeypatch, outcomes)

    with pytest.raises(genai_errors.APIError) as excinfo:
        llm_client.complete("hello", model=PRIMARY_MODEL)

    assert excinfo.value.code == 429
    assert calls == [PRIMARY_MODEL] + list(llm_client.FALLBACK_MODELS)


def test_complete_requires_api_key():
    # conftest's autouse fixture already cleared both key variables.
    with pytest.raises(RuntimeError):
        llm_client.complete("hello")
