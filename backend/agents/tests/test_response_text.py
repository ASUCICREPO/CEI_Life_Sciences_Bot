from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import main
from shared.schemas.citation import Citation, SourceType
from shared.state import TraceEntry
from shared.response_text import evidence_digest, final_ai_text, invoke_prose


def test_final_ai_text_skips_trailing_tool_and_trace_messages() -> None:
    messages = [
        HumanMessage(content="Summarize the evidence."),
        AIMessage(content="", tool_calls=[{"name": "search", "args": {}, "id": "call-1"}]),
        ToolMessage(content="Retrieved 3 records.", tool_call_id="call-1"),
        AIMessage(content="The evidence supports the intervention."),
        ToolMessage(content="TRACE: response persisted", tool_call_id="call-1"),
    ]

    assert final_ai_text(messages) == "The evidence supports the intervention."


def test_final_ai_text_returns_none_without_an_assistant_answer() -> None:
    messages = [
        HumanMessage(content="Summarize the evidence."),
        AIMessage(content="", tool_calls=[{"name": "search", "args": {}, "id": "call-1"}]),
        ToolMessage(content="TRACE: search complete", tool_call_id="call-1"),
    ]

    assert final_ai_text(messages) is None


def test_final_ai_text_skips_empty_json_list_after_final_answer() -> None:
    messages = [
        HumanMessage(content="Summarize the evidence."),
        AIMessage(content="The evidence supports the intervention."),
        AIMessage(content="[]"),
    ]

    assert final_ai_text(messages) == "The evidence supports the intervention."


def test_final_ai_text_skips_tool_call_payload_after_final_answer() -> None:
    messages = [
        HumanMessage(content="Summarize the evidence."),
        AIMessage(content="The evidence supports the intervention."),
        AIMessage(content='{"name": "search", "args": {"query": "intervention"}}'),
    ]

    assert final_ai_text(messages) == "The evidence supports the intervention."


class _Context:
    session_id = "0b0c4f7e-3333-4a33-8a33-000000000001"  # runtime session ids are dedicated UUIDs
    request_headers = {"Authorization": "Bearer test-token:test-user"}


class _CompletedGraph:
    def __init__(self, result: dict) -> None:
        self._result = result

    async def ainvoke(self, initial_state: dict, config: dict) -> dict:
        return self._result


def test_research_runtime_uses_final_ai_text_and_preserves_trace(monkeypatch) -> None:
    result = {
        "messages": [
            HumanMessage(content="Summarize the evidence."),
            AIMessage(content="The evidence supports the intervention."),
            ToolMessage(content="TRACE: response persisted", tool_call_id="call-1"),
        ],
        "trace": [TraceEntry(stage="SYNTHESIS", detail="complete")],
        "retrieved_results": [],
    }
    monkeypatch.setattr("research.graph.compile_graph", lambda **_: _CompletedGraph(result))

    response = asyncio.run(main.invoke({"prompt": "Summarize the evidence."}, _Context()))

    assert response["text"] == "The evidence supports the intervention."
    assert response["result"] == "The evidence supports the intervention.\n═══ AGENT TRACE ═══\n  [SYNTHESIS] complete\n  [TOTAL TOKENS] input=0 | output=0 | total=0\n═══════════════════"
    assert response["ui"]["version"] == "1.1"


def test_research_runtime_passes_response_document_to_presenter(monkeypatch) -> None:
    document = object()
    result = {
        "messages": [
            HumanMessage(content="Summarize the evidence."),
            AIMessage(content="The evidence supports the intervention."),
        ],
        "trace": [],
        "retrieved_results": [],
        "response_document": document,
    }
    monkeypatch.setattr("research.graph.compile_graph", lambda **_: _CompletedGraph(result))

    # The document is a stand-in: it only proves main.py forwards state's response_document.
    # Rendering an actual ResponseDocument is covered by the presenter's own tests.
    captured: dict = {}
    original_build_research_surface = main.build_research_surface

    def spy(*args, **kwargs):
        captured["document"] = kwargs.get("document")
        return original_build_research_surface(*args, **{**kwargs, "document": None})

    monkeypatch.setattr("main.build_research_surface", spy)

    response = asyncio.run(main.invoke({"prompt": "Summarize the evidence."}, _Context()))

    assert captured["document"] is document
    assert response["ui"]["version"] == "1.1"


