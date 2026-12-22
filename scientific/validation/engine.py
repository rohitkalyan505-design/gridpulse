"""
GridPulse — Telemetry Validation Engine
Executes Phase 2 Step 2: Data Validation & Electrical Ingestion Rules.

Locked Pipeline:
Raw Electrical Telemetry
→ Schema Validation
→ Timestamp Validation
→ Unit Validation
→ Range Validation
→ Missing Data Detection
→ Duplicate Detection
→ Flatline Detection
→ Quality Classification
→ Validated Telemetry
"""

from collections import defaultdict
from datetime import datetime, timezone
import math
from typing import Any, Dict, List, Optional, Set, Tuple

from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import (
    ContractViolationError,
    ERR_CALIBRATION_EXPIRED,
    ERR_MISSING_UNIT,
    INFO_ASSET_SPEC_UNAVAILABLE,
    INFO_MISSING_TELEMETRY,
    PhysicalBoundaryError,
    ProcessingIssue,
    TelemetryValidationError,
    WARN_MIXED_VOLTAGE_SEMANTICS,
    WARN_READING_TIMESTAMP_MISMATCH,
    WARN_UNKNOWN_RAW_STATUS_FLAG,
)
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import ValidationSummary
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.validation.contracts import (
    ValidatedTelemetryBatch,
    ValidatedTelemetryRecord,
)
from scientific.validation.rules import (
    ALLOWED_UNITS_BY_TYPE,
    CHANNEL_TAG_ALIASES,
    DEFAULT_FLATLINE_THRESHOLDS,
    DEFAULT_SANITY_LIMITS,
    FlatlineThreshold,
    GenericSanityLimits,
    MeasurementType,
    RAW_STATUS_FLAG_MAP,
    ValidationConfig,
    normalize_value_to_canonical,
)

# Conservative quality severity rank (higher = worse / less trustworthy)
_QUALITY_RANK: Dict[MeasurementQuality, int] = {
    MeasurementQuality.GOOD: 0,
    MeasurementQuality.MISSING: 1,
    MeasurementQuality.SUSPECT: 2,
    MeasurementQuality.CALIBRATION_EXPIRED: 3,
    MeasurementQuality.OUT_OF_RANGE: 4,
    MeasurementQuality.BAD: 5,
}


def _worse_quality(a: MeasurementQuality, b: MeasurementQuality) -> MeasurementQuality:
    """Returns the more severe (less trustworthy) quality classification."""
    return a if _QUALITY_RANK.get(a, 0) >= _QUALITY_RANK.get(b, 0) else b


