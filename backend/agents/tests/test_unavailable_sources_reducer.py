"""B116: per-turn source notices must not carry into later turns of a checkpointed thread."""
from __future__ import annotations

from typing import Annotated, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from shared.state import merge_unavailable_sources


class _State(TypedDict):
    source: str
    unavailable_sources: Annotated[list[dict], merge_unavailable_sources]


def _record(state: _State) -> dict:
    return {"unavailable_sources": [{"source": state["source"], "reason": "denied"}]}


def _record_again(state: _State) -> dict:
    return {"unavailable_sources": [{"source": "Second", "reason": "failed"}]}


def _graph():
    builder = StateGraph(_State)
    builder.add_node("record", _record)
    builder.add_node("record_again", _record_again)
    builder.set_entry_point("record")
    builder.add_edge("record", "record_again")
    builder.add_edge("record_again", END)
    return builder.compile(checkpointer=MemorySaver())


def test_reducer_appends_within_turn_and_resets_on_none():
    assert merge_unavailable_sources([{"a": 1}], [{"b": 2}]) == [{"a": 1}, {"b": 2}]
    assert merge_unavailable_sources([{"a": 1}], None) == []
    assert merge_unavailable_sources(None, [{"b": 2}]) == [{"b": 2}]


def test_second_turn_does_not_repeat_first_turn_notices():
    graph = _graph()
    config = {"configurable": {"thread_id": "t1"}}
    first = graph.invoke({"source": "PubMed", "unavailable_sources": None}, config)
    assert [e["source"] for e in first["unavailable_sources"]] == ["PubMed", "Second"]

    second = graph.invoke({"source": "ChEMBL", "unavailable_sources": None}, config)
    assert [e["source"] for e in second["unavailable_sources"]] == ["ChEMBL", "Second"]
