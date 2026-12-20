"""Local Tecan file readers."""

from .archive import inspect_archive
from .compare import compare_archives
from .diagnostics import (
    DIAGNOSTIC_SCHEMA_VERSION,
    DiagnosticCode,
    IngestionArchiveError,
    IngestionDiagnostic,
    make_diagnostic,
    sort_diagnostics,
)
from .full_export_readiness import (
    FullExportReadiness,
    IdentifierConflict,
    ReadinessStatus,
    UnresolvedReference,
    resolve_full_export_readiness,
    resolve_manifest_readiness,
)
from .gwl import inspect_gwl
from .pattern_library import (
    mine_script_patterns,
    search_script_patterns,
    summarize_script_patterns,
)
from .project_index import (
    build_project_index,
    find_entity_candidates,
    search_project_index,
    summarize_project_index,
)
from .project_model import (
    CANONICAL_PROJECT_MODEL_SCHEMA_VERSION,
    CanonicalProjectModel,
    InspectionReport,
    SourceProvenance,
    build_completeness_metadata,
    derive_base_worktable_identity,
)
from .scheduler import inspect_scheduler, inspect_scheduler_text
from .script import inspect_xscr
from .task_input import inspect_twl, inspect_twl_text
from .xmlobj import inspect_xml_object
from .zeia_adapters import (
    AdapterMatch,
    ArchiveProbe,
    DetectionResult,
    ZeiaAdapter,
    ZeiaFormatError,
    detect_zeia_format,
    ingest_zeia,
    inspect_canonical_archive,
    probe_zeia,
    resolve_adapter,
)

__all__ = [
    "CANONICAL_PROJECT_MODEL_SCHEMA_VERSION",
    "DIAGNOSTIC_SCHEMA_VERSION",
    "AdapterMatch",
    "ArchiveProbe",
    "CanonicalProjectModel",
    "DetectionResult",
    "DiagnosticCode",
    "FullExportReadiness",
    "IdentifierConflict",
    "IngestionArchiveError",
    "IngestionDiagnostic",
    "InspectionReport",
    "ReadinessStatus",
    "SourceProvenance",
    "UnresolvedReference",
    "ZeiaAdapter",
    "ZeiaFormatError",
    "build_completeness_metadata",
    "build_project_index",
    "compare_archives",
    "derive_base_worktable_identity",
    "detect_zeia_format",
    "find_entity_candidates",
    "ingest_zeia",
    "inspect_archive",
    "inspect_canonical_archive",
    "inspect_gwl",
    "inspect_scheduler",
    "inspect_scheduler_text",
    "inspect_twl",
    "inspect_twl_text",
    "inspect_xml_object",
    "inspect_xscr",
    "make_diagnostic",
    "mine_script_patterns",
    "probe_zeia",
    "resolve_adapter",
    "resolve_full_export_readiness",
    "resolve_manifest_readiness",
    "search_project_index",
    "search_script_patterns",
    "sort_diagnostics",
    "summarize_project_index",
    "summarize_script_patterns",
]
