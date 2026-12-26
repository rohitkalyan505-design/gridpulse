"""
GridPulse — Deterministic Scientific Pipeline Orchestrator (Steps 1–6)
Connects existing validated ingestion, validation, electrical feature, loading,
phase imbalance, and thermal engines without duplicating scientific formulas,
mutating engine outputs, inventing missing data, or calling external APIs/LLMs.
"""

from collections import Counter
from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from scientific.contracts.enums import (
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import ERR_ASSET_ID_MISMATCH, ProcessingIssue
from scientific.contracts.measurement import (
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)
from scientific.contracts.provenance import ProvenanceMetadata, compute_telemetry_digest
from scientific.contracts.results import (
    ElectricalFeaturesResult,
    PhaseImbalanceResult,
    ThermalStateResult,
    TransformerLoadingResult,
    ValidationSummary,
    _to_json_compatible,
)
from scientific.features.engine import ElectricalCalculationEngine
from scientific.features.loading import (
    calculate_batch_loading,
    calculate_record_loading,
)
from scientific.imbalance.contracts import PhaseImbalanceInput, ThreePhaseQuantity
from scientific.imbalance.engine import PhaseImbalanceEngine
from scientific.ingestion.contracts import RawTelemetryBatch
from scientific.ingestion.parser import parse_raw_telemetry_batch_with_issues
from scientific.pipeline.contracts import (
    ScientificPipelineConfig,
    ScientificPipelineResult,
)
from scientific.thermal.contracts import ThermalAnalysisInput
from scientific.thermal.engine import ThermalCalculationEngine
from scientific.validation.contracts import ValidatedTelemetryBatch
from scientific.validation.engine import TelemetryValidator

STAGE_NAME = "pipeline"


def _is_valid_asset_id(asset_id: Any) -> bool:
    """True iff asset_id is a non-empty string with no leading/trailing whitespace."""
    return isinstance(asset_id, str) and bool(asset_id) and asset_id == asset_id.strip()


def _compute_canonical_digest(raw_input: Any) -> Tuple[str, Optional[ProcessingIssue]]:
    """
    Computes a deterministic SHA-256 hex digest using the existing
    compute_telemetry_digest() contract over canonical UTF-8 JSON bytes.
    """
    try:
        json_obj = _to_json_compatible(raw_input)
        canonical_bytes = json.dumps(
            json_obj,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return compute_telemetry_digest(canonical_bytes), None
    except (TypeError, ValueError) as ex:
        # Preserve deterministic digest without raising before structured failure reporting
        fallback_bytes = repr(raw_input).encode("utf-8", errors="replace")
        return (
            compute_telemetry_digest(fallback_bytes),
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.CRITICAL,
                code="ERR_NON_CANONICAL_INPUT",
                message=f"Input payload could not be canonicalized to strict JSON: {ex}",
                field_name="raw_input",
                timestamp=None,
            ),
        )


def _canonicalize_config_key(key: Any) -> str:
    """
    Produces an unambiguous deterministic string key for configuration mappings
    (including datetime sidecar keys, Enum keys such as MeasurementType, and
    numeric curve keys such as manufacturer_curve_points).
    Rejects non-UTC datetimes and unsupported key types.
    """
    if isinstance(key, Enum):
        return f"enum:{type(key).__module__}.{type(key).__qualname__}:{key.name}={json.dumps(_to_json_compatible(key.value), sort_keys=True)}"
    if isinstance(key, bool):
        return f"bool:{key}"
    if isinstance(key, datetime):
        _validate_strict_utc_timestamp(key, "config mapping datetime key")
        return f"datetime:{key.isoformat()}"
    if type(key) is str:
        return f"str:{key}"
    if type(key) is int:
        return f"int:{key}"
    if type(key) is float:
        return f"float:{json.dumps(_to_json_compatible(key), sort_keys=True)}"
    raise TypeError(
        f"Unsupported configuration dictionary key type for canonical digest: {type(key).__name__} ({key!r})."
    )


def _canonicalize_config_value(value: Any, _active_ids: Optional[Set[int]] = None) -> Any:
    """
    Deterministically canonicalizes result-affecting pipeline configuration values
    into strict JSON primitives without weakening _to_json_compatible().
    - Captures every field of dataclasses (never silently drops fields).
    - Normalizes mapping keys unambiguously (sorted order).
    - Preserves list/tuple order where sequence or chronology matters.
    - Sorts set/frozenset elements deterministically.
    - Rejects non-serializable values and circular references explicitly.
    """
    if value is None or isinstance(value, (bool, str, int, float, complex, datetime, Enum)):
        if isinstance(value, datetime):
            _validate_strict_utc_timestamp(value, "config datetime value")
        return _to_json_compatible(value)

    active = _active_ids if _active_ids is not None else set()
    obj_id = id(value)
    if obj_id in active:
        raise ValueError(f"Circular reference detected in configuration: {type(value).__name__}.")

    if isinstance(value, dict):
        active.add(obj_id)
        try:
            out: Dict[str, Any] = {}
            for k, v in value.items():
                ck = _canonicalize_config_key(k)
                if ck in out:
                    raise ValueError(f"Duplicate canonicalized configuration key: {ck!r}.")
                out[ck] = _canonicalize_config_value(v, active)
            return {k: out[k] for k in sorted(out)}
        finally:
            active.discard(obj_id)

    if isinstance(value, (list, tuple)):
        active.add(obj_id)
        try:
            return [_canonicalize_config_value(item, active) for item in value]
        finally:
            active.discard(obj_id)

    if isinstance(value, (set, frozenset)):
        active.add(obj_id)
        try:
            encoded_items = [
                json.dumps(_canonicalize_config_value(item, active), sort_keys=True, separators=(",", ":"), allow_nan=False)
                for item in value
            ]
            return {"__set__": sorted(encoded_items)}
        finally:
            active.discard(obj_id)

    if is_dataclass(value) and not isinstance(value, type):
        active.add(obj_id)
        try:
            return {
                "__type__": f"{type(value).__module__}.{type(value).__qualname__}",
                "fields": {
                    f.name: _canonicalize_config_value(getattr(value, f.name), active)
                    for f in fields(value)
                },
            }
        finally:
            active.discard(obj_id)

    raise TypeError(
        f"Unsupported object type in pipeline configuration for canonical digest: {type(value).__name__}."
    )


def _compute_config_digest(config: ScientificPipelineConfig) -> str:
    """
    Computes a deterministic SHA-256 hex digest covering every result-affecting
    field of ScientificPipelineConfig while explicitly excluding execution_timestamp.

    Backward-compatibility guarantee (Stage 4.7 / Stage 5.4):
    When optional anomaly or decision fields are None, those keys are omitted
    so historical config_digest and run_id values remain byte-for-byte identical.
    """
    omittable_when_none = (
        "anomaly_config",
        "anomaly_baseline_spec",
        "decision_policy",
        "decision_operational_context",
        "decision_tenant_id",
    )
    result_affecting_fields = {
        f.name: _canonicalize_config_value(getattr(config, f.name))
        for f in fields(config)
        if f.name != "execution_timestamp"
        and not (
            f.name in omittable_when_none
            and getattr(config, f.name) is None
        )
    }
    canonical_bytes = json.dumps(
        result_affecting_fields,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


def _compute_deterministic_run_id(
    telemetry_digest: str,
    config_digest: str,
    asset_id: Optional[str],
    pipeline_version: str,
    window_start: Optional[datetime],
    window_end: Optional[datetime],
) -> str:
    """
    Derives a deterministic run identifier from canonical telemetry digest,
    canonical configuration digest, asset identity, pipeline version, and
    time-window identity. Explicitly excludes execution_timestamp.
    """
    identity_payload = {
        "telemetry_digest": telemetry_digest,
        "config_digest": config_digest,
        "asset_id": asset_id,
        "pipeline_version": pipeline_version,
        "time_window_start": window_start.isoformat() if window_start is not None else None,
        "time_window_end": window_end.isoformat() if window_end is not None else None,
    }
    encoded = json.dumps(identity_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"run-{hashlib.sha256(encoded).hexdigest()[:24]}"


def _collect_evidence_counts(obj: Any, counts: Counter, seen: Set[int]) -> None:
    """Recursively tallies EvidenceClassification values on Measurement objects."""
    if obj is None or isinstance(obj, (bool, str, int, float, complex, datetime)):
        return
    obj_id = id(obj)
    if obj_id in seen:
        return
    if isinstance(obj, Measurement):
        seen.add(obj_id)
        counts[obj.evidence.value] += 1
        return
    if isinstance(obj, ProcessingIssue):
        return
    if isinstance(obj, (list, tuple)):
        seen.add(obj_id)
        for item in obj:
            _collect_evidence_counts(item, counts, seen)
        return
    if isinstance(obj, dict):
        seen.add(obj_id)
        for val in obj.values():
            _collect_evidence_counts(val, counts, seen)
        return
    if is_dataclass(obj) and not isinstance(obj, type):
        seen.add(obj_id)
        for f in fields(obj):
            if f.name == "issues":
                continue
            _collect_evidence_counts(getattr(obj, f.name), counts, seen)


def _build_evidence_tally(
    features: List[ElectricalFeaturesResult],
    record_loadings: List[TransformerLoadingResult],
    batch_loading: Optional[TransformerLoadingResult],
    phase_imbalances: List[PhaseImbalanceResult],
    thermal_states: List[ThermalStateResult],
) -> Dict[str, int]:
    """Builds a deterministic sorted evidence classification tally."""
    counts: Counter = Counter()
    seen: Set[int] = set()
    _collect_evidence_counts(features, counts, seen)
    _collect_evidence_counts(record_loadings, counts, seen)
    _collect_evidence_counts(batch_loading, counts, seen)
    _collect_evidence_counts(phase_imbalances, counts, seen)
    _collect_evidence_counts(thermal_states, counts, seen)
    return {k: counts[k] for k in sorted(counts)}


def _build_provenance(
    config: ScientificPipelineConfig,
    telemetry_digest: str,
    asset_id: Optional[str],
    evidence_tally: Dict[str, int],
) -> Optional[ProvenanceMetadata]:
    """Constructs ProvenanceMetadata only when asset_id satisfies the contract."""
    if not _is_valid_asset_id(asset_id):
        return None
    return ProvenanceMetadata(
        pipeline_version=config.pipeline_version,
        execution_timestamp=config.execution_timestamp,
        telemetry_digest=telemetry_digest,
        asset_id=asset_id,
        standards_referenced=list(config.standards_referenced),
        assumptions_applied=list(config.assumptions_applied),
        evidence_tally=evidence_tally,
    )


def _find_duplicate_timestamps(validated_batch: ValidatedTelemetryBatch) -> Set[datetime]:
    """Returns UTC timestamps appearing more than once in validated_batch.records."""
    counts: Counter = Counter(rec.timestamp for rec in validated_batch.records)
    return {ts for ts, count in counts.items() if count > 1}


def _validate_sidecar_temperature(
    raw_value: Any,
    field_name: str,
    ts: datetime,
    issues: List[ProcessingIssue],
) -> Optional[float]:
    """
    Explicitly validates a scalar temperature sidecar value.
    Rejects bool, NaN, +/-Infinity, strings, overflowing integers, and other
    non-numeric objects with a structured WARNING and returns None.
    """
    if raw_value is None:
        return None
    if not is_finite_real(raw_value):
        if isinstance(raw_value, bool):
            reason = f"boolean value {raw_value!r} is not a valid temperature"
        elif isinstance(raw_value, float):
            reason = f"non-finite float value {raw_value!r} is not a valid temperature"
        elif isinstance(raw_value, int):
            reason = "integer value overflows finite float range"
        else:
            reason = f"unsupported {type(raw_value).__name__} value {raw_value!r}"
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.WARNING,
                code="WARN_INVALID_SIDECAR_TEMPERATURE",
                message=(
                    f"Rejected invalid scalar in {field_name} at {ts.isoformat()}: {reason}. "
                    f"Passing None without fabricating a temperature."
                ),
                field_name=field_name,
                timestamp=ts,
            )
        )
        return None
    return float(raw_value)


def _validate_phasor_sidecar_timestamp(
    tp: Any,
    expected_ts: datetime,
    field_name: str,
) -> Optional[ProcessingIssue]:
    """
    Verifies that a ThreePhaseQuantity sidecar matches expected_ts strictly UTC
    across the container timestamp and every phase magnitude and angle measurement.
    """
    if not isinstance(tp, ThreePhaseQuantity):
        return ProcessingIssue(
            stage=STAGE_NAME,
            severity=IssueSeverity.CRITICAL,
            code="ERR_SIDECAR_TIMESTAMP_MISMATCH",
            message=(
                f"Sidecar {field_name} at {expected_ts.isoformat()} must be a "
                f"ThreePhaseQuantity, got {type(tp).__name__}."
            ),
            field_name=field_name,
            timestamp=expected_ts,
        )

    def _mismatch(label: str, actual_ts: Any) -> ProcessingIssue:
        actual_repr = actual_ts.isoformat() if isinstance(actual_ts, datetime) else repr(actual_ts)
        return ProcessingIssue(
            stage=STAGE_NAME,
            severity=IssueSeverity.CRITICAL,
            code="ERR_SIDECAR_TIMESTAMP_MISMATCH",
            message=(
                f"Sidecar {field_name} {label} timestamp ({actual_repr}) does not match "
                f"expected strict-UTC record timestamp ({expected_ts.isoformat()}). "
                f"Sidecar rejected to prevent cross-timestamp contamination."
            ),
            field_name=field_name,
            timestamp=expected_ts,
        )

    if tp.timestamp is None:
        return _mismatch("container", None)
    try:
        _validate_strict_utc_timestamp(tp.timestamp, f"{field_name}.timestamp")
    except ValueError:
        return _mismatch("container", tp.timestamp)
    if tp.timestamp != expected_ts:
        return _mismatch("container", tp.timestamp)

    phases = [
        ("phase_a", tp.phase_a),
        ("phase_b", tp.phase_b),
        ("phase_c", tp.phase_c),
    ]
    if tp.neutral is not None:
        phases.append(("neutral", tp.neutral))

    for p_label, pq in phases:
        mag_ts = pq.magnitude.timestamp if pq.magnitude is not None else None
        if mag_ts is None:
            return _mismatch(f"{p_label}.magnitude", None)
        try:
            _validate_strict_utc_timestamp(mag_ts, f"{field_name}.{p_label}.magnitude.timestamp")
        except ValueError:
            return _mismatch(f"{p_label}.magnitude", mag_ts)
        if mag_ts != expected_ts:
            return _mismatch(f"{p_label}.magnitude", mag_ts)

        if pq.angle_deg is not None:
            ang_ts = pq.angle_deg.timestamp
            try:
                _validate_strict_utc_timestamp(ang_ts, f"{field_name}.{p_label}.angle_deg.timestamp")
            except ValueError:
                return _mismatch(f"{p_label}.angle_deg", ang_ts)
            if ang_ts != expected_ts:
                return _mismatch(f"{p_label}.angle_deg", ang_ts)

    return None


def _imbalance_has_computed_metric(result: PhaseImbalanceResult) -> bool:
    """True iff PhaseImbalanceResult produced at least one non-null computed metric."""
    return result.is_computed and any(
        val is not None
        for val in (
            result.voltage_magnitude_imbalance,
            result.current_magnitude_imbalance,
            result.voltage_symmetrical_components,
            result.current_symmetrical_components,
            result.voltage_unbalance_factor_vuf,
            result.phase_voltage_unbalance_rate_pvur,
            result.current_unbalance_factor_cuf,
            result.neutral_current_a,
            result.derating_factor_pu,
        )
    )


def _resolve_stage_status(
    computed_count: int,
    total_count: int,
    has_critical_issue: bool,
) -> str:
    """
    Consistent stage-status classifier:
    - FAILED_CLOSED: zero usable computed results.
    - PARTIAL: at least one usable result, but missing records or critical stage issues.
    - COMPLETED: all applicable records computed without critical stage issues.
    """
    if computed_count <= 0:
        return "FAILED_CLOSED"
    if computed_count < total_count or has_critical_issue:
        return "PARTIAL"
    return "COMPLETED"


def _emit_unmatched_sidecar_diagnostics(
    batch_timestamps: Set[datetime],
    sidecar_maps: List[Tuple[str, Optional[Dict[datetime, Any]]]],
    issues: List[ProcessingIssue],
) -> None:
    """
    Emits deterministic, deduplicated INFO diagnostics sorted by (UTC timestamp, field_name)
    for sidecar timestamps that do not correspond to any record in the validated batch.
    """
    unmatched: Set[Tuple[datetime, str]] = set()
    for field_name, mapping in sidecar_maps:
        if not mapping:
            continue
        for ts in mapping:
            if ts not in batch_timestamps:
                unmatched.add((ts, field_name))

    for ts, field_name in sorted(unmatched, key=lambda item: (item[0], item[1])):
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.INFO,
                code="INFO_UNMATCHED_SIDECAR_TIMESTAMP",
                message=(
                    f"Sidecar {field_name} contains timestamp {ts.isoformat()} "
                    f"with no matching telemetry record in the batch. Entry ignored."
                ),
                field_name=field_name,
                timestamp=ts,
            )
        )


