"""Fix: an unavailable/unsupported data source must degrade gracefully, not kill the turn.

Covers `SourceUnavailableError` handling in `retrieve()` (denied/failed, one source and all
selected sources), the one-round substitute retry, the deterministic unavailable-source
callout in the presenter, and `triage()`'s `requested_unavailable` routing + parse-failure guard.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from research.nodes import retrieve, route_after_triage, synthesize, triage
from research.state import TriagePlan
from shared.presenters.cei_ui import build_research_surface
from shared.schemas.citation import Citation, SourceType
from shared.schemas.response_blocks import ProseBlock, ResponseDocument, ResponseSection
from shared.tools.base import DataSourceResult, GatewayUnavailableError, SourceUnavailableError
from shared.tools.data_sources import SUBSTITUTE_SOURCES


def _minimal_document() -> ResponseDocument:
    return ResponseDocument(
        title="Answer",
        summary="Summary.",
        sections=[ResponseSection(heading="Answer", blocks=[ProseBlock(kind="prose", markdown="Body.")])],
    )


def _tool(source_type: SourceType, *, result: DataSourceResult | None = None, error: Exception | None = None) -> Mock:
    tool = Mock(source_type=source_type)
    if error is not None:
        tool.invoke.side_effect = error
    else:
        tool.invoke.return_value = result
    return tool


def _result(source_type: SourceType) -> DataSourceResult:
    return DataSourceResult(source_type=source_type, results=[{"title": "x"}], citations=[])


# ── retrieve(): one source denied, one ok -> completes, records, callout-ready ────────────


def test_retrieve_one_denied_one_ok_completes_and_records_unavailable(monkeypatch):
    pubmed = _tool(SourceType.PUBMED, error=SourceUnavailableError(
        "denied", source_type=SourceType.PUBMED, reason="denied"))
    biorxiv = _tool(SourceType.BIORXIV, result=_result(SourceType.BIORXIV))
    monkeypatch.setattr("research.nodes.ALL_DATA_SOURCE_TOOLS", [pubmed, biorxiv])
    monkeypatch.setattr("research.nodes.retrieve_attachments", lambda *a, **k: None)

    plan = TriagePlan(selected_sources=[SourceType.PUBMED, SourceType.BIORXIV], reasoning="t")
    response = retrieve({"query": "q", "triage_plan": plan})

    assert [r.source_type for r in response["retrieved_results"]] == [SourceType.BIORXIV]
    assert response["unavailable_sources"] == [{"source": "PubMed", "reason": "denied"}]

    # Fix (B116 #2): the legacy text-only surface must not show the Callout -- cite()'s notice
    # sentence already carries this in `text` for plain/history clients. No document -> no Callout.
    legacy_surface = build_research_surface(
        "answer", surface_id="research-final", retrieved_results=response["retrieved_results"],
        unavailable_sources=response["unavailable_sources"],
    ).model_dump(mode="json")
    assert not any(c["id"] == "source-availability" for c in legacy_surface["components"])

    # The structured-document surface still gets the Callout (its rendered text has no notice).
    document_surface = build_research_surface(
        "answer", surface_id="research-final", retrieved_results=response["retrieved_results"],
        unavailable_sources=response["unavailable_sources"],
        document=_minimal_document(),
    ).model_dump(mode="json")
    callout = next(c for c in document_surface["components"] if c["id"] == "source-availability")
    assert callout["type"] == "Callout"
    assert "PubMed" in callout["content"]
    assert "bioRxiv" in callout["content"]


# ── retrieve(): all selected sources fail -> one substitute round ─────────────────────────


def test_retrieve_all_selected_fail_runs_one_substitute_round(monkeypatch):
    pubmed = _tool(SourceType.PUBMED, error=GatewayUnavailableError("down"))
    biorxiv = _tool(SourceType.BIORXIV, result=_result(SourceType.BIORXIV))
    monkeypatch.setattr("research.nodes.ALL_DATA_SOURCE_TOOLS", [pubmed, biorxiv])
    monkeypatch.setattr("research.nodes.retrieve_attachments", lambda *a, **k: None)
    assert SourceType.BIORXIV in SUBSTITUTE_SOURCES[SourceType.PUBMED]

    plan = TriagePlan(selected_sources=[SourceType.PUBMED], reasoning="t")
    response = retrieve({"query": "q", "triage_plan": plan})

    assert [r.source_type for r in response["retrieved_results"]] == [SourceType.BIORXIV]
    assert any("SUBSTITUTE" in t.detail for t in response["trace"])
    assert {"source": "PubMed", "reason": "failed"} in response["unavailable_sources"]


# ── retrieve(): substitutes also fail -> no exception, synthesize still runs ──────────────


def test_retrieve_substitutes_also_fail_then_synthesize_does_not_raise(monkeypatch):
    def _fail(**_kwargs):
        raise GatewayUnavailableError("down")

    pubmed = Mock(source_type=SourceType.PUBMED)
    pubmed.invoke.side_effect = _fail
    monkeypatch.setattr("research.nodes.ALL_DATA_SOURCE_TOOLS", [pubmed])
    monkeypatch.setattr("research.nodes.retrieve_attachments", lambda *a, **k: None)

    plan = TriagePlan(selected_sources=[SourceType.PUBMED], reasoning="t")
    response = retrieve({"query": "q", "triage_plan": plan})

    assert response["retrieved_results"] == []
    assert response["unavailable_sources"]  # pubmed + any attempted substitute(s)

    model = Mock()
    model.invoke.return_value = AIMessage(content="Sources were unavailable; no evidence found.")
    monkeypatch.setattr("research.nodes.get_model", lambda *a, **k: model)

    result = synthesize({
        "query": "q", "mode": "science", "retrieved_results": [],
        "unavailable_sources": response["unavailable_sources"],
    })
    assert result["synthesis"]
    system_prompt = model.invoke.call_args.args[0][0]["content"]
    assert "Source availability" in system_prompt
    assert "PubMed" in system_prompt


# ── synthesize(): the prose fallback must never hand back an empty answer ─────────────────


def test_synthesize_fallback_uses_evidence_digest_when_model_returns_empty(monkeypatch):
    model = Mock()
    model.invoke.return_value = AIMessage(content="")
    monkeypatch.setattr("research.nodes.get_model", lambda *a, **k: model)

    citation = Citation(
        source_id="PMID:1", source_type=SourceType.PUBMED, url="https://pubmed.ncbi.nlm.nih.gov/1",
        title="A trial of interest", year=2024, authors=["Smith"], relevant_passage="",
        retrieved_at=datetime.now(UTC),
    )
    retrieved = [DataSourceResult(source_type=SourceType.PUBMED, results=[], citations=[citation])]

    result = synthesize({"query": "q", "mode": "science", "retrieved_results": retrieved})

    assert "A trial of interest" in result["synthesis"]
    synthesis_trace = next(t for t in result["trace"] if t.stage == "SYNTHESIS")
    assert "digest=true" in synthesis_trace.detail


def test_synthesize_fallback_notes_unavailable_sources_when_no_evidence(monkeypatch):
    model = Mock()
    model.invoke.return_value = AIMessage(content="")
    monkeypatch.setattr("research.nodes.get_model", lambda *a, **k: model)

    result = synthesize({
        "query": "q", "mode": "science", "retrieved_results": [],
        "unavailable_sources": [{"source": "PubMed", "reason": "failed"}],
    })

    assert "PubMed" in result["synthesis"]
    assert "not available" in result["synthesis"]
    assert "no evidence was found" in result["synthesis"]
    synthesis_trace = next(t for t in result["trace"] if t.stage == "SYNTHESIS")
    assert "digest=true" in synthesis_trace.detail


# ── triage(): requested_unavailable routes straight to retrieve, not clarify ──────────────


def test_triage_requested_unavailable_routes_to_retrieve_not_clarify(monkeypatch):
    raw = AIMessage(content="", usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    plan = TriagePlan(selected_sources=[], requested_unavailable=["Scopus"], reasoning="unsupported db")
    structured = Mock()
    structured.invoke.return_value = {"parsed": plan, "raw": raw}
    model = Mock()
    model.with_structured_output.return_value = structured
    monkeypatch.setattr("research.nodes.get_model", lambda **_: model)

    result = triage({"messages": [HumanMessage(content="search Scopus for GLP-1")]})

    assert result["triage_plan"].requested_unavailable == ["Scopus"]
    assert result["unavailable_sources"] == [{"source": "Scopus", "reason": "not_supported"}]
    assert route_after_triage({"triage_plan": result["triage_plan"]}) == "retrieve"


def test_triage_requested_unavailable_with_selected_sources_routes_to_retrieve(monkeypatch):
    plan = TriagePlan(
        selected_sources=[SourceType.PUBMED], requested_unavailable=["Embase"], reasoning="substituted",
    )
    assert route_after_triage({"triage_plan": plan}) == "retrieve"


# ── triage(): a parse failure must not crash the turn ──────────────────────────────────────


def test_triage_parsed_none_does_not_crash(monkeypatch):
    raw = AIMessage(content="", usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    structured = Mock()
    structured.invoke.return_value = {"parsed": None, "raw": raw, "parsing_error": "no tool call"}
    model = Mock()
    model.with_structured_output.return_value = structured
    # Fix: a forced-tool_choice retry calls model_copy() before re-binding with_structured_output;
    # a plain Mock's auto-generated model_copy would return an unconfigured child Mock instead of
    # one that still fails the same way, so return the same mock -- same behavior, retried once.
    model.model_copy.return_value = model
    monkeypatch.setattr("research.nodes.get_model", lambda **_: model)

    result = triage({"messages": [HumanMessage(content="anything")]})

    assert result["triage_plan"].selected_sources == []
    assert result["triage_plan"].reasoning == "triage output could not be parsed"
    assert result["unavailable_sources"] == []
