from __future__ import annotations

import operator
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict

from shared.schemas.response_blocks import ResponseDocument
from shared.state import BaseAgentState, merge_unavailable_sources
from shared.tools.base import DataSourceResult


class AnalysisType(StrEnum):
    COMPETITOR = "competitor"
    MARKET = "market"
    LEGAL_LANDSCAPE = "legal_landscape"


class Comparison(BaseModel):
    model_config = ConfigDict(frozen=True)
    dimension: str
    findings: list[str]
    sources: list[str]


class ScopeProposal(BaseModel):
    model_config = ConfigDict(frozen=True)
    analysis_type: AnalysisType
    competitors: list[str] = []
    market: str | None = None
    jurisdiction: str | None = None
    focal_entity: str | None = None


class GatherQueries(BaseModel):
    model_config = ConfigDict(frozen=True)
    source_queries: dict[str, str] = {}


class ComparisonsOutput(BaseModel):
    model_config = ConfigDict(frozen=True)
    comparisons: list[Comparison]


class AnalysisState(BaseAgentState):
    # Loaded using the authenticated actor; never supplied by the model.
    long_term_context: list[str]
    query: str
    analysis_type: AnalysisType | None
    competitors: list[str]
    market: str | None
    jurisdiction: str | None
    focal_entity: str | None
    confirmed_scope: bool
    scope_revision: int
    scope_correction: str | None
    retrieved_results: list[DataSourceResult]
    # Fix: denied/failed/unsupported sources degrade the turn instead of ending it (B116).
    unavailable_sources: Annotated[list[dict], merge_unavailable_sources]
    findings: list[str]
    comparisons: list[Comparison]
    report: str
    response_document: ResponseDocument | None
