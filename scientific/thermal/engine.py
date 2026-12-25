"""
GridPulse — Transformer Thermal Analysis & Insulation Degradation Engine
Part of scientific.thermal.

Phase 2 Step 5: Complete Scientific Calculation Engine (v2.5.0 Specification).
Provides:
1. Standard-specific differential thermal models: IEEE Std C57.91 vs IEC 60076-7.
2. Verified parameter provenance filtering (rejection of generic assumptions).
3. Telemetry preservation (no synthetic ambient, preservation of anomalous readings).
4. Zero speculative initial thermal states (strict quarantine on missing prior states).
5. Continuity break detection and independent post-gap sensor recovery.
6. Independent evaluation of IEEE F_AA and IEC V degradation kinetics.
7. Mandatory explicit aging standard selection for loss-of-life integration.
8. Forward-interval Riemann integration matching Phase 2 Step 4 semantics.
9. Strict evidence propagation: MEASURED -> CALCULATED vs MODELED -> MODELED.
10. Validated asset-specific reference-life normalization (elimination of universal 180k denominator).
"""

from datetime import datetime, timedelta
import math
from typing import Any, Dict, List, Optional, Tuple, Union
import uuid

from scientific.contracts.enums import (
    AgingStandardPreference,
    EvidenceClassification,
    InsulationSystemType,
    IssueSeverity,
    MeasurementQuality,
    ThermalModelStandard,
)
from scientific.contracts.issues import (
    ERR_ASSET_ID_MISMATCH,
    ERR_INVALID_LOADING_QUALITY,
    ERR_MISSING_TIMESTAMP,
    ERR_UNESTABLISHED_INITIAL_THERMAL_STATE,
    ERR_UNSPECIFIED_AGING_STANDARD,
    ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD,
    ERR_UNVALIDATED_THERMAL_PARAMETERS,
    ProcessingIssue,
    WARN_ANOMALOUS_MEASURED_GRADIENT,
    WARN_INCOMPLETE_INTEGRATION_WINDOW,
    WARN_NON_MONOTONIC_TIMESTAMPS,
    WARN_TELEMETRY_GAP,
    WARN_UNCONFIGURED_REFERENCE_LIFE,
)
from scientific.contracts.measurement import (
    CANONICAL_UNITS,
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)
from scientific.contracts.results import (
    ThermalIntervalResult,
    ThermalStateResult,
    TransformerLoadingResult,
)
from scientific.thermal.contracts import (
    ThermalAnalysisInput,
    ThermalModelParameters,
    validate_continuity_tolerance_seconds,
    validate_thermal_asset_id,
)
from scientific.thermal.solver import (
    IEEE_REF_TEMP_NON_UPGRADED_C,
    IEEE_REF_TEMP_UPGRADED_C,
    IEC_REF_TEMP_NON_UPGRADED_C,
    IEC_REF_TEMP_UPGRADED_C,
    calculate_iec_relative_ageing_rate,
    calculate_iec_ultimate_hot_spot_rise,
    calculate_iec_ultimate_top_oil_rise,
    calculate_ieee_aging_acceleration_factor,
    calculate_ieee_ultimate_hot_spot_rise,
    calculate_ieee_ultimate_top_oil_rise,
    solve_exponential_recurrence,
)


STAGE_NAME = "thermal_analysis_engine"

ERR_INVALID_ASSET_ID = "ERR_INVALID_ASSET_ID"
ERR_INVALID_CONTINUITY_TOLERANCE = "ERR_INVALID_CONTINUITY_TOLERANCE"
WARN_THERMAL_SERIES_LENGTH_MISMATCH = "WARN_THERMAL_SERIES_LENGTH_MISMATCH"
ERR_THERMAL_NUMERICAL_OVERFLOW = "ERR_THERMAL_NUMERICAL_OVERFLOW"

MODELED_REFERENCE_BASIS_ONE_STEP = "ONE_STEP_AHEAD_PRIOR_STATE"
MODELED_REFERENCE_LIMITATION = (
    "The modeled reference is teacher-forced and one-step-ahead using prior thermal state. "
    "Slow cumulative sensor-offset drift may therefore be damped. This reference is not "
    "independent model validation."
)

_QUALITY_RANK: Dict[MeasurementQuality, int] = {
    MeasurementQuality.GOOD: 0,
    MeasurementQuality.SUSPECT: 1,
    MeasurementQuality.MISSING: 2,
    MeasurementQuality.CALIBRATION_EXPIRED: 3,
    MeasurementQuality.OUT_OF_RANGE: 4,
    MeasurementQuality.BAD: 5,
}


def _worst_quality(a: MeasurementQuality, b: MeasurementQuality) -> MeasurementQuality:
    """Returns the more severe (less trustworthy) quality classification."""
    return a if _QUALITY_RANK.get(a, 0) >= _QUALITY_RANK.get(b, 0) else b


_EVIDENCE_RANK: Dict[EvidenceClassification, int] = {
    EvidenceClassification.MEASURED: 0,
    EvidenceClassification.CALCULATED: 1,
    EvidenceClassification.MODELED: 2,
    EvidenceClassification.INFERRED: 3,
    EvidenceClassification.UNKNOWN: 4,
}


def _worst_evidence(a: EvidenceClassification, b: EvidenceClassification) -> EvidenceClassification:
    """Returns the more conservative (weaker) evidence classification."""
    return a if _EVIDENCE_RANK.get(a, 0) >= _EVIDENCE_RANK.get(b, 0) else b


def _modeled_output_evidence(ev: EvidenceClassification) -> EvidenceClassification:
    """
    Preserves weaker evidence conservatively for derived thermal model outputs:
    - UNKNOWN  -> UNKNOWN
    - INFERRED -> INFERRED (never upgraded to MODELED or CALCULATED)
    - Otherwise (MEASURED / CALCULATED / MODELED) -> MODELED
    """
    if ev in (EvidenceClassification.UNKNOWN, EvidenceClassification.INFERRED):
        return ev
    return EvidenceClassification.MODELED


def _is_usable_scalar_temperature(raw_value: Any) -> bool:
    """
    Returns True iff raw_value is a real, non-bool, finite numeric scalar.
    Rejects None, bool, non-numeric types (e.g., str, complex), NaN, +/-Inf,
    and integers that overflow float conversion.
    """
    return is_finite_real(raw_value)


def _validate_thermal_timestamp(
    raw_ts: Any,
    context: str,
) -> Tuple[Optional[datetime], Optional[str], Optional[str]]:
    """
    Validates an authoritative thermal timestamp strictly as UTC (offset == 0).
    Never coerces naive/non-UTC timestamps and never synthesizes wall-clock time.

    Returns:
        (validated_utc_datetime, error_code, error_message)
    """
    if raw_ts is None:
        return (
            None,
            ERR_MISSING_TIMESTAMP,
            (
                f"{context} timestamp is missing. Authoritative loading_ratio_pu.timestamp "
                f"is required; wall-clock and fallback timestamps are prohibited."
            ),
        )
    if isinstance(raw_ts, str):
        return (
            None,
            "ERR_MALFORMED_TIMESTAMP",
            f"{context} timestamp '{raw_ts}' is malformed or unsupported; expected a timezone-aware UTC datetime.",
        )
    if not isinstance(raw_ts, datetime):
        return (
            None,
            "ERR_INVALID_TIMESTAMP_TYPE",
            f"{context} timestamp has unsupported type '{type(raw_ts).__name__}'; expected a timezone-aware UTC datetime.",
        )
    try:
        _validate_strict_utc_timestamp(raw_ts, f"{context} timestamp")
    except ValueError as ex:
        is_naive = raw_ts.tzinfo is None or raw_ts.tzinfo.utcoffset(raw_ts) is None
        code = "ERR_TIMEZONE_NAIVE" if is_naive else "ERR_NON_UTC_TIMESTAMP"
        return None, code, str(ex)
    return raw_ts, None, None


