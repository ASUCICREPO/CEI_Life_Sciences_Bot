from __future__ import annotations

from shared.config import config
from shared.schemas.citation import SourceType
from shared.tools.base import DataSourceTool
from shared.tools.data_sources.biorxiv import BioRxivTool
from shared.tools.data_sources.chembl import ChEMBLTool
from shared.tools.data_sources.clinical_trials import ClinicalTrialsTool
from shared.tools.data_sources.cms_coverage import CMSCoverageTool
from shared.tools.data_sources.icd10 import ICD10Tool
from shared.tools.data_sources.medrxiv import MedRxivTool
from shared.tools.data_sources.npi_registry import NPIRegistryTool
from shared.tools.data_sources.open_targets import OpenTargetsTool
from shared.tools.data_sources.openfda import OpenFDATool
from shared.tools.data_sources.patentsview import PatentsViewTool
from shared.tools.data_sources.pubchem import PubChemTool
from shared.tools.data_sources.pubmed import PubMedTool

# F4: Gateway target id (also the `cei-tools/src.<id>` scope suffix) -> tool class. The single source of
# truth for scripts/gen_tool_schemas.py and the data-source Lambda tests.
TOOLS_BY_SOURCE_ID: dict[str, type[DataSourceTool]] = {
    "pubmed": PubMedTool,
    "clinicaltrials": ClinicalTrialsTool,
    "biorxiv": BioRxivTool,
    "medrxiv": MedRxivTool,
    "chembl": ChEMBLTool,
    "opentargets": OpenTargetsTool,
    "cmscoverage": CMSCoverageTool,
    "icd10": ICD10Tool,
    "npi": NPIRegistryTool,
    "pubchem": PubChemTool,
    "openfda": OpenFDATool,
    "patentsview": PatentsViewTool,
}

ALL_DATA_SOURCE_TOOLS: list[DataSourceTool] = [
    PubMedTool(direct_mode=config.data_sources_direct_invoke),
    ClinicalTrialsTool(direct_mode=config.data_sources_direct_invoke),
    BioRxivTool(direct_mode=config.data_sources_direct_invoke),
    MedRxivTool(direct_mode=config.data_sources_direct_invoke),
    ChEMBLTool(direct_mode=config.data_sources_direct_invoke),
    OpenTargetsTool(direct_mode=config.data_sources_direct_invoke),
    CMSCoverageTool(direct_mode=config.data_sources_direct_invoke),
    ICD10Tool(direct_mode=config.data_sources_direct_invoke),
    NPIRegistryTool(direct_mode=config.data_sources_direct_invoke),
    PubChemTool(direct_mode=config.data_sources_direct_invoke),
    OpenFDATool(direct_mode=config.data_sources_direct_invoke),
    PatentsViewTool(direct_mode=config.data_sources_direct_invoke),
]


# Human-readable names, reused by research prompts/presenters so one name is never spelled two ways.
_SOURCE_LABELS: dict[SourceType, str] = {
    SourceType.PUBMED: "PubMed",
    SourceType.CLINICAL_TRIALS: "ClinicalTrials.gov",
    SourceType.BIORXIV: "bioRxiv",
    SourceType.MEDRXIV: "medRxiv",
    SourceType.CHEMBL: "ChEMBL",
    SourceType.OPEN_TARGETS: "Open Targets",
    SourceType.CMS_COVERAGE: "CMS Coverage Database",
    SourceType.ICD10: "ICD-10",
    SourceType.NPI_REGISTRY: "NPI Registry",
    SourceType.PUBCHEM: "PubChem",
    SourceType.OPENFDA: "openFDA",
    SourceType.PATENTSVIEW: "USPTO PatentsView",
    SourceType.WEB: "Web search",
    SourceType.ATTACHMENTS: "Attachments",
}

# Fix: nearest-available substitutes tried when a selected/requested source is denied, fails, or
# is not a source we support at all (e.g. Scopus, Embase, UniProt land on these via triage).
SUBSTITUTE_SOURCES: dict[SourceType, tuple[SourceType, ...]] = {
    SourceType.BIORXIV: (SourceType.MEDRXIV, SourceType.PUBMED),
    SourceType.MEDRXIV: (SourceType.BIORXIV, SourceType.PUBMED),
    SourceType.PUBMED: (SourceType.BIORXIV, SourceType.MEDRXIV),
    SourceType.CHEMBL: (SourceType.PUBCHEM, SourceType.OPEN_TARGETS),
    SourceType.PUBCHEM: (SourceType.CHEMBL,),
    SourceType.OPEN_TARGETS: (SourceType.CHEMBL, SourceType.PUBMED),
    SourceType.CLINICAL_TRIALS: (SourceType.PUBMED, SourceType.MEDRXIV),
    SourceType.OPENFDA: (SourceType.CLINICAL_TRIALS, SourceType.PUBMED),
    SourceType.PATENTSVIEW: (SourceType.PUBMED,),
    SourceType.CMS_COVERAGE: (SourceType.ICD10,),
    SourceType.ICD10: (SourceType.CMS_COVERAGE, SourceType.PUBMED),
    SourceType.NPI_REGISTRY: (SourceType.CMS_COVERAGE,),
}


def source_label(source: SourceType) -> str:
    return _SOURCE_LABELS.get(source, source.value)


def all_langchain_tools() -> list:
    tools = [t.as_langchain_tool() for t in ALL_DATA_SOURCE_TOOLS]
    # B44/B86: Web Search is a Gateway built-in connector, not a DataSourceTool subclass (no
    # upstream HTTP fetch of its own) -- added here only, gated on the CDK-set env flag, so this
    # stays the single registry agents could bind from without a nodes.py/graph.py change.
    from shared.tools.web_search import as_langchain_tool as web_search_tool
    from shared.tools.web_search import web_search_enabled

    if web_search_enabled():
        tools.append(web_search_tool())
    return tools
