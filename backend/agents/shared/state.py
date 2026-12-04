from __future__ import annotations

import operator
from enum import StrEnum
from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, ConfigDict


def merge_unavailable_sources(left: list[dict] | None, right: list[dict] | None) -> list[dict]:
    """Reducer for ``unavailable_sources`` (B116): append within a turn, reset on ``None``.

    ADR: a plain ``operator.add`` would carry one turn's notices into every later turn of a
    checkpointed thread | each runtime entry point passes ``None`` in its initial state to reset.
    """
    if right is None:
        return []
    return [*(left or []), *right]


class AgentMode(StrEnum):
    SCIENCE = "science"
    BUSINESS = "business"


class TraceEntry(BaseModel):
    model_config = ConfigDict(frozen=True)
    stage: str
    detail: str
    input_tokens: int = 0
    output_tokens: int = 0


class BaseAgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    mode: AgentMode
    model_id: str
    user_id: str
    session_id: str
    trace: Annotated[list[TraceEntry], operator.add]