class TelemetryValidator:
    """
    Deterministic electrical telemetry validation engine.
    Screens raw telemetry for structural, temporal, physical, and consistency validity
    before telemetry can reach downstream electrical calculations.
    """

    def __init__(
        self,
        config: Optional[ValidationConfig] = None,
        asset_spec: Optional[TransformerAssetSpec] = None,
    ) -> None:
        self.config = config or ValidationConfig()
        self.asset_spec = asset_spec

    def validate_batch(
        self,
        batch: RawTelemetryBatch,
    ) -> Tuple[ValidatedTelemetryBatch, List[ProcessingIssue]]:
        """
        Validates an entire RawTelemetryBatch and returns a ValidatedTelemetryBatch
        along with the complete list of structured ProcessingIssue records.
        """
        issues: List[ProcessingIssue] = []

        # 1. Schema Validation on Batch Header
        if not batch.asset_id or not batch.asset_id.strip():
            issue = ProcessingIssue(
                stage="validation",
                severity=IssueSeverity.CRITICAL,
                code="ERR_MISSING_ASSET_ID",
                message="Telemetry batch is missing a valid asset_id.",
            )
            issues.append(issue)
            if self.config.strict_mode:
                raise TelemetryValidationError(issue.message)
            return self._empty_batch(batch.asset_id or "UNKNOWN", issues)

        if self.asset_spec and self.asset_spec.asset_id != batch.asset_id:
            issue = ProcessingIssue(
                stage="validation",
                severity=IssueSeverity.CRITICAL,
                code="ERR_ASSET_ID_MISMATCH",
                message=f"Batch asset_id '{batch.asset_id}' does not match asset_spec id '{self.asset_spec.asset_id}'.",
                field_name="asset_id",
            )
            issues.append(issue)
            if self.config.strict_mode:
                raise TelemetryValidationError(issue.message)
        elif self.asset_spec is None:
            issues.append(
                ProcessingIssue(
                    stage="validation",
                    severity=IssueSeverity.INFO,
                    code=INFO_ASSET_SPEC_UNAVAILABLE,
                    message=(
                        "No TransformerAssetSpec provided. Only generic GridPulse data-quality sanity "
                        "conventions are applied; asset-specific operating limits are not evaluated."
                    ),
                    field_name="asset_spec",
                )
            )

        if not batch.records:
            issue = ProcessingIssue(
                stage="validation",
                severity=IssueSeverity.WARNING,
                code="WARN_EMPTY_BATCH",
                message=f"Telemetry batch for asset '{batch.asset_id}' contains zero records.",
            )
            issues.append(issue)
            return self._empty_batch(batch.asset_id, issues)

        # 2. Timestamp Validation: Check Temporal Ordering & Monotonicity
        is_monotonically_ordered = True
        last_ts: Optional[datetime] = None
        for r_idx, rec in enumerate(batch.records):
            if rec.timestamp.tzinfo is None:
                issue = ProcessingIssue(
                    stage="validation",
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_TIMESTAMP_NAIVE",
                    message=f"Record at index {r_idx} has timezone-naive timestamp '{rec.timestamp}'.",
                    field_name="timestamp",
                )
                issues.append(issue)
                if self.config.strict_mode:
                    raise TelemetryValidationError(issue.message)

            if last_ts is not None:
                if rec.timestamp < last_ts:
                    is_monotonically_ordered = False
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.WARNING,
                            code="WARN_TIMESTAMP_OUT_OF_ORDER",
                            message=f"Record at index {r_idx} has timestamp {rec.timestamp} preceding earlier timestamp {last_ts}.",
                            field_name="timestamp",
                        )
                    )
            last_ts = rec.timestamp

        # 3. Duplicate Detection Across Entire Batch
        # Key: (asset_id, measurement_type, reading.timestamp, sensor_id)
        readings_by_key: Dict[Tuple[str, MeasurementType, datetime, Optional[str]], List[RawTelemetryReading]] = (
            defaultdict(list)
        )
        conflicting_keys: Set[Tuple[str, MeasurementType, datetime, Optional[str]]] = set()
        conflicting_trace: Dict[Tuple[str, MeasurementType, datetime, Optional[str]], List[Dict[str, Any]]] = {}

        for rec in batch.records:
            for reading in rec.readings:
                norm_type = self._resolve_channel_type(reading.channel_tag)
                if norm_type is not None:
                    key = (rec.asset_id, norm_type, reading.timestamp, reading.sensor_id)
                    readings_by_key[key].append(reading)

        for key, r_list in readings_by_key.items():
            if len(r_list) > 1:
                # Normalize valid numeric values to canonical units before comparing.
                # Mixed None and numeric values, or differing canonical values, are conflicting.
                canonical_entries: List[Any] = []
                has_uncomparable = False
                for r in r_list:
                    if r.raw_value is None:
                        canonical_entries.append(("NONE", None))
                    elif isinstance(r.raw_value, bool) or not math.isfinite(r.raw_value):
                        has_uncomparable = True
                        canonical_entries.append(("INVALID", r.raw_value))
                    else:
                        norm = normalize_value_to_canonical(key[1], r.raw_value, r.source_unit)
                        if norm is None:
                            has_uncomparable = True
                            canonical_entries.append(("RAW_UNIT", r.raw_value, r.source_unit))
                        else:
                            canonical_entries.append(("CANON", round(norm[0], 12), norm[1]))

                is_conflicting = has_uncomparable or len(set(canonical_entries)) > 1
                if is_conflicting:
                    # Conflicting duplicate: preserve traceability to all original readings
                    conflicting_keys.add(key)
                    conflicting_trace[key] = [
                        {
                            "raw_value": r.raw_value,
                            "source_unit": r.source_unit,
                            "timestamp": r.timestamp.isoformat(),
                            "sensor_id": r.sensor_id,
                            "raw_status_flag": r.raw_status_flag,
                        }
                        for r in r_list
                    ]
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.WARNING,
                            code="WARN_DUPLICATE_CONFLICTING",
                            message=(
                                f"Conflicting duplicate readings for channel {key[1].value} at {key[2].isoformat()}: "
                                f"values={[(r.raw_value, r.source_unit) for r in r_list]}. Flagged as SUSPECT."
                            ),
                            field_name=key[1].value,
                            timestamp=key[2],
                        )
                    )
                else:
                    # Identical duplicate: preserve provenance trace
                    first_r = r_list[0]
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.INFO,
                            code="INFO_DUPLICATE_IDENTICAL",
                            message=(
                                f"Identical duplicate detected for channel {key[1].value} at {key[2].isoformat()} "
                                f"({len(r_list)} copies with value {first_r.raw_value} {first_r.source_unit}). Deduplicated cleanly."
                            ),
                            field_name=key[1].value,
                            timestamp=key[2],
                        )
                    )

        # 4. Flatline Detection State Tracker
        # Tracks consecutive valid canonical values sorted chronologically by reading.timestamp.
        # Resets streak on missing/invalid/non-finite values, unit failure, or time gap > 2 * nominal_interval.
        flatline_history: Dict[Tuple[str, MeasurementType, Optional[str]], List[Tuple[datetime, float, str]]] = (
            defaultdict(list)
        )
        flatline_flagged_keys: Set[Tuple[str, MeasurementType, datetime, Optional[str]]] = set()
        max_flatline_gap_seconds = 2.0 * batch.nominal_interval_seconds

        # Sort records by timestamp for downstream processing
        sorted_records = sorted(batch.records, key=lambda r: r.timestamp)

        # Flatten readings sorted strictly by reading.timestamp for accurate flatline sequencing
        flatline_events: List[Tuple[str, MeasurementType, RawTelemetryReading]] = []
        for rec in sorted_records:
            for reading in rec.readings:
                norm_type = self._resolve_channel_type(reading.channel_tag)
                if norm_type is not None:
                    flatline_events.append((rec.asset_id, norm_type, reading))
        flatline_events.sort(key=lambda item: item[2].timestamp)

        for ev_asset_id, norm_type, reading in flatline_events:
            hist_key = (ev_asset_id, norm_type, reading.sensor_id)

            # Skip duplicate timestamps within the same channel/sensor so duplicates aren't counted as consecutive intervals
            history = flatline_history[hist_key]
            if history and reading.timestamp == history[-1][0]:
                continue

            # Reset streak on missing, bool, non-finite, or unnormalizable unit
            if (
                reading.raw_value is None
                or isinstance(reading.raw_value, bool)
                or not math.isfinite(reading.raw_value)
            ):
                flatline_history[hist_key] = []
                continue

            # Reset streak on invalid/untrusted raw_status_flag (including unknown flags)
            if reading.raw_status_flag is not None and reading.raw_status_flag.strip():
                mapped_status = RAW_STATUS_FLAG_MAP.get(reading.raw_status_flag.strip().upper())
                if mapped_status is None or mapped_status in (
                    "BAD",
                    "OUT_OF_RANGE",
                    "MISSING",
                    "CALIBRATION_EXPIRED",
                ):
                    flatline_history[hist_key] = []
                    continue

            norm = normalize_value_to_canonical(norm_type, reading.raw_value, reading.source_unit)
            if norm is None:
                flatline_history[hist_key] = []
                continue

            norm_val, canon_unit = norm
            threshold = self.config.flatline_thresholds.get(
                norm_type,
                DEFAULT_FLATLINE_THRESHOLDS.get(
                    norm_type,
                    FlatlineThreshold(min_consecutive_readings=5, abs_tol=1e-4),
                ),
            )

            if not history:
                history.append((reading.timestamp, norm_val, canon_unit))
            else:
                last_ts, last_val, last_unit = history[-1]
                gap_seconds = (reading.timestamp - last_ts).total_seconds()
                if (
                    canon_unit != last_unit
                    or gap_seconds <= 0.0
                    or gap_seconds > max_flatline_gap_seconds
                ):
                    flatline_history[hist_key] = [(reading.timestamp, norm_val, canon_unit)]
                elif threshold.is_close(norm_val, last_val):
                    history.append((reading.timestamp, norm_val, canon_unit))
                    if len(history) >= threshold.min_consecutive_readings:
                        record_key = (ev_asset_id, norm_type, reading.timestamp, reading.sensor_id)
                        flatline_flagged_keys.add(record_key)
                        # Log diagnostic signal (strictly NOT sensor failure or asset abnormality)
                        issues.append(
                            ProcessingIssue(
                                stage="validation",
                                severity=IssueSeverity.WARNING,
                                code="WARN_FLATLINE_DETECTED",
                                message=(
                                    f"Data-quality diagnostic: Channel {norm_type.value} has remained identical "
                                    f"for {len(history)} consecutive intervals (value={norm_val} {canon_unit}, abs_tol={threshold.abs_tol}). "
                                    f"Requires data-quality review; does not assert sensor failure or asset abnormality."
                                ),
                                field_name=norm_type.value,
                                timestamp=reading.timestamp,
                            )
                        )
                else:
                    # Reset history on value change
                    flatline_history[hist_key] = [(reading.timestamp, norm_val, canon_unit)]

        # 5. Process Each Record & Validate Channels
        validated_records: List[ValidatedTelemetryRecord] = []
        valid_count = 0
        suspect_count = 0
        bad_count = 0
        missing_count = 0
        dropped_count = 0
        out_of_range_count = 0
        calibration_expired_count = 0

        for rec in sorted_records:
            record_validated, rec_issues, rec_status = self._validate_single_record(
                rec=rec,
                conflicting_keys=conflicting_keys,
                conflicting_trace=conflicting_trace,
                flatline_keys=flatline_flagged_keys,
            )
            issues.extend(rec_issues)

            if record_validated is not None:
                validated_records.append(record_validated)
                if rec_status == MeasurementQuality.GOOD:
                    valid_count += 1
                elif rec_status == MeasurementQuality.SUSPECT:
                    suspect_count += 1
                elif rec_status == MeasurementQuality.BAD:
                    bad_count += 1
                elif rec_status == MeasurementQuality.OUT_OF_RANGE:
                    out_of_range_count += 1
                elif rec_status == MeasurementQuality.CALIBRATION_EXPIRED:
                    calibration_expired_count += 1
                elif rec_status == MeasurementQuality.MISSING:
                    missing_count += 1
            else:
                dropped_count += 1

        summary = ValidationSummary(
            total_records=len(batch.records),
            valid_records=valid_count,
            suspect_records=suspect_count,
            bad_records=bad_count,
            missing_records=missing_count,
            dropped_records=dropped_count,
            out_of_range_records=out_of_range_count,
            calibration_expired_records=calibration_expired_count,
        )

        val_batch = ValidatedTelemetryBatch(
            asset_id=batch.asset_id,
            nominal_interval_seconds=batch.nominal_interval_seconds,
            records=validated_records,
            validation_summary=summary,
            is_monotonically_ordered=is_monotonically_ordered,
        )

        return val_batch, issues

    def _validate_single_record(
        self,
        rec: RawTelemetryRecord,
        conflicting_keys: Set[Tuple[str, MeasurementType, datetime, Optional[str]]],
        conflicting_trace: Dict[Tuple[str, MeasurementType, datetime, Optional[str]], List[Dict[str, Any]]],
        flatline_keys: Set[Tuple[str, MeasurementType, datetime, Optional[str]]],
    ) -> Tuple[Optional[ValidatedTelemetryRecord], List[ProcessingIssue], MeasurementQuality]:
        """Validates a single telemetry record across all supported channels."""
        record_issues: List[ProcessingIssue] = []
        channel_measurements: Dict[MeasurementType, Measurement[float]] = {}
        worst_quality = MeasurementQuality.GOOD

        # Index readings by resolved MeasurementType (first valid/present retained; conflicting copies tracked via conflicting_keys)
        readings_map: Dict[MeasurementType, RawTelemetryReading] = {}
        for r in rec.readings:
            mtype = self._resolve_channel_type(r.channel_tag)
            if mtype is None:
                record_issues.append(
                    ProcessingIssue(
                        stage="validation",
                        severity=IssueSeverity.WARNING,
                        code="WARN_UNSUPPORTED_CHANNEL",
                        message=f"Ignoring unsupported channel tag '{r.channel_tag}'.",
                        field_name=r.channel_tag,
                        timestamp=r.timestamp,
                    )
                )
                continue
            if r.timestamp != rec.timestamp:
                record_issues.append(
                    ProcessingIssue(
                        stage="validation",
                        severity=IssueSeverity.WARNING,
                        code=WARN_READING_TIMESTAMP_MISMATCH,
                        message=(
                            f"Reading timestamp {r.timestamp.isoformat()} for channel {mtype.value} "
                            f"differs from record timestamp {rec.timestamp.isoformat()}."
                        ),
                        field_name=mtype.value,
                        timestamp=r.timestamp,
                    )
                )
            existing = readings_map.get(mtype)
            if existing is None or (existing.raw_value is None and r.raw_value is not None):
                readings_map[mtype] = r

        # Detect mixed phase-to-neutral and line-to-line voltage semantics in the same record
        has_phase_v = any(
            mt in readings_map
            for mt in (MeasurementType.VOLTAGE_A, MeasurementType.VOLTAGE_B, MeasurementType.VOLTAGE_C)
        )
        has_line_v = any(
            mt in readings_map
            for mt in (MeasurementType.VOLTAGE_AB, MeasurementType.VOLTAGE_BC, MeasurementType.VOLTAGE_CA)
        )
        if has_phase_v and has_line_v:
            record_issues.append(
                ProcessingIssue(
                    stage="validation",
                    severity=IssueSeverity.WARNING,
                    code=WARN_MIXED_VOLTAGE_SEMANTICS,
                    message=(
                        "Record contains both phase-to-neutral (VOLTAGE_A/B/C) and line-to-line "
                        "(VOLTAGE_AB/BC/CA) voltage channels. Stored separately; never conflated."
                    ),
                    field_name="voltage",
                    timestamp=rec.timestamp,
                )
            )

        # Primary channels validated first (preserves diagnostic ordering)
        primary_channels = [
            MeasurementType.VOLTAGE_A,
            MeasurementType.VOLTAGE_B,
            MeasurementType.VOLTAGE_C,
            MeasurementType.CURRENT_A,
            MeasurementType.CURRENT_B,
            MeasurementType.CURRENT_C,
            MeasurementType.FREQUENCY,
            MeasurementType.AMBIENT_TEMPERATURE,
            MeasurementType.ACTIVE_POWER,
            MeasurementType.REACTIVE_POWER,
            MeasurementType.POWER_FACTOR,
        ]
        # Distinct line-to-line and aggregate channels (never silently dropped)
        secondary_channels = [
            MeasurementType.VOLTAGE_AB,
            MeasurementType.VOLTAGE_BC,
            MeasurementType.VOLTAGE_CA,
            MeasurementType.VOLTAGE_AVG,
            MeasurementType.CURRENT_AVG,
            MeasurementType.APPARENT_POWER,
        ]
        aggregate_channels_requiring_issue = {
            MeasurementType.VOLTAGE_AVG,
            MeasurementType.CURRENT_AVG,
            MeasurementType.APPARENT_POWER,
        }

        present_non_missing = 0
        for mtype in primary_channels + secondary_channels:
            reading = readings_map.get(mtype)
            measurement, m_issues = self._validate_channel_reading(
                mtype=mtype,
                reading=reading,
                asset_id=rec.asset_id,
                rec_ts=rec.timestamp,
                conflicting_keys=conflicting_keys,
                conflicting_trace=conflicting_trace,
                flatline_keys=flatline_keys,
            )
            record_issues.extend(m_issues)
            channel_measurements[mtype] = measurement

            if measurement.quality == MeasurementQuality.MISSING:
                if mtype in aggregate_channels_requiring_issue:
                    record_issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.INFO,
                            code=INFO_MISSING_TELEMETRY,
                            message=(
                                f"Channel {mtype.value} is missing at {rec.timestamp.isoformat()}. "
                                f"Represented as UNKNOWN/MISSING; zero is not substituted."
                            ),
                            field_name=mtype.value,
                            timestamp=rec.timestamp,
                        )
                    )
            else:
                present_non_missing += 1
                worst_quality = _worse_quality(worst_quality, measurement.quality)

        if present_non_missing == 0:
            worst_quality = MeasurementQuality.MISSING

        if self.config.strict_mode:
            bad_issues = [i for i in record_issues if i.severity == IssueSeverity.CRITICAL]
            if bad_issues:
                raise TelemetryValidationError(f"Strict validation failed: {bad_issues[0].message}")

        def _opt_field(mt: MeasurementType) -> Optional[Measurement[float]]:
            # Preserve explicit missing aggregate channels as Measurement(MISSING) when present in readings_map,
            # or None for omitted optional line-to-line/aggregate fields unless explicitly provided.
            m = channel_measurements[mt]
            if mt in readings_map:
                return m
            return m if m.quality != MeasurementQuality.MISSING else None

        # Construct ValidatedTelemetryRecord
        val_rec = ValidatedTelemetryRecord(
            asset_id=rec.asset_id,
            timestamp=rec.timestamp,
            voltage_a=channel_measurements[MeasurementType.VOLTAGE_A],
            voltage_b=channel_measurements[MeasurementType.VOLTAGE_B],
            voltage_c=channel_measurements[MeasurementType.VOLTAGE_C],
            current_a=channel_measurements[MeasurementType.CURRENT_A],
            current_b=channel_measurements[MeasurementType.CURRENT_B],
            current_c=channel_measurements[MeasurementType.CURRENT_C],
            frequency=channel_measurements[MeasurementType.FREQUENCY],
            ambient_temp=channel_measurements.get(MeasurementType.AMBIENT_TEMPERATURE),
            active_power_kw=channel_measurements.get(MeasurementType.ACTIVE_POWER),
            reactive_power_kvar=channel_measurements.get(MeasurementType.REACTIVE_POWER),
            power_factor=channel_measurements.get(MeasurementType.POWER_FACTOR),
            voltage_ab=_opt_field(MeasurementType.VOLTAGE_AB),
            voltage_bc=_opt_field(MeasurementType.VOLTAGE_BC),
            voltage_ca=_opt_field(MeasurementType.VOLTAGE_CA),
            voltage_avg=_opt_field(MeasurementType.VOLTAGE_AVG),
            current_avg=_opt_field(MeasurementType.CURRENT_AVG),
            apparent_power_kva=_opt_field(MeasurementType.APPARENT_POWER),
        )

        return val_rec, record_issues, worst_quality

    def _validate_channel_reading(
        self,
        mtype: MeasurementType,
        reading: Optional[RawTelemetryReading],
        asset_id: str,
        rec_ts: datetime,
        conflicting_keys: Set[Tuple[str, MeasurementType, datetime, Optional[str]]],
        conflicting_trace: Dict[Tuple[str, MeasurementType, datetime, Optional[str]], List[Dict[str, Any]]],
        flatline_keys: Set[Tuple[str, MeasurementType, datetime, Optional[str]]],
    ) -> Tuple[Measurement[float], List[ProcessingIssue]]:
        """
        Validates a single channel measurement against schema, units (with canonical
        normalization), generic sanity conventions, asset operating limits, raw status flags,
        calibration expiration, duplicates, and flatline.
        """
        issues: List[ProcessingIssue] = []
        default_unit = self._default_unit_for(mtype)

        # 1. Missing Data Handling
        if reading is None or reading.raw_value is None:
            meta: Dict[str, Any] = {}
            if reading is not None and reading.raw_status_flag is not None:
                meta["raw_status_flag"] = reading.raw_status_flag
                flag_upper = reading.raw_status_flag.strip().upper()
                mapped = RAW_STATUS_FLAG_MAP.get(flag_upper)
                if mapped == "CALIBRATION_EXPIRED":
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.WARNING,
                            code=ERR_CALIBRATION_EXPIRED,
                            message=(
                                f"Channel {mtype.value} carries calibration-expired status flag "
                                f"'{reading.raw_status_flag}' with missing value."
                            ),
                            field_name=mtype.value,
                            timestamp=reading.timestamp,
                        )
                    )
                elif mapped is None and flag_upper:
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.WARNING,
                            code=WARN_UNKNOWN_RAW_STATUS_FLAG,
                            message=(
                                f"Channel {mtype.value} carries unsupported raw_status_flag "
                                f"'{reading.raw_status_flag}'."
                            ),
                            field_name=mtype.value,
                            timestamp=reading.timestamp,
                        )
                    )
            missing_m = Measurement.create_missing(
                unit=default_unit,
                timestamp=reading.timestamp if reading is not None else rec_ts,
                sensor_id=reading.sensor_id if reading is not None else None,
                reason=f"Channel {mtype.value} unmetered or null in raw record",
            )
            if meta:
                merged = dict(missing_m.metadata)
                merged.update(meta)
                missing_m = Measurement(
                    value=None,
                    unit=missing_m.unit,
                    evidence=EvidenceClassification.UNKNOWN,
                    quality=MeasurementQuality.MISSING,
                    timestamp=missing_m.timestamp,
                    sensor_id=missing_m.sensor_id,
                    metadata=merged,
                )
            return missing_m, issues

        val = reading.raw_value
        raw_unit = "" if reading.source_unit is None else reading.source_unit.strip()
        sensor_id = reading.sensor_id
        reading_ts = reading.timestamp
        quality = MeasurementQuality.GOOD
        evidence = EvidenceClassification.MEASURED
        metadata: Dict[str, Any] = {
            "original_value": val,
            "original_unit": raw_unit,
        }

        # 2. Check Numeric Validity (reject bool, NaN, Inf)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or math.isnan(val) or math.isinf(val):
            issue = ProcessingIssue(
                stage="validation",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INVALID_NUMERIC",
                message=f"Channel {mtype.value} has invalid/non-finite numeric value {val!r}.",
                field_name=mtype.value,
                timestamp=reading_ts,
            )
            issues.append(issue)
            if self.config.strict_mode:
                raise TelemetryValidationError(issue.message)
            return (
                Measurement(
                    value=None,
                    unit=raw_unit or default_unit,
                    evidence=EvidenceClassification.UNKNOWN,
                    quality=MeasurementQuality.BAD,
                    timestamp=reading_ts,
                    sensor_id=sensor_id,
                    metadata=metadata,
                ),
                issues,
            )

        # 3. Missing Unit Check (never guess units from numerical magnitude)
        out_unit = raw_unit or default_unit
        norm_val: Optional[float] = None
        if not raw_unit:
            issue = ProcessingIssue(
                stage="validation",
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISSING_UNIT,
                message=(
                    f"Channel {mtype.value} is missing an explicit engineering unit. "
                    f"Units are never guessed from numerical magnitude."
                ),
                field_name=mtype.value,
                timestamp=reading_ts,
            )
            issues.append(issue)
            if self.config.strict_mode:
                raise TelemetryValidationError(issue.message)
            quality = _worse_quality(quality, MeasurementQuality.BAD)
        else:
            # 4. Unit Validation & Explicit Canonical Normalization
            allowed_units = ALLOWED_UNITS_BY_TYPE.get(mtype, set())
            norm_result = normalize_value_to_canonical(mtype, float(val), raw_unit)
            if raw_unit not in allowed_units or norm_result is None:
                issue = ProcessingIssue(
                    stage="validation",
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_UNSUPPORTED_UNIT",
                    message=(
                        f"Unit '{raw_unit}' is not an allowed engineering unit for {mtype.value}. "
                        f"Expected one of: {sorted(list(allowed_units))}."
                    ),
                    field_name=mtype.value,
                    timestamp=reading_ts,
                )
                issues.append(issue)
                if self.config.strict_mode:
                    raise TelemetryValidationError(issue.message)
                quality = _worse_quality(quality, MeasurementQuality.BAD)
            else:
                norm_val, out_unit = norm_result
                metadata["normalized_value"] = norm_val
                metadata["canonical_unit"] = out_unit

        # 5. Range Validation against Configurable Generic Sanity Conventions (on canonical value)
        if norm_val is not None:
            sanity_limit = self.config.sanity_limits.get(mtype)
            if sanity_limit is not None:
                if norm_val < sanity_limit.min_value or norm_val > sanity_limit.max_value:
                    issue = ProcessingIssue(
                        stage="validation",
                        severity=IssueSeverity.CRITICAL,
                        code="ERR_SANITY_LIMIT_EXCEEDED",
                        message=(
                            f"Value {val} {raw_unit} (normalized: {norm_val} {out_unit}) for {mtype.value} "
                            f"violates GridPulse data-quality sanity convention "
                            f"[{sanity_limit.min_value}, {sanity_limit.max_value}] {out_unit}. "
                            f"Rationale: {sanity_limit.rationale}"
                        ),
                        field_name=mtype.value,
                        timestamp=reading_ts,
                    )
                    issues.append(issue)
                    if self.config.strict_mode:
                        raise PhysicalBoundaryError(issue.message)
                    if sanity_limit.min_value >= 0 and norm_val < sanity_limit.min_value:
                        quality = _worse_quality(quality, MeasurementQuality.BAD)
                    else:
                        quality = _worse_quality(quality, MeasurementQuality.OUT_OF_RANGE)

            # 6. Power Factor Specific Domain Validation (canonical ratio in [-1.0, 1.0])
            if mtype == MeasurementType.POWER_FACTOR and abs(norm_val) > 1.0:
                issue = ProcessingIssue(
                    stage="validation",
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_POWER_FACTOR_OUT_OF_BOUNDS",
                    message=(
                        f"Power factor value {val} {raw_unit} (normalized ratio: {norm_val}) "
                        f"violates standard mathematical range [-1.0, 1.0]."
                    ),
                    field_name=mtype.value,
                    timestamp=reading_ts,
                )
                issues.append(issue)
                if self.config.strict_mode:
                    raise PhysicalBoundaryError(issue.message)
                quality = _worse_quality(quality, MeasurementQuality.BAD)

        # 7. Raw Status Flag Evaluation (explicit mapping; unknown flags NEVER treated as GOOD)
        if reading.raw_status_flag is not None:
            raw_flag = reading.raw_status_flag.strip()
            metadata["raw_status_flag"] = reading.raw_status_flag
            if raw_flag:
                mapped = RAW_STATUS_FLAG_MAP.get(raw_flag.upper())
                if mapped is None:
                    quality = _worse_quality(quality, MeasurementQuality.SUSPECT)
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.WARNING,
                            code=WARN_UNKNOWN_RAW_STATUS_FLAG,
                            message=(
                                f"Channel {mtype.value} carries unknown raw_status_flag '{raw_flag}'. "
                                f"Flagged as SUSPECT; unknown flags are never treated as GOOD."
                            ),
                            field_name=mtype.value,
                            timestamp=reading_ts,
                        )
                    )
                elif mapped == "CALIBRATION_EXPIRED":
                    quality = _worse_quality(quality, MeasurementQuality.CALIBRATION_EXPIRED)
                    issues.append(
                        ProcessingIssue(
                            stage="validation",
                            severity=IssueSeverity.WARNING,
                            code=ERR_CALIBRATION_EXPIRED,
                            message=(
                                f"Channel {mtype.value} marked CALIBRATION_EXPIRED from raw_status_flag "
                                f"'{raw_flag}'. Measurement cannot be treated as trustworthy GOOD evidence."
                            ),
                            field_name=mtype.value,
                            timestamp=reading_ts,
                        )
                    )
                elif mapped == "OUT_OF_RANGE":
                    quality = _worse_quality(quality, MeasurementQuality.OUT_OF_RANGE)
                elif mapped == "BAD":
                    quality = _worse_quality(quality, MeasurementQuality.BAD)
                elif mapped == "SUSPECT":
                    quality = _worse_quality(quality, MeasurementQuality.SUSPECT)
                elif mapped == "MISSING":
                    return (
                        Measurement(
                            value=None,
                            unit=out_unit,
                            evidence=EvidenceClassification.UNKNOWN,
                            quality=MeasurementQuality.MISSING,
                            timestamp=reading_ts,
                            sensor_id=sensor_id,
                            metadata=metadata,
                        ),
                        issues,
                    )

        # 8. Asset-Specific Operating Limits (Kept Separate from Data Quality!)
        if self.asset_spec and quality == MeasurementQuality.GOOD and norm_val is not None:
            op_issues = self._check_asset_operating_limits(mtype, norm_val, out_unit)
            issues.extend(op_issues)
            # CRITICAL RULE: Preserving quality as GOOD! Exceeding operating limit is an
            # operational finding, NOT a data-quality failure.

        # 9. Check Conflicting Duplicates (using reading.timestamp consistently)
        duplicate_key = (asset_id, mtype, reading_ts, sensor_id)
        if duplicate_key in conflicting_keys:
            quality = _worse_quality(quality, MeasurementQuality.SUSPECT)
            metadata["conflicting_readings"] = conflicting_trace.get(duplicate_key, [])

        # 10. Check Flatline Condition (using reading.timestamp consistently)
        if duplicate_key in flatline_keys and quality == MeasurementQuality.GOOD:
            quality = MeasurementQuality.SUSPECT

        # Untrusted qualities must not carry MEASURED evidence or fake numeric values for BAD
        if quality == MeasurementQuality.BAD:
            out_value: Optional[float] = None
            out_evidence = EvidenceClassification.UNKNOWN
        elif quality in (MeasurementQuality.OUT_OF_RANGE, MeasurementQuality.CALIBRATION_EXPIRED):
            out_value = norm_val if norm_val is not None else float(val)
            out_evidence = EvidenceClassification.UNKNOWN
        else:
            out_value = norm_val if norm_val is not None else float(val)
            out_evidence = evidence

        measurement = Measurement(
            value=out_value,
            unit=out_unit,
            evidence=out_evidence,
            quality=quality,
            timestamp=reading_ts,
            sensor_id=sensor_id,
            metadata=metadata,
        )

        return measurement, issues

    def _check_asset_operating_limits(
        self,
        mtype: MeasurementType,
        val: float,
        unit: str,
    ) -> List[ProcessingIssue]:
        """
        Evaluates physical value against asset nameplate operational limits.
        Preserves data quality as GOOD while recording operational findings.
        Explicitly separates phase-to-neutral and line-to-line voltage bases.
        """
        op_issues: List[ProcessingIssue] = []
        if not self.asset_spec:
            return op_issues

        limits = self.asset_spec.operational_limits
        nom_v = self.asset_spec.secondary_voltage_v
        v_val = val * 1000.0 if unit == "kV" else val

        if mtype in (
            MeasurementType.VOLTAGE_AB,
            MeasurementType.VOLTAGE_BC,
            MeasurementType.VOLTAGE_CA,
        ):
            # Explicit line-to-line voltage base
            v_base = nom_v
        elif mtype in (
            MeasurementType.VOLTAGE_A,
            MeasurementType.VOLTAGE_B,
            MeasurementType.VOLTAGE_C,
        ):
            # Explicit phase-to-neutral voltage base for 3-phase systems
            v_base = nom_v / math.sqrt(3.0) if self.asset_spec.phases == 3 else nom_v
        else:
            return op_issues

        min_v = v_base * limits.voltage_tolerance_lower_pu
        max_v = v_base * limits.voltage_tolerance_upper_pu

        if v_val < min_v or v_val > max_v:
            op_issues.append(
                ProcessingIssue(
                    stage="validation",
                    severity=IssueSeverity.WARNING,
                    code="OPERATIONAL_LIMIT_VOLTAGE_EXCURSION",
                    message=(
                        f"Voltage {v_val:.1f} V on {mtype.value} exceeds configured asset operational envelope "
                        f"[{min_v:.1f} V, {max_v:.1f} V] ({limits.voltage_tolerance_lower_pu:.2f}-{limits.voltage_tolerance_upper_pu:.2f} pu). "
                        f"Preserved as valid measurement for downstream analysis."
                    ),
                    field_name=mtype.value,
                )
            )

        return op_issues

    def _resolve_channel_type(self, tag: str) -> Optional[MeasurementType]:
        """Resolves raw channel string into canonical MeasurementType enum."""
        clean_tag = tag.strip().lower()
        if clean_tag in CHANNEL_TAG_ALIASES:
            return CHANNEL_TAG_ALIASES[clean_tag]
        # Direct enum name match
        try:
            return MeasurementType(tag.upper())
        except ValueError:
            return None

    def _default_unit_for(self, mtype: MeasurementType) -> str:
        """Returns the canonical baseline unit for a measurement type."""
        defaults = {
            MeasurementType.VOLTAGE_A: "V",
            MeasurementType.VOLTAGE_B: "V",
            MeasurementType.VOLTAGE_C: "V",
            MeasurementType.VOLTAGE_AB: "V",
            MeasurementType.VOLTAGE_BC: "V",
            MeasurementType.VOLTAGE_CA: "V",
            MeasurementType.VOLTAGE_AVG: "V",
            MeasurementType.CURRENT_A: "A",
            MeasurementType.CURRENT_B: "A",
            MeasurementType.CURRENT_C: "A",
            MeasurementType.CURRENT_AVG: "A",
            MeasurementType.ACTIVE_POWER: "kW",
            MeasurementType.REACTIVE_POWER: "kVAR",
            MeasurementType.APPARENT_POWER: "kVA",
            MeasurementType.POWER_FACTOR: "ratio",
            MeasurementType.FREQUENCY: "Hz",
            MeasurementType.AMBIENT_TEMPERATURE: "degC",
        }
        return defaults.get(mtype, "")

    def _empty_batch(
        self,
        asset_id: str,
        issues: List[ProcessingIssue],
    ) -> Tuple[ValidatedTelemetryBatch, List[ProcessingIssue]]:
        """Constructs an empty validated batch in failure scenarios."""
        summary = ValidationSummary(
            total_records=0,
            valid_records=0,
            suspect_records=0,
            bad_records=0,
            missing_records=0,
            dropped_records=0,
        )
        return (
            ValidatedTelemetryBatch(
                asset_id=asset_id,
                nominal_interval_seconds=60,
                records=[],
                validation_summary=summary,
                is_monotonically_ordered=True,
            ),
            issues,
        )