def _extract_thermal_series(
    validated_batch: ValidatedTelemetryBatch,
    config: ScientificPipelineConfig,
    duplicate_timestamps: Set[datetime],
    issues: List[ProcessingIssue],
) -> Tuple[
    List[Optional[float]],
    Optional[List[Optional[float]]],
    Optional[List[Optional[float]]],
    bool,
]:
    """
    Extracts ambient, optional top-oil, and optional hot-spot series aligned by
    exact strict-UTC timestamp with validated_batch.records.

    Founder-approved Decision #4:
    Only ambient_temp measurements with quality == GOOD (and non-UNKNOWN evidence,
    exact unit 'degC', finite non-bool value) enter the float-only thermal series.
    SUSPECT and unusable measurements are excluded as None and reported explicitly.
    Sidecar scalar values are explicitly validated (rejecting bool, NaN, Inf, strings).
    """
    thermal_cfg = config.thermal_config
    assert thermal_cfg is not None

    amb_sidecar = thermal_cfg.ambient_temp_by_ts
    oil_sidecar = thermal_cfg.top_oil_temp_by_ts
    hs_sidecar = thermal_cfg.hot_spot_temp_by_ts

    ambient_series: List[Optional[float]] = []
    top_oil_series: Optional[List[Optional[float]]] = [] if oil_sidecar is not None else None
    hot_spot_series: Optional[List[Optional[float]]] = [] if hs_sidecar is not None else None
    has_thermal_sidecar_critical = False

    for rec in validated_batch.records:
        ts = rec.timestamp
        is_ambiguous_ts = ts in duplicate_timestamps

        # Ambient temperature resolution
        if amb_sidecar is not None and ts in amb_sidecar:
            if is_ambiguous_ts:
                ambient_series.append(None)
                has_thermal_sidecar_critical = True
                issues.append(
                    ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.CRITICAL,
                        code="ERR_AMBIGUOUS_SIDECAR_TIMESTAMP",
                        message=(
                            f"Cannot align ambient_temp_by_ts sidecar at duplicate timestamp "
                            f"{ts.isoformat()}."
                        ),
                        field_name="ambient_temp_by_ts",
                        timestamp=ts,
                    )
                )
            else:
                ambient_series.append(
                    _validate_sidecar_temperature(amb_sidecar[ts], "ambient_temp_by_ts", ts, issues)
                )
        else:
            amb_meas = rec.ambient_temp
            if amb_meas is None or amb_meas.quality == MeasurementQuality.MISSING:
                ambient_series.append(None)
            elif (
                amb_meas.quality == MeasurementQuality.GOOD
                and amb_meas.evidence != EvidenceClassification.UNKNOWN
                and amb_meas.unit == "degC"
                and is_finite_real(amb_meas.value)
            ):
                ambient_series.append(float(amb_meas.value))
            else:
                ambient_series.append(None)
                issues.append(
                    ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.WARNING,
                        code="WARN_AMBIENT_TEMP_EXCLUDED",
                        message=(
                            f"Excluded ambient_temp at {ts.isoformat()} from float-only thermal input "
                            f"(quality={amb_meas.quality.value}, evidence={amb_meas.evidence.value}, "
                            f"unit={amb_meas.unit!r}). Only GOOD degC measurements are accepted."
                        ),
                        field_name="ambient_temp",
                        timestamp=ts,
                    )
                )

        # Optional measured top-oil sidecar
        if top_oil_series is not None and oil_sidecar is not None:
            if ts in oil_sidecar:
                if is_ambiguous_ts:
                    top_oil_series.append(None)
                    has_thermal_sidecar_critical = True
                    issues.append(
                        ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code="ERR_AMBIGUOUS_SIDECAR_TIMESTAMP",
                            message=(
                                f"Cannot align top_oil_temp_by_ts sidecar at duplicate timestamp "
                                f"{ts.isoformat()}."
                            ),
                            field_name="top_oil_temp_by_ts",
                            timestamp=ts,
                        )
                    )
                else:
                    top_oil_series.append(
                        _validate_sidecar_temperature(oil_sidecar[ts], "top_oil_temp_by_ts", ts, issues)
                    )
            else:
                top_oil_series.append(None)

        # Optional measured hot-spot sidecar
        if hot_spot_series is not None and hs_sidecar is not None:
            if ts in hs_sidecar:
                if is_ambiguous_ts:
                    hot_spot_series.append(None)
                    has_thermal_sidecar_critical = True
                    issues.append(
                        ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code="ERR_AMBIGUOUS_SIDECAR_TIMESTAMP",
                            message=(
                                f"Cannot align hot_spot_temp_by_ts sidecar at duplicate timestamp "
                                f"{ts.isoformat()}."
                            ),
                            field_name="hot_spot_temp_by_ts",
                            timestamp=ts,
                        )
                    )
                else:
                    hot_spot_series.append(
                        _validate_sidecar_temperature(hs_sidecar[ts], "hot_spot_temp_by_ts", ts, issues)
                    )
            else:
                hot_spot_series.append(None)

    return ambient_series, top_oil_series, hot_spot_series, has_thermal_sidecar_critical


