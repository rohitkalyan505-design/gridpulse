"""
GridPulse — Deterministic Report Contracts (Stage 7D.2)
Provider-independent, immutable, versioned report containers derived strictly
from validated ScientificPipelineResult objects.

Architectural Guarantees:
- Zero wall-clock fallback (caller must supply explicit strict-UTC generation_timestamp).
- Zero evidence upgrades (MEASURED/CALCULATED/MODELED/INFERRED/UNKNOWN preserved).
- Zero fabricated asset metadata, sensor IDs, maintenance history, or storage URLs.
- Storage status explicitly distinguishes IN_MEMORY_GENERATED from durable storage.
- PDF export is NOT implemented and is explicitly disclosed in unsupported_exports.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from scientific.contracts.measurement import _validate_strict_utc_timestamp

REPORT_SCHEMA_VERSION = "gridpulse.report.v1"


class ReportType(str, Enum):
    TRANSFORMER_OPERATIONAL_ASSESSMENT = "TRANSFORMER_OPERATIONAL_ASSESSMENT"
    TELEMETRY_DATA_QUALITY = "TELEMETRY_DATA_QUALITY"
    ANOMALY_ASSESSMENT = "ANOMALY_ASSESSMENT"
    OPERATIONAL_DECISION_SUPPORT = "OPERATIONAL_DECISION_SUPPORT"
    SCIENTIFIC_PIPELINE_EXECUTION = "SCIENTIFIC_PIPELINE_EXECUTION"


class ReportStorageStatus(str, Enum):
    IN_MEMORY_GENERATED = "IN_MEMORY_GENERATED"


class ReportCompletenessStatus(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL_UPSTREAM = "PARTIAL_UPSTREAM"
    INCOMPLETE_LIMIT_EXCEEDED = "INCOMPLETE_LIMIT_EXCEEDED"


class ReportValidationError(ValueError):
    """Raised when report generation receives invalid inputs."""


class ReportLimitExceededError(ValueError):
    """Raised when a report or export exceeds explicit safety limits (never silently truncates)."""


@dataclass(frozen=True)
class ReportExportLimits:
    """Explicit configurable safety ceilings for report generation and exports."""

    max_json_bytes: int = 50 * 1024 * 1024
    max_csv_rows: int = 100_000
    max_html_bytes: int = 10 * 1024 * 1024
    max_html_records_preview: int = 500
    max_critical_events_inline: int = 10_000
    max_critical_issues_inline: int = 10_000

    def __post_init__(self) -> None:
        for fname in (
            "max_json_bytes",
            "max_csv_rows",
            "max_html_bytes",
            "max_html_records_preview",
            "max_critical_events_inline",
            "max_critical_issues_inline",
        ):
            val = getattr(self, fname)
            if isinstance(val, bool) or not isinstance(val, int) or val < 1:
                raise ReportValidationError(f"{fname} must be a non-bool integer >= 1, got {val!r}.")


@dataclass(frozen=True)
class ReportSourceRef:
    """Traceable reference linking a report section to an actual upstream artifact."""

    source_kind: str
    source_id: str
    run_id: Optional[str] = None
    telemetry_digest: Optional[str] = None
    config_digest: Optional[str] = None
    detail: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "run_id": self.run_id,
            "telemetry_digest": self.telemetry_digest,
            "config_digest": self.config_digest,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ReportPayload:
    """Immutable, deterministic, traceable GridPulse engineering report."""

    schema_version: str
    report_id: str
    report_type: ReportType
    storage_status: ReportStorageStatus
    completeness_status: ReportCompletenessStatus
    is_synthetic: bool
    run_id: str
    asset_id: Optional[str]
    generation_timestamp: datetime
    pipeline_version: str
    config_digest: Optional[str]
    telemetry_digest: Optional[str]
    time_window_start: Optional[datetime]
    time_window_end: Optional[datetime]
    stage_statuses: Dict[str, str]
    validation_summary: Optional[Dict[str, Any]]
    evidence_counts: Dict[str, int]
    quality_counts: Dict[str, int]
    issue_counts: Dict[str, int]
    critical_issues: Tuple[Dict[str, Any], ...]
    non_critical_issue_summary: Tuple[Dict[str, Any], ...]
    anomaly_summary: Dict[str, Any]
    critical_anomaly_events: Tuple[Dict[str, Any], ...]
    non_critical_anomaly_events: Tuple[Dict[str, Any], ...]
    decision_summary: Dict[str, Any]
    recommendations: Tuple[Dict[str, Any], ...]
    metrics_summary: Dict[str, Any]
    record_rows: Tuple[Dict[str, Any], ...]
    source_refs: Tuple[ReportSourceRef, ...]
    known_limitations: Tuple[str, ...]
    missing_data_disclosures: Tuple[str, ...]
    requires_human_review: bool = True
    unsupported_exports: Tuple[str, ...] = ("PDF",)
    storage_notice: str = (
        "Generated in memory only. No persistent database or SHA-256 verified blob "
        "storage is configured; no durable artifact URL or database ID exists."
    )

    def __post_init__(self) -> None:
        _validate_strict_utc_timestamp(self.generation_timestamp, "generation_timestamp")
        if not isinstance(self.report_type, ReportType):
            raise ReportValidationError(f"report_type must be a ReportType enum, got {self.report_type!r}.")
        if self.time_window_start is not None:
            _validate_strict_utc_timestamp(self.time_window_start, "time_window_start")
        if self.time_window_end is not None:
            _validate_strict_utc_timestamp(self.time_window_end, "time_window_end")
        if not isinstance(self.is_synthetic, bool):
            raise ReportValidationError("is_synthetic must be a bool.")
        if self.storage_status != ReportStorageStatus.IN_MEMORY_GENERATED:
            raise ReportValidationError("Only IN_MEMORY_GENERATED storage_status is currently supported.")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "report_id": self.report_id,
            "report_type": self.report_type.value,
            "storage_status": self.storage_status.value,
            "storage_notice": self.storage_notice,
            "completeness_status": self.completeness_status.value,
            "is_synthetic": self.is_synthetic,
            "run_id": self.run_id,
            "asset_id": self.asset_id,
            "generation_timestamp": self.generation_timestamp.isoformat(),
            "pipeline_version": self.pipeline_version,
            "config_digest": self.config_digest,
            "telemetry_digest": self.telemetry_digest,
            "time_window_start": self.time_window_start.isoformat() if self.time_window_start else None,
            "time_window_end": self.time_window_end.isoformat() if self.time_window_end else None,
            "requires_human_review": self.requires_human_review,
            "unsupported_exports": list(self.unsupported_exports),
            "stage_statuses": dict(sorted(self.stage_statuses.items())),
            "validation_summary": self.validation_summary,
            "evidence_counts": dict(sorted(self.evidence_counts.items())),
            "quality_counts": dict(sorted(self.quality_counts.items())),
            "issue_counts": dict(sorted(self.issue_counts.items())),
            "critical_issues": list(self.critical_issues),
            "non_critical_issue_summary": list(self.non_critical_issue_summary),
            "anomaly_summary": self.anomaly_summary,
            "critical_anomaly_events": list(self.critical_anomaly_events),
            "non_critical_anomaly_events": list(self.non_critical_anomaly_events),
            "decision_summary": self.decision_summary,
            "recommendations": list(self.recommendations),
            "metrics_summary": self.metrics_summary,
            "record_rows": list(self.record_rows),
            "source_refs": [sr.to_dict() for sr in self.source_refs],
            "known_limitations": list(self.known_limitations),
            "missing_data_disclosures": list(self.missing_data_disclosures),
        }
