"""
GridPulse — Strict Provider-Independent CSV Telemetry Adapter (Stage 7B)
Pure Python standard-library CSV normalization into RawTelemetryBatch(source_format="CSV").

IMPORTANT:
- CSV compatibility is an ingestion capability ONLY; it does not imply live
  connection to any meter, SCADA, AMI, or utility system.
- Column meaning and engineering units are NEVER guessed from headers or magnitudes.
- Host local timezone is NEVER consulted; naive timestamps are rejected unless
  the caller explicitly declares `source_utc_offset`.
- Non-strict mode preserves valid sibling rows and reports stable row-numbered
  ProcessingIssue diagnostics; strict mode fails deterministically with
  TelemetryValidationError.
"""

import codecs
import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import io
import math
import re
from typing import Dict, List, Optional, Set, Tuple, Union
import unicodedata

from scientific.contracts.enums import IssueSeverity
from scientific.contracts.issues import (
    ERR_ASSET_ID_MISMATCH,
    ProcessingIssue,
    TelemetryValidationError,
)
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.validation.rules import (
    ALLOWED_UNITS_BY_TYPE,
    CHANNEL_TAG_ALIASES,
    MeasurementType,
)

STAGE_NAME = "ingestion_csv"

# Fixed concurrency-safe ceiling matching Python's default csv.field_size_limit().
# csv_adapter NEVER mutates process-wide csv.field_size_limit().
# Note: Python's csv.reader limit is measured in Unicode characters;
# CsvIngestionConfig.max_field_bytes is measured in encoded bytes.
SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT = 131_072

_OFFSET_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
_BOOL_LITERALS = frozenset({"true", "false"})
_FIELD_LIMIT_ERR_MARKER = "field larger than field limit"


