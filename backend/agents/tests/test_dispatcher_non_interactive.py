"""In-process Pipeline sub-runs have no user or checkpointer, so B72 pauses must not fire there."""
from __future__ import annotations

import asyncio

from langchain_core.messages import HumanMessage

import analysis.run
import drafting.graph
import research.graph
from drafting.nodes import approve_outline
from drafting.state import DocumentType
from pipeline_manager.dispatcher import InProcessDispatcher
from pipeline_manager.state import PipelineStep
from shared.schemas.citation import SourceType
from shared.tools.base import GatewayUnavailableError, SourceUnavailableError


class _CapturingGraph:
    def __init__(self) -> None:
        self.state: dict | None = None

    async def ainvoke(self, state, config=None):
        self.state = state
        return {"messages": [], "trace": []}


def test_approve_outline_skips_pause_when_non_interactive() -> None:
    # interrupt() outside a running graph raises, so returning proves no pause was attempted
    result = approve_outline({
        "messages": [HumanMessage(content="x")],
        "document_type": DocumentType.GRANT,
        "outline": "1. Aims",
        "outline_revision": 1,
        "skip_outline_approval": True,
    })
    assert result["outline_approved"] is True
    assert result["trace"][0].detail == "skipped: non-interactive"


def test_dispatcher_drafting_step_skips_outline_approval(monkeypatch) -> None:
    graph = _CapturingGraph()
    monkeypatch.setattr(drafting.graph, "compile_graph", lambda *a, **k: graph)
    asyncio.run(InProcessDispatcher()._run_drafting("p", "science", "u1", "s1:step:a", "a", "grant"))
    assert graph.state["skip_outline_approval"] is True


def test_dispatcher_research_step_skips_clarify(monkeypatch) -> None:
    graph = _CapturingGraph()
    monkeypatch.setattr(research.graph, "compile_graph", lambda *a, **k: graph)
    asyncio.run(InProcessDispatcher()._run_research("p", "science", "u1", "s1:step:a", "a"))
    assert graph.state["clarified"] is True


def test_dispatcher_analysis_step_receives_parent_memory(monkeypatch) -> None:
    graph = _CapturingGraph()
    monkeypatch.setattr(analysis.run, "compile_graph", lambda *a, **k: graph)
    asyncio.run(InProcessDispatcher()._run_analysis(
        "p", "science", "u1", "s1:step:a", "a", None, None, ["likes GLP-1 market data"],
    ))
    assert graph.state["long_term_context"] == ["likes GLP-1 market data"]
    assert graph.state["confirmed_scope"] is True


# ── run(): a source outage degrades the step, not the whole pipeline run (B116) ─────────────


def test_run_marks_source_unavailable_step_completed_with_note(monkeypatch) -> None:
    def _raise(*a, **k):
        raise SourceUnavailableError("denied", source_type=SourceType.PUBMED, reason="denied")

    monkeypatch.setattr(research.graph, "compile_graph", _raise)

    step = PipelineStep(step_id="a", agent="research", description="x")
    outcome = asyncio.run(InProcessDispatcher().run(
        step, session_id="s1", mode="science", user_id="u1", dependency_outputs={},
    ))

    assert outcome.status == "completed"
    assert outcome.text == "A data source was not available for this step."
    assert outcome.error is None


def test_run_marks_gateway_unavailable_step_completed_with_note(monkeypatch) -> None:
    def _raise(*a, **k):
        raise GatewayUnavailableError("down")

    monkeypatch.setattr(research.graph, "compile_graph", _raise)

    step = PipelineStep(step_id="a", agent="research", description="x")
    outcome = asyncio.run(InProcessDispatcher().run(
        step, session_id="s1", mode="science", user_id="u1", dependency_outputs={},
    ))

    assert outcome.status == "completed"
    assert outcome.text == "A data source was not available for this step."


def test_run_other_errors_still_fail_the_step(monkeypatch) -> None:
    def _raise(*a, **k):
        raise ValueError("unrelated failure")

    monkeypatch.setattr(research.graph, "compile_graph", _raise)

    step = PipelineStep(step_id="a", agent="research", description="x")
    outcome = asyncio.run(InProcessDispatcher().run(
        step, session_id="s1", mode="science", user_id="u1", dependency_outputs={},
    ))

    assert outcome.status == "failed"
    assert "unrelated failure" in outcome.error