def _fail_closed_result(
    telemetry_digest: str,
    config_digest: str,
    config: ScientificPipelineConfig,
    asset_id: Optional[str],
    issues: List[ProcessingIssue],
    stage_status: Dict[str, str],
    validation_summary: Optional[ValidationSummary] = None,
    nominal_interval_seconds: Optional[float] = None,
) -> ScientificPipelineResult:
    """Constructs a structured fail-closed ScientificPipelineResult."""
    run_id = _compute_deterministic_run_id(
        telemetry_digest=telemetry_digest,
        config_digest=config_digest,
        asset_id=asset_id,
        pipeline_version=config.pipeline_version,
        window_start=None,
        window_end=None,
    )
    provenance = _build_provenance(
        config=config,
        telemetry_digest=telemetry_digest,
        asset_id=asset_id,
        evidence_tally={},
    )
    return ScientificPipelineResult(
        run_id=run_id,
        asset_id=asset_id,
        time_window_start=None,
        time_window_end=None,
        pipeline_version=config.pipeline_version,
        provenance=provenance,
        validation_summary=validation_summary,
        issues=issues,
        stage_status=stage_status,
        config_digest=config_digest,
        nominal_interval_seconds=nominal_interval_seconds,
    )


def run_scientific_pipeline(
    raw_input: Union[Dict[str, Any], RawTelemetryBatch],
    config: ScientificPipelineConfig,
) -> ScientificPipelineResult:
    """
    Executes the deterministic GridPulse scientific pipeline (Steps 1–6) using
    existing validated engines without duplicating formulas or inventing data.
    """
    if not isinstance(config, ScientificPipelineConfig):
        raise TypeError("config must be a ScientificPipelineConfig instance.")
    # Defensive strict UTC check in case caller bypassed dataclass construction
    _validate_strict_utc_timestamp(config.execution_timestamp, "execution_timestamp")

    issues: List[ProcessingIssue] = []
    stage_status: Dict[str, str] = {
        "ingestion": "PENDING",
        "validation": "PENDING",
        "features": "PENDING",
        "loading": "PENDING",
        "phase_imbalance": "PENDING",
        "thermal": "PENDING",
    }
    if config.anomaly_config is not None:
        stage_status["anomaly"] = "PENDING"
    if config.decision_policy is not None:
        stage_status["decision_support"] = "PENDING"

    # 0. Canonical telemetry digest (raw telemetry only) & canonical config digest
    telemetry_digest, digest_issue = _compute_canonical_digest(raw_input)
    if digest_issue is not None:
        issues.append(digest_issue)
    config_digest = _compute_config_digest(config)

    # 1. Ingestion (dict payload -> RawTelemetryBatch, or accept pre-parsed RawTelemetryBatch)
    raw_batch: Optional[RawTelemetryBatch] = None
    if isinstance(raw_input, dict):
        raw_batch, parse_issues = parse_raw_telemetry_batch_with_issues(
            raw_input,
            strict=config.strict_parsing,
        )
        issues.extend(parse_issues)
        if raw_batch is None:
            stage_status["ingestion"] = "FAILED_CLOSED"
            for st in ("validation", "features", "loading", "phase_imbalance", "thermal"):
                stage_status[st] = "SKIPPED_UPSTREAM_FAILED"
            if config.anomaly_config is not None:
                stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
            if config.decision_policy is not None:
                stage_status["decision_support"] = "SKIPPED_UPSTREAM_FAILED"
            return _fail_closed_result(
                telemetry_digest=telemetry_digest,
                config_digest=config_digest,
                config=config,
                asset_id=None,
                issues=issues,
                stage_status=stage_status,
            )
        stage_status["ingestion"] = "COMPLETED"
    elif isinstance(raw_input, RawTelemetryBatch):
        raw_batch = raw_input
        stage_status["ingestion"] = "PROVIDED_BATCH"
    else:
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.CRITICAL,
                code="ERR_INVALID_PAYLOAD",
                message=(
                    f"raw_input must be a dict payload or RawTelemetryBatch, "
                    f"got {type(raw_input).__name__}."
                ),
                field_name="raw_input",
                timestamp=None,
            )
        )
        stage_status["ingestion"] = "FAILED_CLOSED"
        for st in ("validation", "features", "loading", "phase_imbalance", "thermal"):
            stage_status[st] = "SKIPPED_UPSTREAM_FAILED"
        if config.anomaly_config is not None:
            stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
        if config.decision_policy is not None:
            stage_status["decision_support"] = "SKIPPED_UPSTREAM_FAILED"
        return _fail_closed_result(
            telemetry_digest=telemetry_digest,
            config_digest=config_digest,
            config=config,
            asset_id=None,
            issues=issues,
            stage_status=stage_status,
        )

    # 2. Pipeline boundary guards: strict asset identity & strict UTC timestamps
    batch_asset_id = raw_batch.asset_id
    if not _is_valid_asset_id(batch_asset_id):
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.CRITICAL,
                code=ERR_ASSET_ID_MISMATCH,
                message=f"RawTelemetryBatch has invalid asset_id {batch_asset_id!r}.",
                field_name="asset_id",
                timestamp=None,
            )
        )
        stage_status["validation"] = "FAILED_CLOSED"
        for st in ("features", "loading", "phase_imbalance", "thermal"):
            stage_status[st] = "SKIPPED_UPSTREAM_FAILED"
        if config.anomaly_config is not None:
            stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
        if config.decision_policy is not None:
            stage_status["decision_support"] = "SKIPPED_UPSTREAM_FAILED"
        return _fail_closed_result(
            telemetry_digest=telemetry_digest,
            config_digest=config_digest,
            config=config,
            asset_id=None,
            issues=issues,
            stage_status=stage_status,
        )

    if config.asset_spec is not None:
        if not _is_valid_asset_id(config.asset_spec.asset_id) or config.asset_spec.asset_id != batch_asset_id:
            issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_ASSET_ID_MISMATCH,
                    message=(
                        f"Batch asset_id {batch_asset_id!r} does not match "
                        f"TransformerAssetSpec asset_id {config.asset_spec.asset_id!r}."
                    ),
                    field_name="asset_id",
                    timestamp=None,
                )
            )
            stage_status["validation"] = "FAILED_CLOSED"
            for st in ("features", "loading", "phase_imbalance", "thermal"):
                stage_status[st] = "SKIPPED_UPSTREAM_FAILED"
            if config.anomaly_config is not None:
                stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
            if config.decision_policy is not None:
                stage_status["decision_support"] = "SKIPPED_UPSTREAM_FAILED"
            return _fail_closed_result(
                telemetry_digest=telemetry_digest,
                config_digest=config_digest,
                config=config,
                asset_id=batch_asset_id,
                issues=issues,
                stage_status=stage_status,
                nominal_interval_seconds=float(raw_batch.nominal_interval_seconds),
            )

    boundary_failed = False
    for idx, rec in enumerate(raw_batch.records):
        if not _is_valid_asset_id(rec.asset_id) or rec.asset_id != batch_asset_id:
            issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_ASSET_ID_MISMATCH,
                    message=(
                        f"Record at index {idx} has asset_id {rec.asset_id!r}, "
                        f"which does not match batch asset_id {batch_asset_id!r}."
                    ),
                    field_name=f"records[{idx}].asset_id",
                    timestamp=None,
                )
            )
            boundary_failed = True
        try:
            _validate_strict_utc_timestamp(rec.timestamp, f"records[{idx}].timestamp")
        except ValueError as ex:
            issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_NON_UTC_TIMESTAMP",
                    message=str(ex),
                    field_name=f"records[{idx}].timestamp",
                    timestamp=None,
                )
            )
            boundary_failed = True
    if boundary_failed:
        stage_status["validation"] = "FAILED_CLOSED"
        for st in ("features", "loading", "phase_imbalance", "thermal"):
            stage_status[st] = "SKIPPED_UPSTREAM_FAILED"
        if config.anomaly_config is not None:
            stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
        if config.decision_policy is not None:
            stage_status["decision_support"] = "SKIPPED_UPSTREAM_FAILED"
        return _fail_closed_result(
            telemetry_digest=telemetry_digest,
            config_digest=config_digest,
            config=config,
            asset_id=batch_asset_id,
            issues=issues,
            stage_status=stage_status,
            nominal_interval_seconds=float(raw_batch.nominal_interval_seconds),
        )

    # 3. Telemetry Validation (Step 2)
    validator = TelemetryValidator(config=config.validation_config, asset_spec=config.asset_spec)
    validated_batch, val_issues = validator.validate_batch(raw_batch)
    issues.extend(val_issues)
    stage_status["validation"] = "COMPLETED"

    if not validated_batch.records:
        for st in ("features", "loading", "phase_imbalance", "thermal"):
            stage_status[st] = "SKIPPED_EMPTY_BATCH"
        if config.anomaly_config is not None:
            stage_status["anomaly"] = "SKIPPED_EMPTY_BATCH"
        if config.decision_policy is not None:
            stage_status["decision_support"] = "SKIPPED_EMPTY_BATCH"
        return _fail_closed_result(
            telemetry_digest=telemetry_digest,
            config_digest=config_digest,
            config=config,
            asset_id=batch_asset_id,
            issues=issues,
            stage_status=stage_status,
            validation_summary=validated_batch.validation_summary,
            nominal_interval_seconds=float(validated_batch.nominal_interval_seconds),
        )

    # Enforce strict UTC on validated record timestamps as well
    window_start = validated_batch.records[0].timestamp
    window_end = validated_batch.records[-1].timestamp
    duplicate_timestamps = _find_duplicate_timestamps(validated_batch)
    batch_timestamps = {rec.timestamp for rec in validated_batch.records}

    # Emit deterministic INFO diagnostics for unmatched sidecar timestamps
    _emit_unmatched_sidecar_diagnostics(
        batch_timestamps=batch_timestamps,
        sidecar_maps=[
            (
                "voltage_phasors_by_ts",
                config.imbalance_config.voltage_phasors_by_ts
                if config.imbalance_config is not None
                else None,
            ),
            (
                "current_phasors_by_ts",
                config.imbalance_config.current_phasors_by_ts
                if config.imbalance_config is not None
                else None,
            ),
            (
                "ambient_temp_by_ts",
                config.thermal_config.ambient_temp_by_ts
                if config.thermal_config is not None
                else None,
            ),
            (
                "top_oil_temp_by_ts",
                config.thermal_config.top_oil_temp_by_ts
                if config.thermal_config is not None
                else None,
            ),
            (
                "hot_spot_temp_by_ts",
                config.thermal_config.hot_spot_temp_by_ts
                if config.thermal_config is not None
                else None,
            ),
        ],
        issues=issues,
    )

    # 4. Deterministic Electrical Calculations (Step 3)
    feature_engine = ElectricalCalculationEngine(asset_spec=config.asset_spec)
    features_list, feat_issues = feature_engine.compute_batch_features(validated_batch)
    issues.extend(feat_issues)

    if not features_list or len(features_list) != len(validated_batch.records):
        stage_status["features"] = "FAILED_CLOSED"
        for st in ("loading", "phase_imbalance", "thermal"):
            stage_status[st] = "SKIPPED_UPSTREAM_FAILED"
        if config.anomaly_config is not None:
            stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
        run_id = _compute_deterministic_run_id(
            telemetry_digest,
            config_digest,
            batch_asset_id,
            config.pipeline_version,
            window_start,
            window_end,
        )
        return ScientificPipelineResult(
            run_id=run_id,
            asset_id=batch_asset_id,
            time_window_start=window_start,
            time_window_end=window_end,
            pipeline_version=config.pipeline_version,
            provenance=_build_provenance(config, telemetry_digest, batch_asset_id, {}),
            validation_summary=validated_batch.validation_summary,
            issues=issues,
            stage_status=stage_status,
            config_digest=config_digest,
            nominal_interval_seconds=float(validated_batch.nominal_interval_seconds),
        )
    stage_status["features"] = "COMPLETED"

    # 5. Transformer Loading (Step 4 — per-record aligned + aggregate batch)
    record_loadings: List[TransformerLoadingResult] = []
    batch_loading: Optional[TransformerLoadingResult] = None
    if config.asset_spec is None:
        stage_status["loading"] = "SKIPPED_MISSING_ASSET_SPEC"
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.INFO,
                code="INFO_STAGE_SKIPPED",
                message="Step 4 (loading) skipped: TransformerAssetSpec was not provided.",
                field_name="asset_spec",
                timestamp=None,
            )
        )
    else:
        loading_has_critical = False
        for rec, feat in zip(validated_batch.records, features_list):
            rec_load, rec_load_issues = calculate_record_loading(
                apparent_power=feat.apparent_power_kva,
                asset_spec=config.asset_spec,
                timestamp=rec.timestamp,
            )
            issues.extend(rec_load_issues)
            if any(i.severity == IssueSeverity.CRITICAL for i in rec_load_issues):
                loading_has_critical = True
            if rec_load is not None:
                record_loadings.append(rec_load)
            else:
                # Preserve chronological slot with explicit MISSING loading (never fabricate 0.0)
                record_loadings.append(
                    TransformerLoadingResult(
                        is_computed=False,
                        loading_ratio_pu=Measurement.create_missing(
                            unit="pu",
                            timestamp=rec.timestamp,
                            reason="Record loading unavailable from upstream apparent power",
                        ),
                    )
                )

        batch_loading, batch_load_issues = calculate_batch_loading(
            features_list=features_list,
            asset_spec=config.asset_spec,
            nominal_interval_seconds=validated_batch.nominal_interval_seconds,
            max_gap_seconds=config.max_gap_seconds,
        )
        issues.extend(batch_load_issues)
        if any(i.severity == IssueSeverity.CRITICAL for i in batch_load_issues):
            loading_has_critical = True
        rec_loading_computed = sum(1 for r in record_loadings if r.is_computed)
        batch_ok = batch_loading is not None and batch_loading.is_computed
        if rec_loading_computed == 0 and not batch_ok:
            stage_status["loading"] = "FAILED_CLOSED"
        elif rec_loading_computed < len(record_loadings) or not batch_ok or loading_has_critical:
            stage_status["loading"] = "PARTIAL"
        else:
            stage_status["loading"] = "COMPLETED"

    # 6. Phase Imbalance & Symmetrical Components (Step 6)
    phase_imbalances: List[PhaseImbalanceResult] = []
    if config.asset_spec is None:
        stage_status["phase_imbalance"] = "SKIPPED_MISSING_ASSET_SPEC"
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.INFO,
                code="INFO_STAGE_SKIPPED",
                message="Step 6 (phase_imbalance) skipped: TransformerAssetSpec was not provided.",
                field_name="asset_spec",
                timestamp=None,
            )
        )
    else:
        imb_cfg = config.imbalance_config
        v_map = imb_cfg.voltage_phasors_by_ts if imb_cfg is not None else None
        i_map = imb_cfg.current_phasors_by_ts if imb_cfg is not None else None
        derating_cfg = imb_cfg.derating_config if imb_cfg is not None else None

        imbalance_inputs: List[PhaseImbalanceInput] = []
        imb_sidecar_critical = False
        for idx, (rec, feat) in enumerate(zip(validated_batch.records, features_list)):
            ts = rec.timestamp
            is_ambiguous_ts = ts in duplicate_timestamps

            v_tp = None
            if v_map is not None and ts in v_map:
                if is_ambiguous_ts:
                    imb_sidecar_critical = True
                    issues.append(
                        ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code="ERR_AMBIGUOUS_SIDECAR_TIMESTAMP",
                            message=(
                                f"Cannot align voltage_phasors_by_ts sidecar at duplicate timestamp "
                                f"{ts.isoformat()}."
                            ),
                            field_name="voltage_phasors_by_ts",
                            timestamp=ts,
                        )
                    )
                else:
                    v_ts_issue = _validate_phasor_sidecar_timestamp(
                        v_map[ts], ts, "voltage_phasors_by_ts"
                    )
                    if v_ts_issue is not None:
                        imb_sidecar_critical = True
                        issues.append(v_ts_issue)
                    else:
                        v_tp = v_map[ts]

            i_tp = None
            if i_map is not None and ts in i_map:
                if is_ambiguous_ts:
                    imb_sidecar_critical = True
                    issues.append(
                        ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code="ERR_AMBIGUOUS_SIDECAR_TIMESTAMP",
                            message=(
                                f"Cannot align current_phasors_by_ts sidecar at duplicate timestamp "
                                f"{ts.isoformat()}."
                            ),
                            field_name="current_phasors_by_ts",
                            timestamp=ts,
                        )
                    )
                else:
                    i_ts_issue = _validate_phasor_sidecar_timestamp(
                        i_map[ts], ts, "current_phasors_by_ts"
                    )
                    if i_ts_issue is not None:
                        imb_sidecar_critical = True
                        issues.append(i_ts_issue)
                    else:
                        i_tp = i_map[ts]

            rec_loading_for_imb = record_loadings[idx] if idx < len(record_loadings) else None
            imbalance_inputs.append(
                PhaseImbalanceInput(
                    features=feat,
                    loading=rec_loading_for_imb,
                    voltage_three_phase=v_tp,
                    current_three_phase=i_tp,
                    asset_spec=config.asset_spec,
                    operational_limits=config.asset_spec.operational_limits,
                    derating_config=derating_cfg,
                )
            )

        imbalance_engine = PhaseImbalanceEngine(
            asset_spec=config.asset_spec,
            operational_limits=config.asset_spec.operational_limits,
        )
        phase_imbalances, imb_issues = imbalance_engine.compute_batch_imbalance(imbalance_inputs)
        issues.extend(imb_issues)
        imb_computed = sum(1 for r in phase_imbalances if _imbalance_has_computed_metric(r))
        imb_has_critical = imb_sidecar_critical or any(
            i.severity == IssueSeverity.CRITICAL for i in imb_issues
        )
        stage_status["phase_imbalance"] = _resolve_stage_status(
            computed_count=imb_computed,
            total_count=len(imbalance_inputs),
            has_critical_issue=imb_has_critical,
        )

    # 7. Thermal & Insulation-Aging Analysis (Step 5)
    thermal_states: List[ThermalStateResult] = []
    if config.thermal_config is None:
        stage_status["thermal"] = "SKIPPED_MISSING_CONFIG"
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.INFO,
                code="INFO_STAGE_SKIPPED",
                message=(
                    "Step 5 (thermal) skipped: explicit ThermalPipelineConfig "
                    "(insulation_system, thermal_model_standard, aging_standard) was not provided."
                ),
                field_name="thermal_config",
                timestamp=None,
            )
        )
    elif not record_loadings:
        stage_status["thermal"] = "SKIPPED_MISSING_ASSET_SPEC"
        issues.append(
            ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.INFO,
                code="INFO_STAGE_SKIPPED",
                message="Step 5 (thermal) skipped: per-record loading results unavailable.",
                field_name="record_loadings",
                timestamp=None,
            )
        )
    else:
        amb_series, oil_series, hs_series, th_sidecar_critical = _extract_thermal_series(
            validated_batch=validated_batch,
            config=config,
            duplicate_timestamps=duplicate_timestamps,
            issues=issues,
        )
        thermal_input = ThermalAnalysisInput(
            asset_id=batch_asset_id,
            loading_results=record_loadings,
            thermal_parameters=config.thermal_config.thermal_parameters,
            insulation_system=config.thermal_config.insulation_system,
            thermal_model_standard=config.thermal_config.thermal_model_standard,
            aging_standard=config.thermal_config.aging_standard,
            ambient_temperature_series=amb_series,
            measured_top_oil_series=oil_series,
            measured_hot_spot_series=hs_series,
            initial_prior_thermal_state=config.thermal_config.initial_prior_thermal_state,
            continuity_tolerance_seconds=config.thermal_config.continuity_tolerance_seconds,
            asset_spec=config.asset_spec,
        )
        thermal_states, thermal_issues = ThermalCalculationEngine().analyze_batch(thermal_input)
        issues.extend(thermal_issues)
        th_computed = sum(1 for s in thermal_states if s.is_computed)
        th_has_critical = th_sidecar_critical or any(
            i.severity == IssueSeverity.CRITICAL for i in thermal_issues
        )
        stage_status["thermal"] = _resolve_stage_status(
            computed_count=th_computed,
            total_count=len(thermal_states),
            has_critical_issue=th_has_critical,
        )

    # 8. Provenance, Evidence Tally & Deterministic Assembly
    evidence_tally = _build_evidence_tally(
        features=features_list,
        record_loadings=record_loadings,
        batch_loading=batch_loading,
        phase_imbalances=phase_imbalances,
        thermal_states=thermal_states,
    )
    provenance = _build_provenance(
        config=config,
        telemetry_digest=telemetry_digest,
        asset_id=batch_asset_id,
        evidence_tally=evidence_tally,
    )
    run_id = _compute_deterministic_run_id(
        telemetry_digest=telemetry_digest,
        config_digest=config_digest,
        asset_id=batch_asset_id,
        pipeline_version=config.pipeline_version,
        window_start=window_start,
        window_end=window_end,
    )

    pipeline_result = ScientificPipelineResult(
        run_id=run_id,
        asset_id=batch_asset_id,
        time_window_start=window_start,
        time_window_end=window_end,
        pipeline_version=config.pipeline_version,
        provenance=provenance,
        validation_summary=validated_batch.validation_summary,
        electrical_features=features_list,
        record_loadings=record_loadings,
        batch_loading=batch_loading,
        phase_imbalances=phase_imbalances,
        thermal_states=thermal_states,
        issues=issues,
        stage_status=stage_status,
        config_digest=config_digest,
        nominal_interval_seconds=float(validated_batch.nominal_interval_seconds),
    )

    # 9. Optional Anomaly Detection (Stage 4.7) — consumes FULL ScientificPipelineResult
    if config.anomaly_config is not None:
        # F-A2: Fail closed cleanly on baseline asset mismatch while preserving all valid Steps 1–6 outputs.
        baseline_spec = config.anomaly_baseline_spec
        if baseline_spec is not None and (
            not _is_valid_asset_id(baseline_spec.asset_id)
            or baseline_spec.asset_id != batch_asset_id
        ):
            mismatch_issues = list(issues) + [
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_ASSET_ID_MISMATCH,
                    message=(
                        f"anomaly_baseline_spec.asset_id {baseline_spec.asset_id!r} does not match "
                        f"pipeline asset_id {batch_asset_id!r}. Anomaly execution skipped without "
                        f"discarding valid Steps 1–6 outputs."
                    ),
                    field_name="anomaly_baseline_spec.asset_id",
                    timestamp=None,
                )
            ]
            final_stage_status = dict(stage_status)
            final_stage_status["anomaly"] = "SKIPPED_UPSTREAM_FAILED"
            if config.decision_policy is not None:
                final_stage_status["decision_support"] = "SKIPPED_UPSTREAM_FAILED"
            return ScientificPipelineResult(
                run_id=pipeline_result.run_id,
                asset_id=pipeline_result.asset_id,
                time_window_start=pipeline_result.time_window_start,
                time_window_end=pipeline_result.time_window_end,
                pipeline_version=pipeline_result.pipeline_version,
                provenance=pipeline_result.provenance,
                validation_summary=pipeline_result.validation_summary,
                electrical_features=pipeline_result.electrical_features,
                record_loadings=pipeline_result.record_loadings,
                batch_loading=pipeline_result.batch_loading,
                phase_imbalances=pipeline_result.phase_imbalances,
                thermal_states=pipeline_result.thermal_states,
                issues=mismatch_issues,
                stage_status=final_stage_status,
                config_digest=pipeline_result.config_digest,
                nominal_interval_seconds=pipeline_result.nominal_interval_seconds,
                anomaly_assessment=None,
                decision_assessment=None,
            )

        from scientific.anomaly.contracts import AnomalyDetectionInput
        from scientific.anomaly.engine import TransformerAnomalyEngine

        anom_input = AnomalyDetectionInput(
            pipeline_result=pipeline_result,
            config=config.anomaly_config,
            asset_spec=config.asset_spec,
            baseline_spec=baseline_spec,
            nominal_interval_seconds=float(validated_batch.nominal_interval_seconds),
        )
        anomaly_result = TransformerAnomalyEngine().assess(anom_input)
        final_stage_status = dict(stage_status)
        final_stage_status["anomaly"] = anomaly_result.evaluation_status or "FAILED_CLOSED"
        pipeline_result = ScientificPipelineResult(
            run_id=pipeline_result.run_id,
            asset_id=pipeline_result.asset_id,
            time_window_start=pipeline_result.time_window_start,
            time_window_end=pipeline_result.time_window_end,
            pipeline_version=pipeline_result.pipeline_version,
            provenance=pipeline_result.provenance,
            validation_summary=pipeline_result.validation_summary,
            electrical_features=pipeline_result.electrical_features,
            record_loadings=pipeline_result.record_loadings,
            batch_loading=pipeline_result.batch_loading,
            phase_imbalances=pipeline_result.phase_imbalances,
            thermal_states=pipeline_result.thermal_states,
            issues=pipeline_result.issues,
            stage_status=final_stage_status,
            config_digest=pipeline_result.config_digest,
            nominal_interval_seconds=pipeline_result.nominal_interval_seconds,
            anomaly_assessment=anomaly_result,
        )

    # 10. Optional Operational Decision Support (Stage 5.4) — consumes FULL pipeline + anomaly result
    if config.decision_policy is not None:
        from scientific.decisions.adapters.transformer import TransformerRuleAdapter
        from scientific.decisions.contracts import DecisionAssessmentInput
        from scientific.decisions.engine import DecisionSupportEngine

        dec_input = DecisionAssessmentInput(
            pipeline_result=pipeline_result,
            policy=config.decision_policy,
            asset_spec=config.asset_spec,
            operational_context=config.decision_operational_context,
            tenant_id=config.decision_tenant_id,
        )
        decision_result = DecisionSupportEngine(adapter=TransformerRuleAdapter()).assess(dec_input)
        dec_stage_status = dict(pipeline_result.stage_status)
        dec_stage_status["decision_support"] = decision_result.evaluation_status.value
        return ScientificPipelineResult(
            run_id=pipeline_result.run_id,
            asset_id=pipeline_result.asset_id,
            time_window_start=pipeline_result.time_window_start,
            time_window_end=pipeline_result.time_window_end,
            pipeline_version=pipeline_result.pipeline_version,
            provenance=pipeline_result.provenance,
            validation_summary=pipeline_result.validation_summary,
            electrical_features=pipeline_result.electrical_features,
            record_loadings=pipeline_result.record_loadings,
            batch_loading=pipeline_result.batch_loading,
            phase_imbalances=pipeline_result.phase_imbalances,
            thermal_states=pipeline_result.thermal_states,
            issues=pipeline_result.issues,
            stage_status=dec_stage_status,
            config_digest=pipeline_result.config_digest,
            nominal_interval_seconds=pipeline_result.nominal_interval_seconds,
            anomaly_assessment=pipeline_result.anomaly_assessment,
            decision_assessment=decision_result,
        )

    return pipeline_result