def _parse_declared_offset(raw: str) -> timezone:
    """Parses an explicit UTC offset declaration (e.g. 'Z', '+00:00', '+05:30', '-04:00')."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("source_utc_offset must be a non-empty string like 'Z' or '+05:30'.")
    cleaned = raw.strip()
    if cleaned in ("Z", "z"):
        return timezone.utc
    m = _OFFSET_RE.fullmatch(cleaned)
    if not m:
        raise ValueError(
            f"source_utc_offset must match 'Z' or '±HH:MM', got {raw!r}."
        )
    sign = 1 if m.group(1) == "+" else -1
    hours = int(m.group(2))
    minutes = int(m.group(3))
    if hours > 23 or minutes > 59:
        raise ValueError(f"source_utc_offset out of range: {raw!r}.")
    return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))


def _resolve_channel_type(channel_tag: str) -> MeasurementType:
    if not isinstance(channel_tag, str) or not channel_tag.strip():
        raise ValueError(f"Mapped channel_tag must be a non-empty string, got {channel_tag!r}.")
    key = channel_tag.strip().lower()
    mtype = CHANNEL_TAG_ALIASES.get(key)
    if mtype is None:
        raise ValueError(
            f"Unsupported channel_tag {channel_tag!r}. Must match a canonical GridPulse "
            "channel tag in CHANNEL_TAG_ALIASES."
        )
    return mtype


def _is_valid_asset_id(value: str) -> bool:
    if not value or value != value.strip():
        return False
    return all(unicodedata.category(ch) not in ("Cc", "Zl", "Zp") for ch in value)


def _encode_str_bounded_strict(
    raw_text: str,
    encoding: str,
    max_bytes: int,
) -> Tuple[Optional[bytes], Optional[str], Optional[str]]:
    """
    Incrementally encodes a Python str with strict error handling while enforcing
    max_bytes BEFORE allocating an unbounded encoded buffer.
    """
    try:
        encoder = codecs.getincrementalencoder(encoding)(errors="strict")
    except LookupError as ex:
        return None, "ERR_CSV_ENCODING", f"Unsupported CSV encoding {encoding!r}: {ex}"

    chunk_chars = max(1, min(16_384, max_bytes))
    chunks: List[bytes] = []
    total_bytes = 0
    text_len = len(raw_text)

    if text_len == 0:
        return b"", None, None

    try:
        pos = 0
        while pos < text_len:
            end = pos + chunk_chars
            is_final = end >= text_len
            encoded = encoder.encode(raw_text[pos:end], final=is_final)
            total_bytes += len(encoded)
            if total_bytes > max_bytes:
                return (
                    None,
                    "ERR_CSV_BYTE_LIMIT_EXCEEDED",
                    f"CSV input exceeds max_input_bytes ({max_bytes} bytes).",
                )
            if encoded:
                chunks.append(encoded)
            pos = end
    except UnicodeEncodeError as ex:
        return (
            None,
            "ERR_CSV_ENCODING",
            f"CSV input failed strict {encoding} encoding: {ex}",
        )

    return b"".join(chunks), None, None


def _is_csv_field_limit_error(exc: csv.Error) -> bool:
    return _FIELD_LIMIT_ERR_MARKER in str(exc).lower()


def _format_line_span(phys_start: int, phys_end: int) -> str:
    if phys_end > phys_start:
        return f"lines {phys_start}-{phys_end}"
    return f"line {phys_start}"


def _parse_csv_numeric(raw_val: str) -> Tuple[Optional[float], Optional[str]]:
    """
    Strictly parses a CSV numeric cell.
    - Empty string -> None (missing observation).
    - Rejects booleans ('true'/'false'), NaN, Inf, -Inf, and non-numeric strings.
    """
    cleaned = raw_val.strip()
    if cleaned == "":
        return None, None
    if cleaned.lower() in _BOOL_LITERALS:
        return None, f"Boolean literal {raw_val!r} is not a valid numeric measurement."
    try:
        num = float(cleaned)
    except ValueError:
        return None, f"Non-numeric measurement value {raw_val!r}."
    if not math.isfinite(num):
        return None, f"Non-finite measurement value {raw_val!r} is rejected."
    return num, None


def _parse_csv_timestamp(
    raw_ts: str,
    declared_tz: Optional[timezone],
) -> Tuple[Optional[datetime], Optional[str], Optional[str]]:
    cleaned = raw_ts.strip()
    if not cleaned:
        return None, "ERR_MISSING_TIMESTAMP", "Timestamp cell is empty."
    iso = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as ex:
        return None, "ERR_MALFORMED_TIMESTAMP", f"Malformed ISO-8601 timestamp {raw_ts!r}: {ex}"

    if dt.tzinfo is None:
        if declared_tz is None:
            return (
                None,
                "ERR_TIMEZONE_NAIVE",
                f"Naive timestamp {raw_ts!r} rejected; supply explicit UTC or declare source_utc_offset.",
            )
        dt = dt.replace(tzinfo=declared_tz).astimezone(timezone.utc)
        return dt, None, None

    offset = dt.utcoffset()
    if offset is None:
        return None, "ERR_TIMEZONE_NAIVE", f"Timestamp {raw_ts!r} has indeterminate timezone offset."
    if offset != timedelta(0):
        if declared_tz is None:
            return (
                None,
                "ERR_NON_UTC_TIMESTAMP",
                f"Non-UTC timestamp {raw_ts!r} rejected without explicit source_utc_offset declaration.",
            )
        expected_offset = declared_tz.utcoffset(dt)
        if offset != expected_offset:
            return (
                None,
                "ERR_NON_UTC_TIMESTAMP",
                f"Timestamp offset {offset} does not match declared source_utc_offset {expected_offset}.",
            )
        dt = dt.astimezone(timezone.utc)
        return dt, None, None

    return dt.astimezone(timezone.utc), None, None


@dataclass(frozen=True)
class CsvColumnMapping:
    """Explicit caller-supplied column and unit mapping for CSV telemetry."""

    asset_id_column: str
    timestamp_column: str
    measurement_columns: Dict[str, str]
    unit_map: Dict[str, str]
    sensor_id_columns: Dict[str, str] = field(default_factory=dict)
    status_flag_columns: Dict[str, str] = field(default_factory=dict)
    default_sensor_ids: Dict[str, str] = field(default_factory=dict)
    source_utc_offset: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.asset_id_column, str) or not self.asset_id_column.strip():
            raise ValueError("asset_id_column must be a non-empty string.")
        if not isinstance(self.timestamp_column, str) or not self.timestamp_column.strip():
            raise ValueError("timestamp_column must be a non-empty string.")
        if not isinstance(self.measurement_columns, dict) or not self.measurement_columns:
            raise ValueError("measurement_columns must be a non-empty dict of {csv_col: channel_tag}.")
        if not isinstance(self.unit_map, dict):
            raise ValueError("unit_map must be a dict of {csv_col: unit}.")

        if self.source_utc_offset is not None:
            _parse_declared_offset(self.source_utc_offset)

        reserved = {self.asset_id_column, self.timestamp_column}
        seen_tags: Set[str] = set()
        for col, tag in self.measurement_columns.items():
            if not isinstance(col, str) or not col.strip():
                raise ValueError("Every measurement_columns key must be a non-empty column name.")
            if col in reserved:
                raise ValueError(f"Column {col!r} cannot be mapped as both identifier and measurement.")
            mtype = _resolve_channel_type(tag)
            norm_tag = tag.strip().lower()
            if norm_tag in seen_tags:
                raise ValueError(f"Ambiguous duplicate channel_tag mapping for {tag!r}.")
            seen_tags.add(norm_tag)

            if col not in self.unit_map:
                raise ValueError(f"Missing explicit unit declaration in unit_map for column {col!r}.")
            unit = self.unit_map[col]
            if not isinstance(unit, str) or not unit.strip():
                raise ValueError(f"Unit for column {col!r} must be a non-empty string.")
            clean_unit = unit.strip()
            allowed = ALLOWED_UNITS_BY_TYPE.get(mtype, set())
            if clean_unit not in allowed:
                raise ValueError(
                    f"Unsupported unit {clean_unit!r} for column {col!r} (channel {tag!r}, "
                    f"type {mtype.value}). Allowed units: {sorted(allowed)}."
                )

        extra_units = sorted(set(self.unit_map.keys()) - set(self.measurement_columns.keys()))
        if extra_units:
            raise ValueError(f"unit_map contains unmapped column(s): {', '.join(extra_units)}.")

        for opt_name, opt_map in (
            ("sensor_id_columns", self.sensor_id_columns),
            ("status_flag_columns", self.status_flag_columns),
            ("default_sensor_ids", self.default_sensor_ids),
        ):
            if not isinstance(opt_map, dict):
                raise ValueError(f"{opt_name} must be a dict.")
            for col, val in opt_map.items():
                if col not in self.measurement_columns:
                    raise ValueError(f"{opt_name} references unmapped measurement column {col!r}.")
                if not isinstance(val, str) or not val.strip():
                    raise ValueError(f"{opt_name}[{col!r}] must be a non-empty string.")


@dataclass(frozen=True)
class CsvIngestionConfig:
    """Explicit safety limits and validation policy for CSV ingestion."""

    nominal_interval_seconds: float
    strict: bool = False
    strict_headers: bool = True
    max_input_bytes: int = 10 * 1024 * 1024
    max_rows: int = 50_000
    max_field_bytes: int = 4_096
    expected_asset_id: Optional[str] = None
    delimiter: str = ","
    encoding: str = "utf-8"

    def __post_init__(self) -> None:
        if (
            isinstance(self.nominal_interval_seconds, bool)
            or not isinstance(self.nominal_interval_seconds, (int, float))
            or not math.isfinite(float(self.nominal_interval_seconds))
            or float(self.nominal_interval_seconds) <= 0.0
        ):
            raise ValueError("nominal_interval_seconds must be a strictly positive finite number.")
        for bname in ("strict", "strict_headers"):
            if not isinstance(getattr(self, bname), bool):
                raise ValueError(f"{bname} must be a bool.")
        for iname in ("max_input_bytes", "max_rows", "max_field_bytes"):
            val = getattr(self, iname)
            if isinstance(val, bool) or not isinstance(val, int) or val < 1:
                raise ValueError(f"{iname} must be an integer >= 1.")
        if self.max_field_bytes > SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT:
            raise ValueError(
                f"max_field_bytes ({self.max_field_bytes}) exceeds the supported "
                f"concurrency-safe CSV parser ceiling ({SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT} chars). "
                "Global csv.field_size_limit() is intentionally not mutated."
            )
        if self.expected_asset_id is not None and (
            not isinstance(self.expected_asset_id, str) or not _is_valid_asset_id(self.expected_asset_id)
        ):
            raise ValueError("expected_asset_id must be a trimmed non-empty string or None.")
        if not isinstance(self.delimiter, str) or len(self.delimiter) != 1:
            raise ValueError("delimiter must be a single character.")
        if not isinstance(self.encoding, str) or not self.encoding.strip():
            raise ValueError("encoding must be a non-empty string.")
        try:
            codecs.lookup(self.encoding)
        except LookupError as ex:
            raise ValueError(f"Unsupported encoding {self.encoding!r}.") from ex


@dataclass(frozen=True)
class CsvIngestionResult:
    """Structured output of CSV telemetry ingestion preserving source digest and diagnostics."""

    batch: Optional[RawTelemetryBatch]
    issues: List[ProcessingIssue]
    raw_source_sha256: str
    rows_processed: int
    rows_accepted: int
    rows_rejected: int
    unmapped_headers: Tuple[str, ...] = ()


def _record_issue(
    issues: List[ProcessingIssue],
    code: str,
    message: str,
    field_name: str,
    severity: IssueSeverity = IssueSeverity.CRITICAL,
    timestamp: Optional[datetime] = None,
) -> None:
    issues.append(
        ProcessingIssue(
            stage=STAGE_NAME,
            severity=severity,
            code=code,
            message=message,
            field_name=field_name,
            timestamp=timestamp,
        )
    )


def parse_csv_telemetry(
    raw_csv: Union[str, bytes],
    mapping: CsvColumnMapping,
    config: CsvIngestionConfig,
) -> CsvIngestionResult:
    """
    Strictly parses CSV telemetry into RawTelemetryBatch(source_format="CSV")
    using only Python standard library components.
    """
    if not isinstance(mapping, CsvColumnMapping):
        raise TypeError("mapping must be a CsvColumnMapping instance.")
    if not isinstance(config, CsvIngestionConfig):
        raise TypeError("config must be a CsvIngestionConfig instance.")

    active_csv_limit = csv.field_size_limit()
    if config.max_field_bytes > active_csv_limit:
        raise ValueError(
            f"max_field_bytes ({config.max_field_bytes}) exceeds active process "
            f"csv.field_size_limit() ({active_csv_limit} chars). "
            "Global csv.field_size_limit() is intentionally not mutated."
        )

    issues: List[ProcessingIssue] = []

    if isinstance(raw_csv, bytes):
        raw_bytes = raw_csv
        source_sha = hashlib.sha256(raw_bytes).hexdigest()
        if len(raw_bytes) > config.max_input_bytes:
            msg = (
                f"CSV input size ({len(raw_bytes)} bytes) exceeds "
                f"max_input_bytes ({config.max_input_bytes})."
            )
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_CSV_BYTE_LIMIT_EXCEEDED", msg, "raw_csv")
            return CsvIngestionResult(
                batch=None,
                issues=issues,
                raw_source_sha256=source_sha,
                rows_processed=0,
                rows_accepted=0,
                rows_rejected=0,
            )
    elif isinstance(raw_csv, str):
        encoded_bytes, enc_code, enc_msg = _encode_str_bounded_strict(
            raw_csv,
            config.encoding,
            config.max_input_bytes,
        )
        if enc_msg is not None or encoded_bytes is None:
            if config.strict:
                raise TelemetryValidationError(enc_msg or "CSV encoding failed.")
            _record_issue(issues, enc_code or "ERR_CSV_ENCODING", enc_msg or "CSV encoding failed.", "raw_csv")
            return CsvIngestionResult(
                batch=None,
                issues=issues,
                raw_source_sha256=hashlib.sha256(b"").hexdigest(),
                rows_processed=0,
                rows_accepted=0,
                rows_rejected=0,
            )
        raw_bytes = encoded_bytes
        source_sha = hashlib.sha256(raw_bytes).hexdigest()
    else:
        msg = f"CSV input must be str or bytes, got {type(raw_csv).__name__}."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_INVALID_CSV_INPUT", msg, "raw_csv")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=hashlib.sha256(b"").hexdigest(),
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    if len(raw_bytes) == 0:
        msg = "CSV input is empty."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_EMPTY_CSV", msg, "raw_csv")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    try:
        text = raw_bytes.decode(config.encoding, errors="strict")
    except UnicodeDecodeError as ex:
        msg = f"CSV input failed strict {config.encoding} decoding: {ex}"
        if config.strict:
            raise TelemetryValidationError(msg) from ex
        _record_issue(issues, "ERR_CSV_ENCODING", msg, "raw_csv")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    # Strip at most one leading UTF-8 BOM while preserving raw_source_sha256 of the original bytes.
    if codecs.lookup(config.encoding).name == "utf-8" and text.startswith("\ufeff"):
        text = text[1:]

    if not text.strip():
        msg = "CSV input contains only whitespace."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_EMPTY_CSV", msg, "raw_csv")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    declared_tz = (
        _parse_declared_offset(mapping.source_utc_offset)
        if mapping.source_utc_offset is not None
        else None
    )

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=config.delimiter, strict=True)
    try:
        headers = next(reader)
    except StopIteration:
        msg = "CSV header row is missing."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_EMPTY_CSV", msg, "header")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )
    except csv.Error as ex:
        if _is_csv_field_limit_error(ex):
            msg = (
                f"Header row exceeds max_field_bytes ({config.max_field_bytes} bytes; "
                f"parser ceiling {active_csv_limit} chars): {ex}"
            )
            err_code = "ERR_CSV_FIELD_TOO_LARGE"
        else:
            msg = f"Malformed CSV header row: {ex}"
            err_code = "ERR_MALFORMED_CSV"
        if config.strict:
            raise TelemetryValidationError(msg) from ex
        _record_issue(issues, err_code, msg, "header")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    # Check empty/blank headers, oversized header fields & duplicate headers
    seen_headers: Set[str] = set()
    dup_headers: List[str] = []
    for h_idx, h in enumerate(headers):
        if len(h.encode(config.encoding, errors="strict")) > config.max_field_bytes:
            msg = f"Header column {h_idx} exceeds max_field_bytes ({config.max_field_bytes})."
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_CSV_FIELD_TOO_LARGE", msg, f"header[{h_idx}]")
            return CsvIngestionResult(
                batch=None,
                issues=issues,
                raw_source_sha256=source_sha,
                rows_processed=0,
                rows_accepted=0,
                rows_rejected=0,
            )
        if not h.strip():
            msg = f"Empty or whitespace-only CSV header at column {h_idx} is rejected."
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_EMPTY_CSV_HEADER", msg, f"header[{h_idx}]")
            return CsvIngestionResult(
                batch=None,
                issues=issues,
                raw_source_sha256=source_sha,
                rows_processed=0,
                rows_accepted=0,
                rows_rejected=0,
            )
        if h in seen_headers:
            dup_headers.append(h)
        seen_headers.add(h)

    if dup_headers:
        msg = f"Duplicate CSV header(s) detected: {', '.join(sorted(set(dup_headers)))}."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_DUPLICATE_CSV_HEADERS", msg, "header")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    required_cols: Set[str] = {mapping.asset_id_column, mapping.timestamp_column}
    required_cols.update(mapping.measurement_columns.keys())
    required_cols.update(mapping.sensor_id_columns.values())
    required_cols.update(mapping.status_flag_columns.values())

    missing_cols = sorted(required_cols - seen_headers)
    if missing_cols:
        msg = f"Missing required CSV column(s): {', '.join(missing_cols)}."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_MISSING_CSV_COLUMNS", msg, "header")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
        )

    unmapped = tuple(sorted(seen_headers - required_cols))
    if unmapped and config.strict_headers:
        msg = f"Unmapped CSV header(s) rejected in strict_headers mode: {', '.join(unmapped)}."
        if config.strict:
            raise TelemetryValidationError(msg)
        _record_issue(issues, "ERR_UNMAPPED_CSV_HEADERS", msg, "header")
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=0,
            rows_accepted=0,
            rows_rejected=0,
            unmapped_headers=unmapped,
        )

    header_index: Dict[str, int] = {h: idx for idx, h in enumerate(headers)}
    expected_col_count = len(headers)

    records: List[RawTelemetryRecord] = []
    batch_asset_id: Optional[str] = config.expected_asset_id
    rows_processed = 0
    rows_rejected = 0

    row_num = 1  # Logical CSV record number: header is 1; first data record is 2.
    while True:
        phys_start = reader.line_num + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as ex:
            row_num += 1
            rows_processed += 1
            rows_rejected += 1
            phys_end = max(phys_start, reader.line_num)
            span = _format_line_span(phys_start, phys_end)
            if _is_csv_field_limit_error(ex):
                msg = (
                    f"Record {row_num} ({span}) exceeds max_field_bytes "
                    f"({config.max_field_bytes} bytes; parser ceiling {active_csv_limit} chars): {ex}"
                )
                err_code = "ERR_CSV_FIELD_TOO_LARGE"
            else:
                msg = f"Malformed CSV quoting/syntax at record {row_num} ({span}): {ex}"
                err_code = "ERR_MALFORMED_CSV"
            if config.strict:
                raise TelemetryValidationError(msg) from ex
            _record_issue(issues, err_code, msg, f"row[{row_num}]")
            continue

        phys_end = max(phys_start, reader.line_num)
        span = _format_line_span(phys_start, phys_end)
        row_num += 1
        rows_processed += 1

        if rows_processed > config.max_rows:
            msg = f"CSV row count exceeds max_rows ({config.max_rows}) at record {row_num} ({span})."
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_CSV_ROW_LIMIT_EXCEEDED", msg, f"row[{row_num}]")
            return CsvIngestionResult(
                batch=None,
                issues=issues,
                raw_source_sha256=source_sha,
                rows_processed=rows_processed,
                rows_accepted=len(records),
                rows_rejected=rows_rejected,
                unmapped_headers=unmapped,
            )

        if len(row) != expected_col_count:
            rows_rejected += 1
            msg = (
                f"Record {row_num} ({span}) has {len(row)} column(s), expected {expected_col_count}."
            )
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_CSV_COLUMN_COUNT_MISMATCH", msg, f"row[{row_num}]")
            continue

        oversized_col: Optional[int] = None
        for c_idx, cell in enumerate(row):
            if len(cell.encode(config.encoding, errors="strict")) > config.max_field_bytes:
                oversized_col = c_idx
                break
        if oversized_col is not None:
            rows_rejected += 1
            msg = (
                f"Record {row_num} ({span}) column {oversized_col} exceeds "
                f"max_field_bytes ({config.max_field_bytes})."
            )
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(
                issues,
                "ERR_CSV_FIELD_TOO_LARGE",
                msg,
                f"row[{row_num}].col[{oversized_col}]",
            )
            continue

        raw_asset_id = row[header_index[mapping.asset_id_column]].strip()
        if not _is_valid_asset_id(raw_asset_id):
            rows_rejected += 1
            msg = f"Record {row_num} ({span}) has missing or invalid asset_id {raw_asset_id!r}."
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(
                issues,
                "ERR_INVALID_ASSET_ID",
                msg,
                f"row[{row_num}].{mapping.asset_id_column}",
            )
            continue

        if batch_asset_id is None:
            batch_asset_id = raw_asset_id
        elif raw_asset_id != batch_asset_id:
            rows_rejected += 1
            msg = (
                f"Record {row_num} ({span}) asset_id {raw_asset_id!r} conflicts with batch asset_id "
                f"{batch_asset_id!r}; mixed-asset CSV batches are rejected."
            )
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(
                issues,
                ERR_ASSET_ID_MISMATCH,
                msg,
                f"row[{row_num}].{mapping.asset_id_column}",
            )
            continue

        raw_ts = row[header_index[mapping.timestamp_column]]
        parsed_ts, ts_code, ts_err = _parse_csv_timestamp(raw_ts, declared_tz)
        if ts_err is not None or parsed_ts is None:
            rows_rejected += 1
            msg = f"Record {row_num} ({span}): {ts_err}"
            if config.strict:
                raise TelemetryValidationError(msg)
            _record_issue(
                issues,
                ts_code or "ERR_MALFORMED_TIMESTAMP",
                msg,
                f"row[{row_num}].{mapping.timestamp_column}",
            )
            continue

        readings: List[RawTelemetryReading] = []
        row_had_reading_error = False
        for col_name, channel_tag in mapping.measurement_columns.items():
            raw_cell = row[header_index[col_name]]
            num_val, num_err = _parse_csv_numeric(raw_cell)
            if num_err is not None:
                row_had_reading_error = True
                msg = f"Record {row_num} ({span}) column {col_name!r}: {num_err}"
                if config.strict:
                    raise TelemetryValidationError(msg)
                _record_issue(
                    issues,
                    "ERR_INVALID_NUMERIC",
                    msg,
                    f"row[{row_num}].{col_name}",
                    severity=IssueSeverity.WARNING,
                    timestamp=parsed_ts,
                )
                continue

            sensor_id: Optional[str] = None
            if col_name in mapping.sensor_id_columns:
                scol = mapping.sensor_id_columns[col_name]
                sval = row[header_index[scol]].strip()
                sensor_id = sval if sval else None
            elif col_name in mapping.default_sensor_ids:
                sensor_id = mapping.default_sensor_ids[col_name].strip()

            status_flag: Optional[str] = None
            if col_name in mapping.status_flag_columns:
                fcol = mapping.status_flag_columns[col_name]
                fval = row[header_index[fcol]].strip()
                status_flag = fval if fval else None

            readings.append(
                RawTelemetryReading(
                    channel_tag=channel_tag.strip(),
                    raw_value=num_val,
                    source_unit=mapping.unit_map[col_name].strip(),
                    timestamp=parsed_ts,
                    sensor_id=sensor_id,
                    raw_status_flag=status_flag,
                )
            )

        if row_had_reading_error and not readings:
            rows_rejected += 1
            continue

        records.append(
            RawTelemetryRecord(
                asset_id=raw_asset_id,
                timestamp=parsed_ts,
                readings=readings,
                metadata={
                    "csv_row_number": row_num,
                    "csv_physical_line": phys_start,
                    "source_sha256": source_sha,
                },
            )
        )

    if not records or batch_asset_id is None:
        return CsvIngestionResult(
            batch=None,
            issues=issues,
            raw_source_sha256=source_sha,
            rows_processed=rows_processed,
            rows_accepted=0,
            rows_rejected=rows_rejected,
            unmapped_headers=unmapped,
        )

    batch = RawTelemetryBatch(
        asset_id=batch_asset_id,
        nominal_interval_seconds=float(config.nominal_interval_seconds),
        records=records,
        source_format="CSV",
    )
    return CsvIngestionResult(
        batch=batch,
        issues=issues,
        raw_source_sha256=source_sha,
        rows_processed=rows_processed,
        rows_accepted=len(records),
        rows_rejected=rows_rejected,
        unmapped_headers=unmapped,
    )
