from unittest.mock import Mock

import pytest

from shared.schemas.citation import SourceType
from shared.tools.base import GatewayUnavailableError
from shared.tools.data_sources.pubmed import PubMedTool
from research import nodes


@pytest.mark.parametrize("direct_mode", [True, False])
def test_deployed_source_never_bypasses_gateway(monkeypatch, direct_mode):
    monkeypatch.setenv("CEI_REQUIRE_TOOL_GATEWAY", "true")
    tool = PubMedTool(direct_mode=direct_mode)
    tool.fetch = Mock()
    with pytest.raises(GatewayUnavailableError):
        tool.invoke(query="test")
    tool.fetch.assert_not_called()


def test_research_degrades_instead_of_dying_on_gateway_unavailable(monkeypatch):
    """Fix: a single unavailable source must no longer kill the whole turn (no direct-mode
    fallback is still asserted above -- this only covers retrieve()'s per-source handling)."""
    tool = Mock(source_type=SourceType.PUBMED)
    tool.invoke.side_effect = GatewayUnavailableError("unavailable")
    monkeypatch.setattr(nodes, "ALL_DATA_SOURCE_TOOLS", [tool])
    response = nodes.retrieve({"query": "test", "triage_plan": None})
    assert response["retrieved_results"] == []
    assert response["unavailable_sources"] == [{"source": "PubMed", "reason": "failed"}]