class ThermalCalculationEngine:
    """
    Deterministic, production-grade engine executing transformer thermal modeling
    and insulation loss-of-life analytics.
    """

    def __init__(self, engine_version: str = "2.5.0") -> None:
        self.engine_version = engine_version

    def analyze_batch(
        self,
        input_data: ThermalAnalysisInput,
    ) -> Tuple[List[ThermalStateResult], List[ProcessingIssue]]:
        """
        Executes thermal modeling and loss-of-life integration over an ordered sequence
        of transformer loading records.
        """
        all_issues: List[ProcessingIssue] = []

        # ----------------------------------------------------------------------
        # 0. Defensive Runtime Guards for Asset Identity (N-08) & Tolerance (N-02)
        # ----------------------------------------------------------------------
        # Executes BEFORE parameter validation, chronology, provenance creation,
        # or state initialization (including when loading_results is empty) to
        # protect against bypassed or mutated ThermalAnalysisInput instances.
        runtime_guard_failed = False
        validated_asset_id: Optional[str] = None
        try:
            validated_asset_id = validate_thermal_asset_id(input_data.asset_id)
        except ValueError as ex:
            all_issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_INVALID_ASSET_ID,
                    message=str(ex),
                    field_name="asset_id",
                    timestamp=None,
                )
            )
            runtime_guard_failed = True

        tol_seconds: Optional[float] = None
        try:
            tol_seconds = validate_continuity_tolerance_seconds(input_data.continuity_tolerance_seconds)
        except ValueError as ex:
            all_issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_INVALID_CONTINUITY_TOLERANCE,
                    message=str(ex),
                    field_name="continuity_tolerance_seconds",
                    timestamp=None,
                )
            )
            runtime_guard_failed = True

        if runtime_guard_failed or validated_asset_id is None or tol_seconds is None:
            return [], all_issues

        # ----------------------------------------------------------------------
        # 1. Validation of Mandatory Standards & Parameters
        # ----------------------------------------------------------------------
        model_standard = input_data.thermal_model_standard
        if model_standard is None or model_standard not in {ThermalModelStandard.IEEE, ThermalModelStandard.IEC}:
            all_issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD,
                    message=(
                        "thermal_model_standard must be explicitly specified as either "
                        "ThermalModelStandard.IEEE or ThermalModelStandard.IEC. No default fallback exists."
                    ),
                    field_name="thermal_model_standard",
                )
            )
            thermal_model_valid = False
        else:
            thermal_model_valid = True

        aging_standard = input_data.aging_standard
        if aging_standard is None or aging_standard not in {AgingStandardPreference.IEEE, AgingStandardPreference.IEC}:
            all_issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_UNSPECIFIED_AGING_STANDARD,
                    message=(
                        "aging_standard must be explicitly specified as either "
                        "AgingStandardPreference.IEEE or AgingStandardPreference.IEC. "
                        "No default fallback exists. Loss-of-life integration is prohibited."
                    ),
                    field_name="aging_standard",
                )
            )
            aging_standard_valid = False
        else:
            aging_standard_valid = True

        # Parameter validation
        parameters = input_data.thermal_parameters
        if parameters is None:
            all_issues.append(
                ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_UNVALIDATED_THERMAL_PARAMETERS,
                    message="thermal_parameters is None. High-consequence modeled calculations require verified parameters.",
                    field_name="thermal_parameters",
                )
            )
            parameters_valid = False
        elif thermal_model_valid:
            param_issues = parameters.validate_for_high_consequence(
                model_standard,
                stage=STAGE_NAME,
                expected_asset_id=validated_asset_id,
            )
            all_issues.extend(param_issues)
            has_param_errors = any(i.severity == IssueSeverity.CRITICAL for i in param_issues)
            parameters_valid = not has_param_errors
        else:
            parameters_valid = False

        # Loading records inspection & auxiliary thermal-series length diagnostics (N-06)
        loading_records = input_data.loading_results
        n_samples = len(loading_records)
        amb_series = input_data.ambient_temperature_series
        oil_series = input_data.measured_top_oil_series
        hs_series = input_data.measured_hot_spot_series

        series_mismatch_issues: List[ProcessingIssue] = []
        series_mismatch_meta: Dict[str, Dict[str, Any]] = {}
        for series_name, series_values in (
            ("ambient_temperature_series", amb_series),
            ("measured_top_oil_series", oil_series),
            ("measured_hot_spot_series", hs_series),
        ):
            if series_values is None:
                continue
            actual_len = len(series_values)
            if actual_len != n_samples:
                unmatched_count = abs(actual_len - n_samples)
                if actual_len < n_samples:
                    mismatch_kind = "short"
                    detail = (
                        f"Positions {actual_len}..{n_samples - 1} are missing and remain None "
                        f"(no values are fabricated)."
                    )
                    meta_entry: Dict[str, Any] = {
                        "mismatch_kind": mismatch_kind,
                        "expected_length": n_samples,
                        "actual_length": actual_len,
                        "unmatched_count": unmatched_count,
                        "missing_indices": list(range(actual_len, n_samples)),
                    }
                else:
                    mismatch_kind = "long"
                    trailing_indices = list(range(n_samples, actual_len))
                    trailing_entries = list(series_values[n_samples:])
                    preview_items = trailing_entries[:10]
                    preview = repr(preview_items) if len(trailing_entries) <= 10 else f"{repr(preview_items)[:-1]}, ...]"
                    detail = (
                        f"Unmatched trailing entries at indices {n_samples}..{actual_len - 1} "
                        f"({preview}) have no corresponding loading record and are preserved in diagnostics."
                    )
                    meta_entry = {
                        "mismatch_kind": mismatch_kind,
                        "expected_length": n_samples,
                        "actual_length": actual_len,
                        "unmatched_count": unmatched_count,
                        "unmatched_trailing_indices": trailing_indices,
                        "unmatched_trailing_entries": trailing_entries,
                    }
                mismatch_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.WARNING,
                    code=WARN_THERMAL_SERIES_LENGTH_MISMATCH,
                    message=(
                        f"Auxiliary series '{series_name}' length mismatch: expected {n_samples}, "
                        f"actual {actual_len}, unmatched entries={unmatched_count}. {detail}"
                    ),
                    field_name=series_name,
                    timestamp=None,
                )
                series_mismatch_issues.append(mismatch_issue)
                all_issues.append(mismatch_issue)
                series_mismatch_meta[series_name] = meta_entry

        if not loading_records:
            return [], all_issues

        # ----------------------------------------------------------------------
        # 2. Extract Authoritative Sample Timestamps & Verify Chronology
        # ----------------------------------------------------------------------
        # Founder-approved strict timestamp policy (Stage 3.4.1 / S-12a, N-03, N-05):
        # - ONLY loading_ratio_pu.timestamp is authoritative.
        # - peak_loading_timestamp and calculation_provenance timestamps are NEVER used.
        # - Zero wall-clock fallback and zero silent timezone coercion.
        timestamps: List[Optional[datetime]] = []
        timestamp_errors: List[Optional[Tuple[str, str]]] = []
        has_chronology_error = False

        for i, lr in enumerate(loading_records):
            raw_ts = (
                lr.loading_ratio_pu.timestamp
                if (lr is not None and lr.loading_ratio_pu is not None)
                else None
            )
            valid_ts, ts_code, ts_msg = _validate_thermal_timestamp(
                raw_ts, f"Sample {i} loading_ratio_pu"
            )
            timestamps.append(valid_ts)
            if ts_msg is not None:
                timestamp_errors.append((ts_code or ERR_MISSING_TIMESTAMP, ts_msg))
                has_chronology_error = True
            else:
                timestamp_errors.append(None)

        # Check timestamp ordering across consecutive valid timestamps
        for i in range(n_samples - 1):
            t_cur = timestamps[i]
            t_nxt = timestamps[i + 1]
            if t_cur is None or t_nxt is None:
                has_chronology_error = True
                continue
            if t_nxt <= t_cur:
                has_chronology_error = True
                if t_nxt == t_cur:
                    msg = (
                        f"Duplicate timestamp encountered at index {i} and {i+1} "
                        f"({t_cur.isoformat()}). Forward interval duration is zero."
                    )
                else:
                    msg = (
                        f"Out-of-order timestamp at index {i+1} ({t_nxt.isoformat()}) "
                        f"precedes earlier timestamp at index {i} ({t_cur.isoformat()}). "
                        f"Chronological sequence violated."
                    )
                all_issues.append(
                    ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.WARNING,
                        code=WARN_NON_MONOTONIC_TIMESTAMPS,
                        message=msg,
                        field_name="timestamp",
                    )
                )

        tolerance_hours = tol_seconds / 3600.0

        # State tracking across steps
        delta_oil_prev: Optional[float] = None
        delta_hs_prev: Optional[float] = None
        oil_from_prior_state: bool = False
        hs_from_prior_state: bool = False
        prev_step_severed: bool = False
        prev_step_oil_quality: MeasurementQuality = MeasurementQuality.GOOD
        prev_step_hs_quality: MeasurementQuality = MeasurementQuality.GOOD
        prev_step_oil_evidence: EvidenceClassification = EvidenceClassification.MODELED
        prev_step_hs_evidence: EvidenceClassification = EvidenceClassification.MODELED
        has_incomplete_interval: bool = False
        batch_has_suspect: bool = False
        step_results: List[ThermalStateResult] = []

        _unusable_loading_qualities = frozenset({
            MeasurementQuality.BAD,
            MeasurementQuality.OUT_OF_RANGE,
            MeasurementQuality.MISSING,
            MeasurementQuality.CALIBRATION_EXPIRED,
        })

        # ----------------------------------------------------------------------
        # 3. Main Step Execution Loop
        # ----------------------------------------------------------------------
        for k in range(n_samples):
            step_issues: List[ProcessingIssue] = []
            ts_k = timestamps[k]
            ts_err = timestamp_errors[k]
            lr_k = loading_records[k]

            # Quarantine sample immediately if authoritative timestamp is missing/invalid.
            if ts_k is None:
                err_code, err_msg = ts_err if ts_err is not None else (
                    ERR_MISSING_TIMESTAMP,
                    f"Sample {k} lacks a valid authoritative UTC loading timestamp.",
                )
                ts_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=err_code,
                    message=err_msg,
                    field_name="timestamp",
                    timestamp=None,
                )
                step_issues.append(ts_issue)
                all_issues.append(ts_issue)

                load_meas = lr_k.loading_ratio_pu if lr_k is not None else None
                if load_meas is None or load_meas.value is None:
                    miss_load_issue = ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.CRITICAL,
                        code="ERR_INSUFFICIENT_TELEMETRY",
                        message=(
                            f"Loading ratio is missing for sample {k}. "
                            f"Zero loading is NEVER assumed; thermal propagation is halted."
                        ),
                        field_name="loading_ratio_pu",
                        timestamp=None,
                    )
                    step_issues.append(miss_load_issue)
                    all_issues.append(miss_load_issue)

                # Sever continuous thermal state across invalid timestamp sample.
                delta_oil_prev = None
                delta_hs_prev = None
                oil_from_prior_state = False
                hs_from_prior_state = False
                prev_step_oil_quality = MeasurementQuality.GOOD
                prev_step_hs_quality = MeasurementQuality.GOOD
                prev_step_oil_evidence = EvidenceClassification.MODELED
                prev_step_hs_evidence = EvidenceClassification.MODELED
                prev_step_severed = True
                has_incomplete_interval = True
                has_chronology_error = True

                q_raw_amb = amb_series[k] if (amb_series is not None and k < len(amb_series)) else None
                q_raw_oil = oil_series[k] if (oil_series is not None and k < len(oil_series)) else None
                q_raw_hs = hs_series[k] if (hs_series is not None and k < len(hs_series)) else None
                q_provenance: Dict[str, Any] = {
                    "engine_version": self.engine_version,
                    "asset_id": validated_asset_id,
                    "status": "QUARANTINED_INVALID_TIMESTAMP",
                    "thermal_model_standard": (
                        model_standard.value if hasattr(model_standard, "value") else str(model_standard)
                        if model_standard else None
                    ),
                    "aging_standard": (
                        aging_standard.value if hasattr(aging_standard, "value") else str(aging_standard)
                        if aging_standard else None
                    ),
                    "insulation_system": (
                        input_data.insulation_system.value
                        if hasattr(input_data.insulation_system, "value")
                        else str(input_data.insulation_system)
                    ),
                    "loading_ratio_pu": None,
                    "continuity_tolerance_seconds": tol_seconds,
                    "ambient_temperature_supplied": (q_raw_amb is not None),
                    "ambient_temperature_usable": _is_usable_scalar_temperature(q_raw_amb),
                    "measured_top_oil_supplied": (q_raw_oil is not None),
                    "measured_top_oil_usable": _is_usable_scalar_temperature(q_raw_oil),
                    "measured_hot_spot_supplied": (q_raw_hs is not None),
                    "measured_hot_spot_usable": _is_usable_scalar_temperature(q_raw_hs),
                }
                if series_mismatch_meta:
                    q_provenance["series_length_mismatches"] = dict(series_mismatch_meta)
                step_results.append(
                    ThermalStateResult(
                        is_computed=False,
                        forward_interval_result=None,
                        timestamp=None,
                        asset_id=validated_asset_id,
                        thermal_model_standard=model_standard if isinstance(model_standard, ThermalModelStandard) else None,
                        aging_standard=aging_standard if isinstance(aging_standard, AgingStandardPreference) else None,
                        insulation_system=input_data.insulation_system,
                        is_continuity_break=True,
                        is_thermal_quarantined=True,
                        issues=step_issues,
                        calculation_provenance=q_provenance,
                    )
                )
                continue

            # Ingest ambient (reject None, bool, non-numeric, NaN, Inf); never collapse None with empty []
            amb_missing_from_short_series = (amb_series is not None and k >= len(amb_series))
            raw_amb = amb_series[k] if (amb_series is not None and k < len(amb_series)) else None
            amb_usable = _is_usable_scalar_temperature(raw_amb)
            if amb_usable:
                amb_meas = Measurement(
                    value=float(raw_amb),
                    unit="degC",
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=ts_k,
                )
            else:
                amb_meas = None

            # Ingest raw sensor measurements (reject None, bool, non-numeric, NaN, Inf)
            oil_missing_from_short_series = (oil_series is not None and k >= len(oil_series))
            raw_oil = oil_series[k] if (oil_series is not None and k < len(oil_series)) else None
            has_oil_sensor = _is_usable_scalar_temperature(raw_oil)

            hs_missing_from_short_series = (hs_series is not None and k >= len(hs_series))
            raw_hs = hs_series[k] if (hs_series is not None and k < len(hs_series)) else None
            has_hs_sensor = _is_usable_scalar_temperature(raw_hs)

            # Strict loading validation (S-01 / S-07):
            # Missing or invalid loading is NEVER substituted with k_loading = 0.0.
            # Explicit valid 0.0 loading remains valid and distinct from missing telemetry.
            k_loading: Optional[float] = None
            loading_valid = False
            loading_quality = MeasurementQuality.MISSING
            load_meas = lr_k.loading_ratio_pu if lr_k is not None else None
            if load_meas is None or load_meas.value is None:
                miss_load_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_INSUFFICIENT_TELEMETRY",
                    message=(
                        f"Loading ratio is missing at {ts_k.isoformat()}. "
                        f"Zero loading is NEVER assumed; thermal propagation is halted for this interval."
                    ),
                    field_name="loading_ratio_pu",
                    timestamp=ts_k,
                )
                step_issues.append(miss_load_issue)
                all_issues.append(miss_load_issue)
            elif (
                load_meas.quality in _unusable_loading_qualities
                or load_meas.evidence == EvidenceClassification.UNKNOWN
            ):
                bad_load_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_INVALID_LOADING_QUALITY,
                    message=(
                        f"Loading ratio at {ts_k.isoformat()} has untrusted "
                        f"quality={load_meas.quality.value}, evidence={load_meas.evidence.value}. "
                        f"Thermal propagation is halted for this interval."
                    ),
                    field_name="loading_ratio_pu",
                    timestamp=ts_k,
                )
                step_issues.append(bad_load_issue)
                all_issues.append(bad_load_issue)
                loading_quality = load_meas.quality
            elif not is_finite_real(load_meas.value) or load_meas.value < 0.0:
                inv_load_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_INVALID_LOADING_QUALITY,
                    message=(
                        f"Loading ratio {load_meas.value!r} at {ts_k.isoformat()} is invalid "
                        f"(must be finite and >= 0.0). Thermal propagation halted."
                    ),
                    field_name="loading_ratio_pu",
                    timestamp=ts_k,
                )
                step_issues.append(inv_load_issue)
                all_issues.append(inv_load_issue)
                loading_quality = MeasurementQuality.BAD
            else:
                k_loading = float(load_meas.value)
                loading_valid = True
                loading_quality = load_meas.quality
                if loading_quality == MeasurementQuality.SUSPECT:
                    batch_has_suspect = True

            # Forward interval geometry
            if k < n_samples - 1:
                ts_next = timestamps[k + 1]
                if ts_next is None:
                    is_chronology_break = True
                    dt_k_hours = 0.0
                    is_gap = False
                    has_incomplete_interval = True
                else:
                    is_chronology_break = (ts_next <= ts_k)
                    if is_chronology_break:
                        dt_k_hours = 0.0
                        is_gap = False
                        if ts_next == ts_k:
                            step_issues.append(
                                ProcessingIssue(
                                    stage=STAGE_NAME,
                                    severity=IssueSeverity.WARNING,
                                    code=WARN_NON_MONOTONIC_TIMESTAMPS,
                                    message=(
                                        f"Duplicate timestamp between index {k} and {k+1} "
                                        f"({ts_k.isoformat()}). Interval cannot be integrated."
                                    ),
                                    field_name="timestamp",
                                )
                            )
                        else:
                            step_issues.append(
                                ProcessingIssue(
                                    stage=STAGE_NAME,
                                    severity=IssueSeverity.WARNING,
                                    code=WARN_NON_MONOTONIC_TIMESTAMPS,
                                    message=(
                                        f"Out-of-order timestamp at index {k+1} ({ts_next.isoformat()}) "
                                        f"precedes index {k} ({ts_k.isoformat()}). Interval cannot be integrated."
                                    ),
                                    field_name="timestamp",
                                )
                            )
                    else:
                        dt_k_hours = (ts_next - ts_k).total_seconds() / 3600.0
                        is_gap = dt_k_hours > tolerance_hours
                        if is_gap:
                            gap_issue = ProcessingIssue(
                                stage=STAGE_NAME,
                                severity=IssueSeverity.WARNING,
                                code=WARN_TELEMETRY_GAP,
                                message=(
                                    f"Telemetry interval between {ts_k.isoformat()} and {ts_next.isoformat()} "
                                    f"({dt_k_hours:.3f} h) exceeded tolerance ({tolerance_hours:.3f} h). "
                                    f"Severing continuous thermal state."
                                ),
                                field_name="timestamp",
                            )
                            step_issues.append(gap_issue)
                            all_issues.append(gap_issue)
            else:
                dt_k_hours = 0.0
                is_gap = False
                is_chronology_break = False

            # Check thermal state initialization at sample k (initial step OR immediately after a severed state)
            oil_init_overflow_logged = False
            hs_init_overflow_logged = False
            if k == 0 or prev_step_severed:
                if k == 0:
                    # Initial step: strictly validate prior state (causality, finiteness, quality, evidence)
                    prior = input_data.initial_prior_thermal_state
                    delta_oil_prev = None
                    delta_hs_prev = None
                    oil_from_prior_state = False
                    hs_from_prior_state = False
                    prev_step_oil_quality = MeasurementQuality.GOOD
                    prev_step_hs_quality = MeasurementQuality.GOOD
                    prev_step_oil_evidence = EvidenceClassification.MODELED
                    prev_step_hs_evidence = EvidenceClassification.MODELED

                    if prior is not None:
                        prior_valid = True
                        prior_reject_reason: Optional[str] = None
                        prior_reject_code = ERR_UNESTABLISHED_INITIAL_THERMAL_STATE

                        if not prior.is_computed:
                            prior_valid = False
                            prior_reject_reason = "prior state is not marked is_computed=True"
                        elif prior.asset_id != validated_asset_id:
                            prior_valid = False
                            prior_reject_code = ERR_ASSET_ID_MISMATCH
                            prior_reject_reason = (
                                f"prior state asset_id '{prior.asset_id}' does not match '{validated_asset_id}'"
                            )
                        else:
                            valid_prior_ts, prior_ts_code, prior_ts_msg = _validate_thermal_timestamp(
                                prior.timestamp, "initial_prior_thermal_state"
                            )
                            if prior_ts_msg is not None or valid_prior_ts is None:
                                prior_valid = False
                                prior_reject_code = prior_ts_code or ERR_UNESTABLISHED_INITIAL_THERMAL_STATE
                                prior_reject_reason = prior_ts_msg or "prior state timestamp is invalid"
                            else:
                                elapsed_hours = (ts_k - valid_prior_ts).total_seconds() / 3600.0
                                # Boundary policy: elapsed_hours == 0.0 (simultaneous boundary handoff) is accepted;
                                # strictly future-dated priors (elapsed_hours < 0.0) are always rejected.
                                if elapsed_hours < 0.0:
                                    prior_valid = False
                                    prior_reject_code = WARN_NON_MONOTONIC_TIMESTAMPS
                                    prior_reject_reason = (
                                        f"prior state timestamp {valid_prior_ts.isoformat()} is in the future "
                                        f"relative to t0 {ts_k.isoformat()} (elapsed={elapsed_hours:.3f} h < 0)"
                                    )
                                elif elapsed_hours > tolerance_hours:
                                    prior_valid = False
                                    prior_reject_reason = (
                                        f"prior state timestamp {valid_prior_ts.isoformat()} exceeds continuity "
                                        f"tolerance ({elapsed_hours:.3f} h > {tolerance_hours:.3f} h)"
                                    )

                        # Validate optional absolute temperature fields on prior for non-finite / unusable values
                        if prior_valid:
                            for abs_label, abs_m in (
                                ("top_oil_temp_c", prior.top_oil_temp_c),
                                ("hot_spot_temp_c", prior.hot_spot_temp_c),
                            ):
                                if abs_m is not None:
                                    if abs_m.value is None or not is_finite_real(abs_m.value):
                                        prior_valid = False
                                        prior_reject_reason = f"prior '{abs_label}' has non-finite or invalid value {abs_m.value!r}"
                                        break
                                    if (
                                        abs_m.quality in _unusable_loading_qualities
                                        or abs_m.evidence == EvidenceClassification.UNKNOWN
                                    ):
                                        prior_valid = False
                                        prior_reject_reason = (
                                            f"prior '{abs_label}' has unusable quality={abs_m.quality.value}, "
                                            f"evidence={abs_m.evidence.value}"
                                        )
                                        break

                        # Validate mandatory rise fields on prior (finiteness, bool, quality, evidence)
                        if prior_valid:
                            for rise_label, rise_m in (
                                ("top_oil_rise_k", prior.top_oil_rise_k),
                                ("hot_spot_rise_k", prior.hot_spot_rise_k),
                            ):
                                if rise_m is None or rise_m.value is None:
                                    prior_valid = False
                                    prior_reject_reason = f"prior '{rise_label}' is missing"
                                    break
                                if not is_finite_real(rise_m.value):
                                    prior_valid = False
                                    prior_reject_reason = f"prior '{rise_label}' has non-finite or invalid value {rise_m.value!r}"
                                    break
                                if (
                                    rise_m.quality in _unusable_loading_qualities
                                    or rise_m.evidence == EvidenceClassification.UNKNOWN
                                ):
                                    prior_valid = False
                                    prior_reject_reason = (
                                        f"prior '{rise_label}' has unusable quality={rise_m.quality.value}, "
                                        f"evidence={rise_m.evidence.value}"
                                    )
                                    break

                        if prior_valid:
                            delta_oil_prev = float(prior.top_oil_rise_k.value)
                            delta_hs_prev = float(prior.hot_spot_rise_k.value)
                            oil_from_prior_state = True
                            hs_from_prior_state = True
                            prev_step_oil_quality = prior.top_oil_rise_k.quality
                            prev_step_hs_quality = prior.hot_spot_rise_k.quality
                            prev_step_oil_evidence = _modeled_output_evidence(prior.top_oil_rise_k.evidence)
                            prev_step_hs_evidence = _modeled_output_evidence(prior.hot_spot_rise_k.evidence)
                            if prior.top_oil_temp_c is not None:
                                prev_step_oil_quality = _worst_quality(
                                    prev_step_oil_quality, prior.top_oil_temp_c.quality
                                )
                                prev_step_oil_evidence = _worst_evidence(
                                    prev_step_oil_evidence,
                                    _modeled_output_evidence(prior.top_oil_temp_c.evidence),
                                )
                            if prior.hot_spot_temp_c is not None:
                                prev_step_hs_quality = _worst_quality(
                                    prev_step_hs_quality, prior.hot_spot_temp_c.quality
                                )
                                prev_step_hs_evidence = _worst_evidence(
                                    prev_step_hs_evidence,
                                    _modeled_output_evidence(prior.hot_spot_temp_c.evidence),
                                )
                            if (
                                prev_step_oil_quality == MeasurementQuality.SUSPECT
                                or prev_step_hs_quality == MeasurementQuality.SUSPECT
                            ):
                                batch_has_suspect = True
                        else:
                            rej_issue = ProcessingIssue(
                                stage=STAGE_NAME,
                                severity=IssueSeverity.CRITICAL,
                                code=prior_reject_code,
                                message=f"Initial prior thermal state rejected: {prior_reject_reason}.",
                                field_name="initial_prior_thermal_state",
                                timestamp=ts_k,
                            )
                            step_issues.append(rej_issue)
                            all_issues.append(rej_issue)
                else:
                    # Post-gap/post-missing-load recovery: state was severed; re-init only from direct sensors
                    delta_oil_prev = None
                    delta_hs_prev = None
                    oil_from_prior_state = False
                    hs_from_prior_state = False
                    prev_step_oil_quality = MeasurementQuality.GOOD
                    prev_step_hs_quality = MeasurementQuality.GOOD
                    prev_step_oil_evidence = EvidenceClassification.MODELED
                    prev_step_hs_evidence = EvidenceClassification.MODELED

                # Direct measurements at k=0 or post-gap recovery can establish thermal rise
                if delta_oil_prev is None and has_oil_sensor and amb_meas is not None:
                    init_oil_rise = float(raw_oil) - amb_meas.value
                    if math.isfinite(init_oil_rise):
                        delta_oil_prev = init_oil_rise
                        prev_step_oil_quality = MeasurementQuality.GOOD
                        prev_step_oil_evidence = EvidenceClassification.MODELED
                    else:
                        oil_init_overflow_logged = True
                        num_issue = ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                            message=(
                                f"Top-oil rise initialization overflowed at {ts_k.isoformat()} "
                                f"(raw_oil={raw_oil!r}, ambient={amb_meas.value!r})."
                            ),
                            field_name="top_oil_rise_k",
                            timestamp=ts_k,
                        )
                        step_issues.append(num_issue)
                        all_issues.append(num_issue)
                if delta_hs_prev is None and has_hs_sensor and has_oil_sensor:
                    init_hs_rise = float(raw_hs) - float(raw_oil)
                    if math.isfinite(init_hs_rise):
                        delta_hs_prev = init_hs_rise
                        prev_step_hs_quality = MeasurementQuality.GOOD
                        prev_step_hs_evidence = EvidenceClassification.MODELED
                    else:
                        hs_init_overflow_logged = True
                        num_issue = ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                            message=(
                                f"Hot-spot gradient initialization overflowed at {ts_k.isoformat()} "
                                f"(raw_hs={raw_hs!r}, raw_oil={raw_oil!r})."
                            ),
                            field_name="hot_spot_rise_k",
                            timestamp=ts_k,
                        )
                        step_issues.append(num_issue)
                        all_issues.append(num_issue)

                # If hot-spot cannot be initialized from sensor or valid prior state, quarantine explicitly
                if delta_hs_prev is None and not has_hs_sensor:
                    context = "at t0" if k == 0 else f"at post-gap step {ts_k.isoformat()}"
                    init_issue = ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_UNESTABLISHED_INITIAL_THERMAL_STATE,
                        message=(
                            f"Initial winding hot-spot thermal state cannot be established {context} without "
                            f"a valid contiguous prior state or direct winding sensor. Prohibiting assumed "
                            f"zero-rise or steady-state initialization."
                        ),
                        field_name="hot_spot_temp_c",
                        timestamp=ts_k,
                    )
                    step_issues.append(init_issue)
                    all_issues.append(init_issue)

            # ------------------------------------------------------------------
            # 3.0 Capture Modeled-Only One-Step-Ahead Reference (Zero Extra Pass)
            # ------------------------------------------------------------------
            # Captured strictly from prior-state recurrence BEFORE measured sensor
            # substitution. Never copies a k=0/post-gap direct sensor as modeled.
            # Limitation: teacher-forced one-step-ahead using prior thermal state;
            # slow cumulative sensor-offset drift may be damped.
            step_numerical_error = oil_init_overflow_logged or hs_init_overflow_logged
            modeled_top_oil_temp: Optional[Measurement[float]] = None
            modeled_top_oil_rise: Optional[Measurement[float]] = None
            modeled_hot_spot_temp: Optional[Measurement[float]] = None
            modeled_hot_spot_rise: Optional[Measurement[float]] = None
            if (
                oil_from_prior_state
                and delta_oil_prev is not None
                and parameters_valid
                and amb_meas is not None
                and not is_gap
                and not is_chronology_break
                and not step_numerical_error
            ):
                m_oil_val = amb_meas.value + delta_oil_prev
                if math.isfinite(delta_oil_prev) and math.isfinite(m_oil_val):
                    m_oil_ev = _modeled_output_evidence(prev_step_oil_evidence)
                    modeled_top_oil_rise = Measurement(
                        value=delta_oil_prev,
                        unit="K",
                        evidence=m_oil_ev,
                        quality=prev_step_oil_quality,
                        timestamp=ts_k,
                    )
                    modeled_top_oil_temp = Measurement(
                        value=m_oil_val,
                        unit="degC",
                        evidence=m_oil_ev,
                        quality=prev_step_oil_quality,
                        timestamp=ts_k,
                    )
            if (
                hs_from_prior_state
                and delta_hs_prev is not None
                and parameters_valid
                and modeled_top_oil_temp is not None
                and not is_gap
                and not is_chronology_break
                and not step_numerical_error
            ):
                m_hs_val = modeled_top_oil_temp.value + delta_hs_prev
                if math.isfinite(delta_hs_prev) and math.isfinite(m_hs_val):
                    m_hs_q = _worst_quality(prev_step_hs_quality, modeled_top_oil_temp.quality)
                    m_hs_ev = _modeled_output_evidence(
                        _worst_evidence(prev_step_hs_evidence, modeled_top_oil_temp.evidence)
                    )
                    modeled_hot_spot_rise = Measurement(
                        value=delta_hs_prev,
                        unit="K",
                        evidence=m_hs_ev,
                        quality=m_hs_q,
                        timestamp=ts_k,
                    )
                    modeled_hot_spot_temp = Measurement(
                        value=m_hs_val,
                        unit="degC",
                        evidence=m_hs_ev,
                        quality=m_hs_q,
                        timestamp=ts_k,
                    )

            # ------------------------------------------------------------------
            # 3.1 Top-Oil Temperature and Rise Resolution
            # ------------------------------------------------------------------
            top_oil_temp: Optional[Measurement[float]] = None
            top_oil_rise: Optional[Measurement[float]] = None

            if has_oil_sensor:
                top_oil_temp = Measurement(
                    value=float(raw_oil),
                    unit="degC",
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=ts_k,
                )
                if amb_meas is not None:
                    rise_val = float(raw_oil) - amb_meas.value
                    if math.isfinite(rise_val):
                        top_oil_rise = Measurement(
                            value=rise_val,
                            unit="K",
                            evidence=EvidenceClassification.CALCULATED,
                            quality=MeasurementQuality.GOOD,
                            timestamp=ts_k,
                        )
                    else:
                        top_oil_rise = None
                        step_numerical_error = True
                        if not oil_init_overflow_logged:
                            num_issue = ProcessingIssue(
                                stage=STAGE_NAME,
                                severity=IssueSeverity.CRITICAL,
                                code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                                message=(
                                    f"Calculated top-oil rise overflowed at {ts_k.isoformat()} "
                                    f"(raw_oil={raw_oil!r}, ambient={amb_meas.value!r})."
                                ),
                                field_name="top_oil_rise_k",
                                timestamp=ts_k,
                            )
                            step_issues.append(num_issue)
                            all_issues.append(num_issue)
                else:
                    top_oil_rise = None
            elif delta_oil_prev is not None and parameters_valid and amb_meas is not None:
                # Modeled/inferred top-oil state (propagates prior evidence and quality conservatively)
                oil_temp_val = amb_meas.value + delta_oil_prev
                if math.isfinite(oil_temp_val) and math.isfinite(delta_oil_prev):
                    oil_ev = _modeled_output_evidence(prev_step_oil_evidence)
                    top_oil_rise = Measurement(
                        value=delta_oil_prev,
                        unit="K",
                        evidence=oil_ev,
                        quality=prev_step_oil_quality,
                        timestamp=ts_k,
                    )
                    top_oil_temp = Measurement(
                        value=oil_temp_val,
                        unit="degC",
                        evidence=oil_ev,
                        quality=prev_step_oil_quality,
                        timestamp=ts_k,
                    )
                else:
                    top_oil_temp = None
                    top_oil_rise = None
                    step_numerical_error = True
                    num_issue = ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                        message=(
                            f"Modeled top-oil temperature overflowed at {ts_k.isoformat()} "
                            f"(ambient={amb_meas.value!r}, top_oil_rise={delta_oil_prev!r})."
                        ),
                        field_name="top_oil_temp_c",
                        timestamp=ts_k,
                    )
                    step_issues.append(num_issue)
                    all_issues.append(num_issue)
            else:
                top_oil_temp = None
                top_oil_rise = None

            # ------------------------------------------------------------------
            # 3.2 Hot-Spot Temperature and Gradient Resolution
            # ------------------------------------------------------------------
            hot_spot_temp: Optional[Measurement[float]] = None
            hot_spot_rise: Optional[Measurement[float]] = None

            if has_hs_sensor:
                hot_spot_temp = Measurement(
                    value=float(raw_hs),
                    unit="degC",
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=ts_k,
                )
                if top_oil_temp is not None:
                    hs_gradient = float(raw_hs) - top_oil_temp.value
                    if math.isfinite(hs_gradient):
                        # Never upgrade MODELED/INFERRED top-oil into CALCULATED/MODELED gradient
                        grad_evidence = (
                            EvidenceClassification.CALCULATED
                            if top_oil_temp.evidence == EvidenceClassification.MEASURED
                            else _modeled_output_evidence(top_oil_temp.evidence)
                        )
                        hot_spot_rise = Measurement(
                            value=hs_gradient,
                            unit="K",
                            evidence=grad_evidence,
                            quality=top_oil_temp.quality,
                            timestamp=ts_k,
                        )
                    else:
                        hot_spot_rise = None
                        step_numerical_error = True
                        if not hs_init_overflow_logged:
                            num_issue = ProcessingIssue(
                                stage=STAGE_NAME,
                                severity=IssueSeverity.CRITICAL,
                                code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                                message=(
                                    f"Calculated hot-spot gradient overflowed at {ts_k.isoformat()} "
                                    f"(raw_hs={raw_hs!r}, top_oil={top_oil_temp.value!r})."
                                ),
                                field_name="hot_spot_rise_k",
                                timestamp=ts_k,
                            )
                            step_issues.append(num_issue)
                            all_issues.append(num_issue)
                    # Check physical sensor inversion
                    if float(raw_hs) < top_oil_temp.value:
                        inv_issue = ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.WARNING,
                            code=WARN_ANOMALOUS_MEASURED_GRADIENT,
                            message=(
                                f"Directly measured hot-spot temperature ({float(raw_hs):.2f}°C) is lower than "
                                f"top-oil temperature ({top_oil_temp.value:.2f}°C). Preserving raw sensor reading."
                            ),
                            field_name="hot_spot_temp_c",
                            timestamp=ts_k,
                        )
                        step_issues.append(inv_issue)
                        all_issues.append(inv_issue)
                else:
                    hot_spot_rise = None
            elif delta_hs_prev is not None and parameters_valid and top_oil_temp is not None:
                # Modeled/inferred hot-spot state (conservative worst quality and evidence)
                hs_temp_val = top_oil_temp.value + delta_hs_prev
                if math.isfinite(hs_temp_val) and math.isfinite(delta_hs_prev):
                    hs_q = _worst_quality(prev_step_hs_quality, top_oil_temp.quality)
                    hs_ev = _modeled_output_evidence(_worst_evidence(prev_step_hs_evidence, top_oil_temp.evidence))
                    hot_spot_rise = Measurement(
                        value=delta_hs_prev,
                        unit="K",
                        evidence=hs_ev,
                        quality=hs_q,
                        timestamp=ts_k,
                    )
                    hot_spot_temp = Measurement(
                        value=hs_temp_val,
                        unit="degC",
                        evidence=hs_ev,
                        quality=hs_q,
                        timestamp=ts_k,
                    )
                else:
                    hot_spot_temp = None
                    hot_spot_rise = None
                    step_numerical_error = True
                    num_issue = ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                        message=(
                            f"Modeled hot-spot temperature overflowed at {ts_k.isoformat()} "
                            f"(top_oil={top_oil_temp.value!r}, hot_spot_rise={delta_hs_prev!r})."
                        ),
                        field_name="hot_spot_temp_c",
                        timestamp=ts_k,
                    )
                    step_issues.append(num_issue)
                    all_issues.append(num_issue)
            else:
                hot_spot_temp = None
                hot_spot_rise = None

            is_quarantined = (hot_spot_temp is None or step_numerical_error)

            # ------------------------------------------------------------------
            # 3.3 Independent Degradation Rates (F_AA and V)
            # ------------------------------------------------------------------
            faa_meas: Optional[Measurement[float]] = None
            v_meas: Optional[Measurement[float]] = None
            faa_err: Optional[ProcessingIssue] = None
            v_err: Optional[ProcessingIssue] = None
            faa_ref_t: Optional[float] = None
            v_ref_t: Optional[float] = None

            if hot_spot_temp is not None:
                # Evidence propagation:
                # MEASURED hot spot -> CALCULATED aging rate
                # MODELED hot spot  -> MODELED aging rate
                # INFERRED hot spot -> INFERRED aging rate (never upgraded)
                rate_evidence = (
                    EvidenceClassification.CALCULATED
                    if hot_spot_temp.evidence == EvidenceClassification.MEASURED
                    else _modeled_output_evidence(hot_spot_temp.evidence)
                )
                rate_quality = hot_spot_temp.quality

                # IEEE F_AA
                faa_val, faa_err, faa_ref_t = calculate_ieee_aging_acceleration_factor(
                    hot_spot_temp.value,
                    input_data.insulation_system,
                    stage=STAGE_NAME,
                )
                if faa_err is not None:
                    step_issues.append(faa_err)
                    all_issues.append(faa_err)
                if faa_val is not None:
                    faa_meas = Measurement(
                        value=faa_val,
                        unit="ratio",
                        evidence=rate_evidence,
                        quality=rate_quality,
                        timestamp=ts_k,
                    )

                # IEC V
                v_val, v_err, v_ref_t = calculate_iec_relative_ageing_rate(
                    hot_spot_temp.value,
                    input_data.insulation_system,
                    stage=STAGE_NAME,
                )
                if v_err is not None:
                    step_issues.append(v_err)
                    all_issues.append(v_err)
                if v_val is not None:
                    v_meas = Measurement(
                        value=v_val,
                        unit="ratio",
                        evidence=rate_evidence,
                        quality=rate_quality,
                        timestamp=ts_k,
                    )

            # ------------------------------------------------------------------
            # 3.4 Forward-Interval Loss-of-Life Contribution
            # ------------------------------------------------------------------
            selected_aging_failed = aging_standard_valid and (
                (faa_err is not None) if aging_standard == AgingStandardPreference.IEEE else (v_err is not None)
            )
            if selected_aging_failed:
                is_quarantined = True

            interval_lol_meas: Optional[Measurement[float]] = None
            ts_end = (
                timestamps[k + 1]
                if (k < n_samples - 1 and timestamps[k + 1] is not None)
                else ts_k
            )
            step_continuity_break = (
                is_gap
                or is_chronology_break
                or not loading_valid
                or step_numerical_error
                or selected_aging_failed
            )

            if k < n_samples - 1:
                # Forward interval [t_k, t_{k+1}) requires valid aging standard, continuous chronology, and valid loading
                if aging_standard_valid and not step_continuity_break:
                    selected_rate = faa_meas if aging_standard == AgingStandardPreference.IEEE else v_meas
                    if selected_rate is not None and selected_rate.value is not None:
                        lol_increment = selected_rate.value * dt_k_hours
                        if math.isfinite(lol_increment):
                            interval_lol_meas = Measurement(
                                value=lol_increment,
                                unit="hours",
                                evidence=selected_rate.evidence,
                                quality=selected_rate.quality,
                                timestamp=ts_k,
                            )
                        else:
                            step_numerical_error = True
                            is_quarantined = True
                            step_continuity_break = True
                            has_incomplete_interval = True
                            interval_lol_meas = None
                            num_issue = ProcessingIssue(
                                stage=STAGE_NAME,
                                severity=IssueSeverity.CRITICAL,
                                code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                                message=(
                                    f"Forward-interval equivalent aging overflowed at {ts_k.isoformat()} "
                                    f"(rate={selected_rate.value!r}, duration_hours={dt_k_hours!r})."
                                ),
                                field_name="equivalent_aging_hours",
                                timestamp=ts_k,
                            )
                            step_issues.append(num_issue)
                            all_issues.append(num_issue)
                    else:
                        has_incomplete_interval = True
                else:
                    has_incomplete_interval = True
            else:
                # Final sample: contributes zero duration only when loading/standard/hot-spot/numerics are valid;
                # missing, invalid, or overflowed steps mark integration incomplete without fabricating 0.0 h aging.
                if not loading_valid or step_numerical_error or selected_aging_failed:
                    has_incomplete_interval = True
                    interval_lol_meas = None
                elif not aging_standard_valid or hot_spot_temp is None:
                    has_incomplete_interval = True
                    interval_lol_meas = None
                else:
                    last_rate = faa_meas if aging_standard == AgingStandardPreference.IEEE else v_meas
                    interval_lol_meas = Measurement(
                        value=0.0,
                        unit="hours",
                        evidence=(last_rate.evidence if last_rate else EvidenceClassification.UNKNOWN),
                        quality=(last_rate.quality if last_rate else MeasurementQuality.GOOD),
                        timestamp=ts_k,
                    )

            forward_result = ThermalIntervalResult(
                timestamp_start=ts_k,
                timestamp_end=ts_end,
                duration_hours=dt_k_hours,
                equivalent_aging_hours=interval_lol_meas,
                is_continuity_break=step_continuity_break,
                is_quarantined=is_quarantined,
            )

            # ------------------------------------------------------------------
            # 3.5 State Propagation for Next Step k+1 (atomic; overflow-safe)
            # ------------------------------------------------------------------
            if k < n_samples - 1:
                if not step_continuity_break and parameters_valid and loading_valid and k_loading is not None:
                    # Compute next state into locals first so any failure severs BOTH oil & hot-spot atomically.
                    try:
                        if model_standard == ThermalModelStandard.IEEE:
                            oil_u = calculate_ieee_ultimate_top_oil_rise(
                                k_loading,
                                parameters.rated_top_oil_rise_k.value,
                                parameters.loss_ratio_r.value,
                                parameters.oil_exponent_x.value,
                            )
                            hs_u = calculate_ieee_ultimate_hot_spot_rise(
                                k_loading,
                                parameters.rated_hot_spot_rise_k.value,
                                parameters.winding_exponent_y.value,
                            )
                        else:
                            oil_u = calculate_iec_ultimate_top_oil_rise(
                                k_loading,
                                parameters.rated_top_oil_rise_k.value,
                                parameters.loss_ratio_r.value,
                                parameters.oil_exponent_x.value,
                            )
                            if parameters.rated_hot_spot_rise_k is not None:
                                rated_hs = parameters.rated_hot_spot_rise_k.value
                            else:
                                rated_hs = parameters.hot_spot_factor_h.value * parameters.winding_to_oil_gradient_g.value
                                if not math.isfinite(rated_hs):
                                    raise OverflowError(
                                        f"IEC rated hot-spot rise (H * g) overflowed "
                                        f"(H={parameters.hot_spot_factor_h.value!r}, "
                                        f"g={parameters.winding_to_oil_gradient_g.value!r})."
                                    )
                            hs_u = calculate_iec_ultimate_hot_spot_rise(
                                k_loading,
                                rated_hs,
                                parameters.winding_exponent_y.value,
                            )

                        # Current rises to propagate
                        cur_oil_rise = top_oil_rise.value if top_oil_rise else delta_oil_prev
                        cur_hs_rise = hot_spot_rise.value if hot_spot_rise else delta_hs_prev

                        next_delta_oil: Optional[float] = None
                        next_oil_quality = MeasurementQuality.GOOD
                        next_oil_evidence = EvidenceClassification.MODELED
                        if cur_oil_rise is not None:
                            next_delta_oil = solve_exponential_recurrence(
                                cur_oil_rise,
                                oil_u,
                                dt_k_hours,
                                parameters.time_constant_oil_hours.value,
                            )
                            if not math.isfinite(next_delta_oil):
                                raise OverflowError(f"Non-finite next top-oil rise ({next_delta_oil!r}).")
                            next_oil_quality = (
                                MeasurementQuality.SUSPECT
                                if (loading_quality == MeasurementQuality.SUSPECT or (top_oil_rise and top_oil_rise.quality == MeasurementQuality.SUSPECT))
                                else MeasurementQuality.GOOD
                            )
                            next_oil_evidence = _modeled_output_evidence(
                                _worst_evidence(
                                    top_oil_rise.evidence if top_oil_rise else prev_step_oil_evidence,
                                    load_meas.evidence,
                                )
                            )

                        next_delta_hs: Optional[float] = None
                        next_hs_quality = MeasurementQuality.GOOD
                        next_hs_evidence = EvidenceClassification.MODELED
                        if cur_hs_rise is not None:
                            next_delta_hs = solve_exponential_recurrence(
                                cur_hs_rise,
                                hs_u,
                                dt_k_hours,
                                parameters.time_constant_winding_hours.value,
                            )
                            if not math.isfinite(next_delta_hs):
                                raise OverflowError(f"Non-finite next hot-spot rise ({next_delta_hs!r}).")
                            next_hs_quality = (
                                MeasurementQuality.SUSPECT
                                if (loading_quality == MeasurementQuality.SUSPECT or (hot_spot_rise and hot_spot_rise.quality == MeasurementQuality.SUSPECT))
                                else MeasurementQuality.GOOD
                            )
                            next_hs_evidence = _modeled_output_evidence(
                                _worst_evidence(
                                    hot_spot_rise.evidence if hot_spot_rise else prev_step_hs_evidence,
                                    load_meas.evidence,
                                )
                            )

                        delta_oil_prev = next_delta_oil
                        delta_hs_prev = next_delta_hs
                        oil_from_prior_state = next_delta_oil is not None
                        hs_from_prior_state = next_delta_hs is not None
                        prev_step_oil_quality = next_oil_quality
                        prev_step_hs_quality = next_hs_quality
                        prev_step_oil_evidence = next_oil_evidence
                        prev_step_hs_evidence = next_hs_evidence
                        prev_step_severed = False
                    except (OverflowError, ValueError) as ex:
                        num_issue = ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                            message=(
                                f"Thermal solver numerical failure at {ts_k.isoformat()}: {ex}. "
                                f"Step quarantined and thermal state severed."
                            ),
                            field_name="thermal_state_propagation",
                            timestamp=ts_k,
                        )
                        step_issues.append(num_issue)
                        all_issues.append(num_issue)
                        delta_oil_prev = None
                        delta_hs_prev = None
                        oil_from_prior_state = False
                        hs_from_prior_state = False
                        prev_step_oil_quality = MeasurementQuality.GOOD
                        prev_step_hs_quality = MeasurementQuality.GOOD
                        prev_step_oil_evidence = EvidenceClassification.MODELED
                        prev_step_hs_evidence = EvidenceClassification.MODELED
                        prev_step_severed = True
                        step_numerical_error = True
                        is_quarantined = True
                        step_continuity_break = True
                        has_incomplete_interval = True
                        interval_lol_meas = None
                        forward_result = ThermalIntervalResult(
                            timestamp_start=ts_k,
                            timestamp_end=ts_end,
                            duration_hours=dt_k_hours,
                            equivalent_aging_hours=None,
                            is_continuity_break=True,
                            is_quarantined=True,
                        )
                else:
                    # Continuity gap, chronology break, missing/invalid loading, numerical failure, or unvalidated parameters severs state
                    delta_oil_prev = None
                    delta_hs_prev = None
                    oil_from_prior_state = False
                    hs_from_prior_state = False
                    prev_step_oil_quality = MeasurementQuality.GOOD
                    prev_step_hs_quality = MeasurementQuality.GOOD
                    prev_step_oil_evidence = EvidenceClassification.MODELED
                    prev_step_hs_evidence = EvidenceClassification.MODELED
                    prev_step_severed = True

            # Make modeled fallbacks triggered by short auxiliary series explicit (N-06)
            short_series_modeled_fallbacks: List[str] = []
            if oil_missing_from_short_series and top_oil_temp is not None and top_oil_temp.evidence != EvidenceClassification.MEASURED:
                short_series_modeled_fallbacks.append("top_oil_temp_c")
                fb_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.WARNING,
                    code=WARN_THERMAL_SERIES_LENGTH_MISMATCH,
                    message=(
                        f"Sample {k} ({ts_k.isoformat()}) has no entry in short 'measured_top_oil_series'; "
                        f"top_oil_temp_c fell back to {top_oil_temp.evidence.value} estimate."
                    ),
                    field_name="measured_top_oil_series",
                    timestamp=ts_k,
                )
                step_issues.append(fb_issue)
                all_issues.append(fb_issue)
            if hs_missing_from_short_series and hot_spot_temp is not None and hot_spot_temp.evidence != EvidenceClassification.MEASURED:
                short_series_modeled_fallbacks.append("hot_spot_temp_c")
                fb_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.WARNING,
                    code=WARN_THERMAL_SERIES_LENGTH_MISMATCH,
                    message=(
                        f"Sample {k} ({ts_k.isoformat()}) has no entry in short 'measured_hot_spot_series'; "
                        f"hot_spot_temp_c fell back to {hot_spot_temp.evidence.value} estimate."
                    ),
                    field_name="measured_hot_spot_series",
                    timestamp=ts_k,
                )
                step_issues.append(fb_issue)
                all_issues.append(fb_issue)

            # Calculation provenance record
            provenance: Dict[str, Any] = {
                "engine_version": self.engine_version,
                "asset_id": validated_asset_id,
                "thermal_model_standard": (
                    model_standard.value if hasattr(model_standard, "value") else str(model_standard)
                    if model_standard else None
                ),
                "aging_standard": (
                    aging_standard.value if hasattr(aging_standard, "value") else str(aging_standard)
                    if aging_standard else None
                ),
                "insulation_system": (
                    input_data.insulation_system.value
                    if hasattr(input_data.insulation_system, "value")
                    else str(input_data.insulation_system)
                ),
                "faa_standard": "IEEE Std C57.91-2011 Clause 5",
                "v_standard": "IEC 60076-7:2018 Clause 6",
                "faa_reference_temperature_c": faa_ref_t,
                "v_reference_temperature_c": v_ref_t,
                "loading_ratio_pu": k_loading,
                "continuity_tolerance_seconds": tol_seconds,
                "ambient_temperature_supplied": (not amb_missing_from_short_series and amb_series is not None and raw_amb is not None),
                "ambient_temperature_usable": amb_usable,
                "measured_top_oil_supplied": (not oil_missing_from_short_series and oil_series is not None and raw_oil is not None),
                "measured_top_oil_usable": has_oil_sensor,
                "measured_hot_spot_supplied": (not hs_missing_from_short_series and hs_series is not None and raw_hs is not None),
                "measured_hot_spot_usable": has_hs_sensor,
            }
            if series_mismatch_meta:
                provenance["series_length_mismatches"] = dict(series_mismatch_meta)
            if short_series_modeled_fallbacks:
                provenance["short_series_modeled_fallbacks"] = list(short_series_modeled_fallbacks)

            if step_numerical_error:
                modeled_top_oil_temp = None
                modeled_top_oil_rise = None
                modeled_hot_spot_temp = None
                modeled_hot_spot_rise = None
            modeled_ref_basis: Optional[str] = (
                MODELED_REFERENCE_BASIS_ONE_STEP
                if (modeled_top_oil_temp is not None or modeled_hot_spot_temp is not None)
                else None
            )
            if modeled_ref_basis is not None:
                provenance["modeled_reference_basis"] = modeled_ref_basis
                provenance["modeled_reference_limitation"] = MODELED_REFERENCE_LIMITATION

            step_res = ThermalStateResult(
                is_computed=(top_oil_temp is not None or hot_spot_temp is not None or faa_meas is not None),
                top_oil_temp_c=top_oil_temp,
                hot_spot_temp_c=hot_spot_temp,
                ambient_temp_c=amb_meas,
                top_oil_rise_k=top_oil_rise,
                hot_spot_rise_k=hot_spot_rise,
                aging_acceleration_factor_faa=faa_meas,
                relative_ageing_rate_v=v_meas,
                aging_acceleration_factor=faa_meas if aging_standard == AgingStandardPreference.IEEE else v_meas,
                forward_interval_result=forward_result,
                timestamp=ts_k,
                asset_id=validated_asset_id,
                thermal_model_standard=model_standard if isinstance(model_standard, ThermalModelStandard) else None,
                aging_standard=aging_standard if isinstance(aging_standard, AgingStandardPreference) else None,
                insulation_system=input_data.insulation_system,
                faa_reference_temperature_c=faa_ref_t,
                v_reference_temperature_c=v_ref_t,
                is_continuity_break=step_continuity_break,
                is_thermal_quarantined=is_quarantined,
                issues=step_issues,
                calculation_provenance=provenance,
                modeled_top_oil_temp_c=modeled_top_oil_temp,
                modeled_top_oil_rise_k=modeled_top_oil_rise,
                modeled_hot_spot_temp_c=modeled_hot_spot_temp,
                modeled_hot_spot_rise_k=modeled_hot_spot_rise,
                modeled_reference_basis=modeled_ref_basis,
            )
            step_results.append(step_res)

        # Attach batch-level auxiliary series mismatch warnings to every returned step result (N-06)
        if series_mismatch_issues:
            for sr in step_results:
                sr.issues.extend(series_mismatch_issues)

        # ----------------------------------------------------------------------
        # 4. Batch-Level Cumulative Loss-of-Life Resolution
        # ----------------------------------------------------------------------
        cum_lol_meas: Optional[Measurement[float]] = None
        lol_percent_meas: Optional[Measurement[float]] = None
        ref_life_val: Optional[float] = None
        is_complete: bool = (
            not has_incomplete_interval
            and not has_chronology_error
            and aging_standard_valid
        )

        if has_incomplete_interval or has_chronology_error or not aging_standard_valid:
            inc_issue = ProcessingIssue(
                stage=STAGE_NAME,
                severity=IssueSeverity.WARNING,
                code=WARN_INCOMPLETE_INTEGRATION_WINDOW,
                message=(
                    "Evaluation window contains unobserved telemetry gaps, chronological errors "
                    "(duplicate/out-of-order timestamps), quarantined intervals, or unconfigured "
                    "aging standard. Cumulative equivalent aging hours and loss of life percentage "
                    "cannot be speculatively calculated and are set to UNKNOWN."
                ),
                field_name="cumulative_aging_hours",
            )
            all_issues.append(inc_issue)
            for sr in step_results:
                sr.issues.append(inc_issue)
        else:
            # Sum up valid intervals (propagating worst quality conservatively; guarding overflow)
            total_eq_hours = 0.0
            cum_evidence = EvidenceClassification.CALCULATED
            cum_quality = MeasurementQuality.SUSPECT if batch_has_suspect else MeasurementQuality.GOOD
            cum_overflow = False
            for sr in step_results:
                if (
                    sr.forward_interval_result
                    and sr.forward_interval_result.equivalent_aging_hours
                    and sr.forward_interval_result.equivalent_aging_hours.value is not None
                ):
                    eq_m = sr.forward_interval_result.equivalent_aging_hours
                    next_total = total_eq_hours + eq_m.value
                    if not math.isfinite(next_total):
                        cum_overflow = True
                        break
                    total_eq_hours = next_total
                    cum_evidence = _worst_evidence(cum_evidence, eq_m.evidence)
                    if eq_m.quality == MeasurementQuality.SUSPECT:
                        cum_quality = MeasurementQuality.SUSPECT

            if cum_overflow:
                is_complete = False
                cum_lol_meas = None
                lol_percent_meas = None
                ov_issue = ProcessingIssue(
                    stage=STAGE_NAME,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                    message="Cumulative equivalent aging hours overflowed IEEE 754 float range.",
                    field_name="cumulative_aging_hours",
                    timestamp=timestamps[-1],
                )
                all_issues.append(ov_issue)
                for sr in step_results:
                    sr.issues.append(ov_issue)
            else:
                cum_lol_meas = Measurement(
                    value=total_eq_hours,
                    unit="hours",
                    evidence=cum_evidence,
                    quality=cum_quality,
                    timestamp=timestamps[-1],
                )

                # Normalization against validated reference life
                if parameters is not None and parameters.reference_life_hours is not None:
                    ref_p = parameters.reference_life_hours
                    if (
                        ref_p.is_approved_for_high_consequence()
                        and ref_p.applicable_asset_id == validated_asset_id
                        and is_finite_real(ref_p.value)
                        and ref_p.value > 0.0
                    ):
                        ref_life_val = float(ref_p.value)
                        try:
                            pct_val = (total_eq_hours / ref_life_val) * 100.0
                            if not math.isfinite(pct_val):
                                raise OverflowError("Non-finite loss-of-life percentage.")
                            lol_percent_meas = Measurement(
                                value=pct_val,
                                unit="percent",
                                evidence=cum_evidence,
                                quality=cum_quality,
                                timestamp=timestamps[-1],
                            )
                        except (OverflowError, ZeroDivisionError):
                            lol_percent_meas = None
                            pct_issue = ProcessingIssue(
                                stage=STAGE_NAME,
                                severity=IssueSeverity.CRITICAL,
                                code=ERR_THERMAL_NUMERICAL_OVERFLOW,
                                message=(
                                    f"Loss-of-life percentage overflowed "
                                    f"(cumulative={total_eq_hours!r} h, reference_life={ref_life_val!r} h)."
                                ),
                                field_name="loss_of_life_percent",
                                timestamp=timestamps[-1],
                            )
                            all_issues.append(pct_issue)
                            for sr in step_results:
                                sr.issues.append(pct_issue)
                    else:
                        ref_issue = ProcessingIssue(
                            stage=STAGE_NAME,
                            severity=IssueSeverity.WARNING,
                            code=WARN_UNCONFIGURED_REFERENCE_LIFE,
                            message=(
                                "Reference life parameter is unverified or has unapproved source class. "
                                "Loss-of-life percentage will remain UNKNOWN."
                            ),
                            field_name="loss_of_life_percent",
                        )
                        all_issues.append(ref_issue)
                        for sr in step_results:
                            sr.issues.append(ref_issue)
                else:
                    ref_issue = ProcessingIssue(
                        stage=STAGE_NAME,
                        severity=IssueSeverity.WARNING,
                        code=WARN_UNCONFIGURED_REFERENCE_LIFE,
                        message=(
                            "No asset-specific reference insulation life configured. "
                            "Universal 180,000-hour fallback is prohibited. Loss-of-life percentage is UNKNOWN."
                        ),
                        field_name="loss_of_life_percent",
                    )
                    all_issues.append(ref_issue)
                    for sr in step_results:
                        sr.issues.append(ref_issue)

        # Update step results with cumulative batch values
        final_results: List[ThermalStateResult] = []
        for sr in step_results:
            updated = ThermalStateResult(
                is_computed=sr.is_computed,
                top_oil_temp_c=sr.top_oil_temp_c,
                hot_spot_temp_c=sr.hot_spot_temp_c,
                ambient_temp_c=sr.ambient_temp_c,
                top_oil_rise_k=sr.top_oil_rise_k,
                hot_spot_rise_k=sr.hot_spot_rise_k,
                aging_acceleration_factor_faa=sr.aging_acceleration_factor_faa,
                relative_ageing_rate_v=sr.relative_ageing_rate_v,
                aging_acceleration_factor=sr.aging_acceleration_factor,
                forward_interval_result=sr.forward_interval_result,
                equivalent_loss_of_life_hours=cum_lol_meas,
                cumulative_aging_hours=cum_lol_meas,
                loss_of_life_percent=lol_percent_meas,
                reference_life_hours=ref_life_val,
                is_integration_complete=is_complete,
                timestamp=sr.timestamp,
                asset_id=sr.asset_id,
                thermal_model_standard=sr.thermal_model_standard,
                aging_standard=sr.aging_standard,
                insulation_system=sr.insulation_system,
                faa_reference_temperature_c=sr.faa_reference_temperature_c,
                v_reference_temperature_c=sr.v_reference_temperature_c,
                is_continuity_break=sr.is_continuity_break,
                is_thermal_quarantined=sr.is_thermal_quarantined,
                issues=sr.issues,
                calculation_provenance=sr.calculation_provenance,
                modeled_top_oil_temp_c=sr.modeled_top_oil_temp_c,
                modeled_top_oil_rise_k=sr.modeled_top_oil_rise_k,
                modeled_hot_spot_temp_c=sr.modeled_hot_spot_temp_c,
                modeled_hot_spot_rise_k=sr.modeled_hot_spot_rise_k,
                modeled_reference_basis=sr.modeled_reference_basis,
            )
            final_results.append(updated)

        return final_results, all_issues
