"""
GridPulse — Ingestion Module
Ingestion boundary contracts and normalization parsers for raw telemetry intake.
"""

from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.ingestion.csv_adapter import (
    CsvColumnMapping,
    CsvIngestionConfig,
    CsvIngestionResult,
    parse_csv_telemetry,
)
from scientific.ingestion.parser import (
    parse_raw_telemetry_batch,
    parse_raw_telemetry_batch_with_issues,
)

__all__ = [
    "RawTelemetryReading",
    "RawTelemetryRecord",
    "RawTelemetryBatch",
    "parse_raw_telemetry_batch",
    "parse_raw_telemetry_batch_with_issues",
    "CsvColumnMapping",
    "CsvIngestionConfig",
    "CsvIngestionResult",
    "parse_csv_telemetry",
]