def test_research_runtime_excludes_trace_without_final_ai_answer(monkeypatch) -> None:
    result = {
        "messages": [
            HumanMessage(content="Summarize the evidence."),
            ToolMessage(content="TRACE: search complete", tool_call_id="call-1"),
        ],
        "trace": [TraceEntry(stage="TOOL_CALL", detail="complete")],
        "retrieved_results": [],
    }
    monkeypatch.setattr("research.graph.compile_graph", lambda **_: _CompletedGraph(result))

    response = asyncio.run(main.invoke({"prompt": "Summarize the evidence."}, _Context()))

    assert response["text"] == "No response generated."
    assert response["result"] == "No response generated."


class _QueuedModel:
    """Fake bound chat model that returns one queued response per ``invoke`` call."""

    def __init__(self, responses: list) -> None:
        self._responses = list(responses)

    def invoke(self, messages: list) -> AIMessage:
        return self._responses.pop(0)


def test_invoke_prose_retries_on_empty_then_returns_text() -> None:
    responses = [AIMessage(content=""), AIMessage(content="Hello")]
    model = _QueuedModel(responses)

    text, response = invoke_prose(lambda max_tokens: model, [], max_tokens=100, retries=1)

    assert text == "Hello"
    assert response is responses[-1]


def test_invoke_prose_returns_empty_after_exhausting_retries() -> None:
    responses = [AIMessage(content=""), AIMessage(content="")]
    model = _QueuedModel(responses)

    text, response = invoke_prose(lambda max_tokens: model, [], max_tokens=100, retries=1)

    assert text == ""
    assert response is responses[-1]


def test_invoke_prose_no_retry_needed_calls_model_once() -> None:
    model = _QueuedModel([AIMessage(content="Hello")])

    text, _ = invoke_prose(lambda max_tokens: model, [], max_tokens=100, retries=2)

    assert text == "Hello"
    assert model._responses == []  # only the first queued response was consumed


def _citation(source_id: str, source_type: SourceType = SourceType.PUBMED, **overrides) -> Citation:
    defaults: dict = dict(
        source_id=source_id,
        source_type=source_type,
        url=f"https://example.test/{source_id}",
        title=f"Title {source_id}",
        authors=["A. One"],
        year=2020,
        relevant_passage="...",
        retrieved_at=datetime.now(timezone.utc),
    )
    defaults.update(overrides)
    return Citation(**defaults)


class _Result:
    def __init__(self, citations: list[Citation]) -> None:
        self.citations = citations
        self.source_type = citations[0].source_type if citations else None


def test_evidence_digest_formats_dedupes_by_source_type() -> None:
    pubmed = _citation("PMID:1")
    pubmed_dupe = _citation("PMID:1")  # same source_id: must be deduped
    web = _citation("WEB:1", source_type=SourceType.WEB, authors=None, year=None)
    attachment = _citation("ATTACH:1", source_type=SourceType.ATTACHMENTS, authors=None, year=None)

    digest = evidence_digest([_Result([pubmed, pubmed_dupe]), _Result([web]), _Result([attachment])])
    lines = digest.splitlines()

    assert lines[0].startswith("The model did not return a written answer.")
    assert f"- [PMID:1] {pubmed.title} ({pubmed.year}). {pubmed.url}" in lines
    assert f"- [WEB:1] {web.title}. {web.url}" in lines
    assert f"- [ATTACH:1] {attachment.title}" in lines
    assert len(lines) == 4  # header + 3 unique citations


def test_evidence_digest_respects_limit() -> None:
    citations = [_citation(f"PMID:{i}") for i in range(5)]

    digest = evidence_digest([_Result(citations)], limit=2)

    assert len(digest.splitlines()) == 1 + 2


def test_evidence_digest_empty_without_citations() -> None:
    assert evidence_digest([_Result([])]) == ""
    assert evidence_digest([]) == ""