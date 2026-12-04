"""Deterministic presenter for the Analysis agent's final CEI UI surface."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

# ADR: delegate to the public build_research_surface, not its private helpers | the document/legacy
# fallback and the B116 availability Callout wiring live there (shared with research/drafting) and
# change independently of this file; depending on the stable public signature avoids drift.
from shared.presenters.cei_ui import build_research_surface
from shared.schemas.cei_ui import CEIUISurface
from shared.schemas.response_blocks import ResponseDocument


def build_analysis_surface(
    text: str,
    *,
    surface_id: str,
    retrieved_results: Sequence[object],
    document: ResponseDocument | None = None,
    unavailable_sources: Sequence[Mapping[str, str]] | None = None,
) -> CEIUISurface:
    """Build the Analysis agent's final surface, reusing the research surface builder (B94/F14/B116)."""
    return build_research_surface(
        text,
        surface_id=surface_id,
        retrieved_results=retrieved_results,
        document=document,
        unavailable_sources=unavailable_sources,
    )
