"""
GridPulse — Ingestion Module Parser
Boundary parser for normalizing raw electrical telemetry payloads into RawTelemetryBatch.
Operates purely in-memory with zero external network or database dependencies.

Rejection Granularity Policy (non-strict mode):
- Batch-level defects (non-dict payload, missing/invalid asset_id, invalid
  nominal_interval_seconds, missing/non-list records): whole batch rejected
  (returns (None, issues) from parse_raw_telemetry_batch_with_issues).
- Record-level defects (non-dict record, missing/malformed/naive/non-UTC record
  timestamp, non-list readings): only that record is rejected; valid sibling
  records are preserved.
- Reading-level defects (non-dict reading, missing/invalid channel_tag,
  malformed/naive/non-UTC reading timestamp, invalid raw_value): only that
  reading is rejected; valid sibling readings within the record are preserved.
- No wall-clock fallbacks, no silent UTC attachment to naive timestamps, and no
  silent substitution of record_ts when an explicit reading timestamp is invalid.
"""

from datetime import datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Optional, Tuple, Union

from scientific.contracts.enums import IssueSeverity
from scientific.contracts.issues import ProcessingIssue, TelemetryValidationError
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)

STAGE_NAME = "ingestion"


def _parse_strict_utc_timestamp(
    raw_ts: Any,
    context: str,
) -> Tuple[Optional[datetime], Optional[str], Optional[str]]:
    """
    Parses a raw timestamp (datetime or ISO-8601 string) strictly as UTC (offset == 0).

    Returns:
        (parsed_utc_datetime, error_code, error_message)
    """
    if isinstance(raw_ts, datetime):
        dt = raw_ts
    elif isinstance(raw_ts, str):
        cleaned = raw_ts.strip()
        if not cleaned:
            return None, "ERR_MALFORMED_TIMESTAMP", f"Malformed empty timestamp string in {context}."
        if cleaned.endswith(("Z", "z")):
            cleaned = cleaned[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(cleaned)
        except ValueError as ex:
            return None, "ERR_MALFORMED_TIMESTAMP", f"Malformed timestamp '{raw_ts}' in {context}: {ex}"
    else:
        return (
            None,
            "ERR_INVALID_TIMESTAMP_TYPE",
            f"Invalid timestamp type '{type(raw_ts).__name__}' in {context}; expected ISO-8601 UTC string or datetime.",
        )

    if dt.tzinfo is None:
        return (
            None,
            "ERR_TIMEZONE_NAIVE",
            f"{context} has timezone-naive timestamp '{raw_ts}'. Must be timezone-aware strictly UTC (offset +00:00).",
        )

    offset = dt.tzinfo.utcoffset(dt)
    if offset is None or offset != timedelta(0):
        return (
            None,
            "ERR_NON_UTC_TIMESTAMP",
            f"{context} has non-UTC timestamp '{raw_ts}' (offset {offset!r}). Must be strictly UTC (offset +00:00).",
        )

    return dt.astimezone(timezone.utc), None, None


def _parse_nominal_interval(raw_interval: Any) -> Tuple[Optional[Union[int, float]], Optional[str]]:
    """Validates nominal_interval_seconds as a strictly positive finite number (non-bool)."""
    if isinstance(raw_interval, bool) or not isinstance(raw_interval, (int, float)):
        return (
            None,
            f"'nominal_interval_seconds' must be a strictly positive finite number (not bool), got {raw_interval!r}.",
        )
    try:
        numeric = float(raw_interval)
    except OverflowError:
        return (
            None,
            f"'nominal_interval_seconds' must be finite, got {raw_interval!r}.",
        )
    if not math.isfinite(numeric) or numeric <= 0.0:
        return (
            None,
            f"'nominal_interval_seconds' must be a strictly positive finite number, got {raw_interval!r}.",
        )
    return raw_interval, None


def _parse_raw_numeric(
    raw_val: Any,
    context: str,
) -> Tuple[Optional[float], Optional[str]]:
    """
    Converts a raw telemetry reading value to a finite float or None (if genuinely missing).

    Rejects booleans, NaN, +/- Infinity, invalid numeric strings, and unsupported types.
    Permits legitimate finite positive, zero, and negative values (domain rules live downstream).
    """
    if raw_val is None:
        return None, None
    if isinstance(raw_val, bool):
        return None, f"Invalid boolean numeric value {raw_val!r} in {context}."
    if isinstance(raw_val, (int, float)):
        try:
            numeric = float(raw_val)
        except OverflowError:
            return None, f"Non-finite numeric value {raw_val!r} in {context}."
        if not math.isfinite(numeric):
            return None, f"Non-finite numeric value {raw_val!r} in {context}."
        return numeric, None
    if isinstance(raw_val, str):
        cleaned = raw_val.strip()
        if not cleaned:
            return None, f"Invalid empty numeric string in {context}."
        try:
            numeric = float(cleaned)
        except ValueError as ex:
            return None, f"Invalid numeric value '{raw_val}' in {context}: {ex}"
        if not math.isfinite(numeric):
            return None, f"Non-finite numeric value '{raw_val}' in {context}."
        return numeric, None
    return (
        None,
        f"Unsupported numeric value type '{type(raw_val).__name__}' in {context}.",
    )


def _record_issue(
    issues: List[ProcessingIssue],
    code: str,
    message: str,
    field_name: str,
    timestamp: Optional[datetime] = None,
    severity: IssueSeverity = IssueSeverity.CRITICAL,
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


def _parse_batch_internal(
    payload: Dict[str, Any],
    strict: bool,
    raise_on_batch_error: bool,
) -> Tuple[Optional[RawTelemetryBatch], List[ProcessingIssue]]:
    issues: List[ProcessingIssue] = []

    def _fail_batch(code: str, message: str, field_name: str) -> Tuple[Optional[RawTelemetryBatch], List[ProcessingIssue]]:
        _record_issue(issues, code=code, message=message, field_name=field_name, timestamp=None)
        if strict or raise_on_batch_error:
            raise TelemetryValidationError(message)
        return None, issues

    if not isinstance(payload, dict):
        return _fail_batch(
            code="ERR_INVALID_PAYLOAD",
            message=f"Payload must be a dictionary, got {type(payload).__name__}.",
            field_name="payload",
        )

    asset_id = payload.get("asset_id")
    if not asset_id or not isinstance(asset_id, str) or not asset_id.strip():
        return _fail_batch(
            code="ERR_INVALID_ASSET_ID",
            message="Missing or invalid 'asset_id' in raw telemetry payload.",
            field_name="asset_id",
        )

    raw_interval = payload["nominal_interval_seconds"] if "nominal_interval_seconds" in payload else 60
    nominal_interval, interval_err = _parse_nominal_interval(raw_interval)
    if interval_err is not None or nominal_interval is None:
        return _fail_batch(
            code="ERR_INVALID_NOMINAL_INTERVAL",
            message=interval_err or "Invalid 'nominal_interval_seconds'.",
            field_name="nominal_interval_seconds",
        )

    raw_records = payload.get("records")
    if raw_records is None or not isinstance(raw_records, list):
        return _fail_batch(
            code="ERR_INVALID_RECORDS",
            message="Payload must contain a 'records' list.",
            field_name="records",
        )

    parsed_records: List[RawTelemetryRecord] = []

    for idx, rec_dict in enumerate(raw_records):
        rec_field = f"records[{idx}]"
        if not isinstance(rec_dict, dict):
            msg = f"Record at index {idx} must be a dictionary."
            if strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_INVALID_RECORD", msg, rec_field)
            continue

        if "timestamp" not in rec_dict or rec_dict.get("timestamp") is None:
            msg = f"Missing 'timestamp' in record {idx}."
            if strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_MISSING_TIMESTAMP", msg, f"{rec_field}.timestamp")
            continue

        raw_ts = rec_dict["timestamp"]
        record_ts, ts_code, ts_msg = _parse_strict_utc_timestamp(raw_ts, f"record {idx}")
        if ts_msg is not None or record_ts is None:
            if strict:
                raise TelemetryValidationError(ts_msg or f"Invalid timestamp in record {idx}.")
            _record_issue(issues, ts_code or "ERR_MALFORMED_TIMESTAMP", ts_msg or "Invalid record timestamp.", f"{rec_field}.timestamp")
            continue

        readings_list: List[RawTelemetryReading] = []
        raw_readings = rec_dict.get("readings", [])
        if not isinstance(raw_readings, list):
            msg = f"'readings' in record {idx} must be a list."
            if strict:
                raise TelemetryValidationError(msg)
            _record_issue(issues, "ERR_INVALID_READINGS", msg, f"{rec_field}.readings", timestamp=record_ts)
            continue

        for r_idx, r_dict in enumerate(raw_readings):
            r_field = f"{rec_field}.readings[{r_idx}]"
            if not isinstance(r_dict, dict):
                msg = f"Reading at index {r_idx} in record {idx} must be a dictionary."
                if strict:
                    raise TelemetryValidationError(msg)
                _record_issue(issues, "ERR_INVALID_READING", msg, r_field, timestamp=record_ts)
                continue

            channel_tag = r_dict.get("channel_tag")
            if not channel_tag or not isinstance(channel_tag, str) or not channel_tag.strip():
                msg = f"Reading {r_idx} in record {idx} is missing 'channel_tag'."
                if strict:
                    raise TelemetryValidationError(msg)
                _record_issue(issues, "ERR_MISSING_CHANNEL_TAG", msg, f"{r_field}.channel_tag", timestamp=record_ts)
                continue

            clean_tag = channel_tag.strip()
            r_context = f"reading {r_idx} (channel '{clean_tag}') in record {idx}"

            # Validate explicit reading timestamp before inheriting record_ts;
            # never silently fall back to record_ts when an explicit timestamp is invalid.
            reading_ts: datetime = record_ts
            if "timestamp" in r_dict and r_dict["timestamp"] is not None:
                parsed_r_ts, r_ts_code, r_ts_msg = _parse_strict_utc_timestamp(
                    r_dict["timestamp"], r_context
                )
                if r_ts_msg is not None or parsed_r_ts is None:
                    if strict:
                        raise TelemetryValidationError(r_ts_msg or f"Invalid timestamp in {r_context}.")
                    _record_issue(
                        issues,
                        r_ts_code or "ERR_MALFORMED_TIMESTAMP",
                        r_ts_msg or f"Invalid timestamp in {r_context}.",
                        f"{r_field}.timestamp",
                        timestamp=None,
                    )
                    continue
                reading_ts = parsed_r_ts

            raw_val = r_dict.get("raw_value")
            numeric_val, num_err = _parse_raw_numeric(raw_val, r_context)
            if num_err is not None:
                if strict:
                    raise TelemetryValidationError(num_err)
                _record_issue(
                    issues,
                    "ERR_INVALID_NUMERIC",
                    num_err,
                    f"{r_field}.raw_value",
                    timestamp=reading_ts,
                )
                continue

            source_unit = r_dict.get("source_unit", "")
            if source_unit is None:
                source_unit = ""
            elif not isinstance(source_unit, str):
                source_unit = str(source_unit)

            readings_list.append(
                RawTelemetryReading(
                    channel_tag=clean_tag,
                    raw_value=numeric_val,
                    source_unit=source_unit.strip(),
                    timestamp=reading_ts,
                    sensor_id=r_dict.get("sensor_id"),
                    raw_status_flag=r_dict.get("raw_status_flag"),
                )
            )

        parsed_records.append(
            RawTelemetryRecord(
                asset_id=asset_id,
                timestamp=record_ts,
                readings=readings_list,
                metadata=rec_dict.get("metadata", {}),
            )
        )

    batch = RawTelemetryBatch(
        asset_id=asset_id,
        nominal_interval_seconds=nominal_interval,
        records=parsed_records,
        source_format=payload.get("source_format", "JSON"),
        ingestion_timestamp=None,
    )
    return batch, issues


def parse_raw_telemetry_batch_with_issues(
    payload: Dict[str, Any],
    strict: bool = False,
) -> Tuple[Optional[RawTelemetryBatch], List[ProcessingIssue]]:
    """
    Parses a raw structured dictionary payload into a RawTelemetryBatch alongside
    structured ProcessingIssue diagnostics for every rejected batch, record, or reading.

    - In strict mode (strict=True), raises TelemetryValidationError on the first error.
    - In non-strict mode (strict=False), preserves valid records/readings and returns
      structured issues for rejected inputs. Returns (None, issues) only when batch-level
      metadata itself (payload, asset_id, nominal_interval_seconds, records) is invalid.
    - Uses no wall-clock fallbacks (ingestion_timestamp is None).
    """
    return _parse_batch_internal(payload=payload, strict=strict, raise_on_batch_error=False)


def parse_raw_telemetry_batch(
    payload: Dict[str, Any],
    strict: bool = False,
) -> RawTelemetryBatch:
    """
    Parses a raw structured dictionary payload into a validated RawTelemetryBatch.

    Preserves the legacy return contract (-> RawTelemetryBatch). Batch-level defects
    raise TelemetryValidationError; use parse_raw_telemetry_batch_with_issues() to
    inspect non-strict structured issues for rejected records and readings.

    Expected payload structure:
    {
        "asset_id": "TX-01",
        "nominal_interval_seconds": 60,
        "source_format": "JSON",
        "records": [
            {
                "timestamp": "2026-09-23T12:00:00Z" (or datetime),
                "readings": [
                    {
                        "channel_tag": "voltage_a",
                        "raw_value": 230.5,
                        "source_unit": "V",
                        "timestamp": "2026-09-23T12:00:00Z" (optional, defaults to record timestamp),
                        "sensor_id": "PT-01" (optional),
                        "raw_status_flag": "OK" (optional)
                    }
                ],
                "metadata": {} (optional)
            }
        ]
    }
    """
    batch, _ = _parse_batch_internal(payload=payload, strict=strict, raise_on_batch_error=True)
    if batch is None:
        raise TelemetryValidationError("Failed to parse raw telemetry batch.")
    return batch
