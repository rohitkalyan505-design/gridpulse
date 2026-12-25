"""
GridPulse — Scientific Result Structures
Part of scientific.contracts (Source of Truth)

Defines future result contracts for the locked GridPulse scientific pipeline:
Electrical Data
→ Data Validation
→ Electrical Calculations
→ Transformer Loading
→ Thermal Analysis
→ Phase Imbalance
→ Anomaly Detection
→ Decision Intelligence
→ Structured Scientific Results

IMPORTANT ARCHITECTURAL RULE:
Step 1 defines purely the typed result structures and data schemas.
It does NOT execute electrical engineering formulas, thermal models,
loss of life calculations, unbalance factors, anomaly algorithms, ML models,
or decision heuristics.
"""

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime
from enum import Enum
import math
from typing import Any, Dict, List, Optional, Set, Union
import uuid

from scientific.contracts.enums import (
    AgingStandardPreference,
    EvaluationStatus,
    EvidenceClassification,
    InsulationSystemType,
    LoadingState,
    MeasurementQuality,
    OverloadSeverity,
    ThermalModelStandard,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import (
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)
from scientific.contracts.provenance import ProvenanceMetadata


def _serialize_float(value: float) -> Union[float, Dict[str, str]]:
    """Preserves finite floats and tags non-finite values for strict RFC 8259 JSON."""
    if math.isnan(value):
        return {"$number": "NaN"}
    if math.isinf(value):
        return {"$number": "Infinity" if value > 0 else "-Infinity"}
    return value


def _serialize_issue(issue: ProcessingIssue) -> Dict[str, Any]:
    """Serializes a ProcessingIssue preserving all six fields with nullable timestamp."""
    return {
        "stage": issue.stage,
        "severity": issue.severity.value if isinstance(issue.severity, Enum) else issue.severity,
        "code": issue.code,
        "message": issue.message,
        "field_name": issue.field_name,
        "timestamp": issue.timestamp.isoformat() if issue.timestamp is not None else None,
    }


def _to_json_compatible(value: Any, _active_ids: Optional[Set[int]] = None) -> Any:
    """
    Deterministically serializes scientific values into strictly JSON-compatible
    primitives without mutating inputs, sharing mutable containers, coercing
    arbitrary objects to strings, or introducing circular imports.
    """
    if value is None:
        return None
    if isinstance(value, Enum):
        return _to_json_compatible(value.value, _active_ids)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return _serialize_float(value)
    if isinstance(value, complex):
        return {
            "real": _serialize_float(value.real),
            "imag": _serialize_float(value.imag),
        }
    if isinstance(value, datetime):
        return value.isoformat()

    active = _active_ids if _active_ids is not None else set()
    obj_id = id(value)

    if isinstance(value, Measurement):
        if obj_id in active:
            raise ValueError("Circular reference detected while serializing Measurement.")
        active.add(obj_id)
        try:
            return {
                "value": _to_json_compatible(value.value, active),
                "unit": value.unit,
                "evidence": _to_json_compatible(value.evidence, active),
                "quality": _to_json_compatible(value.quality, active),
                "timestamp": value.timestamp.isoformat(),
                "sensor_id": value.sensor_id,
                "metadata": _to_json_compatible(value.metadata, active),
            }
        finally:
            active.discard(obj_id)

    if isinstance(value, ProcessingIssue):
        if obj_id in active:
            raise ValueError("Circular reference detected while serializing ProcessingIssue.")
        active.add(obj_id)
        try:
            return _serialize_issue(value)
        finally:
            active.discard(obj_id)

    if isinstance(value, dict):
        if obj_id in active:
            raise ValueError("Circular reference detected while serializing dict.")
        active.add(obj_id)
        try:
            out: Dict[str, Any] = {}
            for k, v in value.items():
                if type(k) is not str:
                    raise TypeError(
                        f"Dictionary keys must be exact built-in strings for JSON serialization, "
                        f"got {type(k).__name__} ({k!r})."
                    )
                out[k] = _to_json_compatible(v, active)
            return out
        finally:
            active.discard(obj_id)

    if isinstance(value, (list, tuple)):
        if obj_id in active:
            raise ValueError(
                f"Circular reference detected while serializing {type(value).__name__}."
            )
        active.add(obj_id)
        try:
            return [_to_json_compatible(item, active) for item in value]
        finally:
            active.discard(obj_id)

    if not isinstance(value, type):
        to_dict_fn = getattr(value, "to_dict", None)
        if callable(to_dict_fn):
            if obj_id in active:
                raise ValueError(
                    f"Circular reference detected while serializing {type(value).__name__}."
                )
            active.add(obj_id)
            try:
                return _to_json_compatible(to_dict_fn(), active)
            finally:
                active.discard(obj_id)

    if is_dataclass(value) and not isinstance(value, type):
        if obj_id in active:
            raise ValueError(
                f"Circular reference detected while serializing {type(value).__name__}."
            )
        active.add(obj_id)
        try:
            return {
                f.name: _to_json_compatible(getattr(value, f.name), active)
                for f in fields(value)
            }
        finally:
            active.discard(obj_id)

    raise TypeError(
        f"Unsupported object type for JSON serialization: {type(value).__name__}."
    )


@dataclass(frozen=True)
class ValidationSummary:
    """Summary of data validation stage telemetry checks."""
    total_records: int
    valid_records: int
    suspect_records: int
    bad_records: int
    missing_records: int
    dropped_records: int
    out_of_range_records: int = 0
    calibration_expired_records: int = 0

    def __post_init__(self) -> None:
        if any(
            c < 0
            for c in (
                self.total_records,
                self.valid_records,
                self.suspect_records,
                self.bad_records,
                self.missing_records,
                self.dropped_records,
                self.out_of_range_records,
                self.calibration_expired_records,
            )
        ):
            raise ValueError("Record counts cannot be negative.")


@dataclass(frozen=True)
class ElectricalFeaturesResult:
    """
    Contract defining deterministic electrical calculation results.
    Preserves both directly measured and closed-form calculated metrics.
    """
    is_computed: bool = False
    v_a_rms: Optional[Measurement[float]] = None
    v_b_rms: Optional[Measurement[float]] = None
    v_c_rms: Optional[Measurement[float]] = None
    v_avg_rms: Optional[Measurement[float]] = None
    i_a_rms: Optional[Measurement[float]] = None
    i_b_rms: Optional[Measurement[float]] = None
    i_c_rms: Optional[Measurement[float]] = None
    i_avg_rms: Optional[Measurement[float]] = None
    active_power_kw: Optional[Measurement[float]] = None
    reactive_power_kvar: Optional[Measurement[float]] = None
    apparent_power_kva: Optional[Measurement[float]] = None
    power_factor: Optional[Measurement[float]] = None
    frequency_hz: Optional[Measurement[float]] = None
    # Explicit coexistence of measured vs calculated quantities
    apparent_power_measured_kva: Optional[Measurement[float]] = None
    apparent_power_calculated_kva: Optional[Measurement[float]] = None
    power_factor_measured: Optional[Measurement[float]] = None
    power_factor_calculated: Optional[Measurement[float]] = None
    calculation_provenance: Dict[str, Any] = field(default_factory=dict)
    asset_id: Optional[str] = None


@dataclass(frozen=True)
class OverloadCycle:
    """Deterministic representation of a contiguous transformer overload episode."""
    cycle_id: str
    start_time: datetime
    end_time: datetime
    duration_seconds: float
    peak_loading_ratio_pu: float
    peak_apparent_power_kva: float
    severity: OverloadSeverity
    continuity_break_detected: bool = False
    quality: Optional[MeasurementQuality] = None
    evidence: Optional[EvidenceClassification] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "start_time": self.start_time.isoformat(),
            "end_time": self.end_time.isoformat(),
            "duration_seconds": self.duration_seconds,
            "peak_loading_ratio_pu": self.peak_loading_ratio_pu,
            "peak_apparent_power_kva": self.peak_apparent_power_kva,
            "severity": self.severity.value,
            "continuity_break_detected": self.continuity_break_detected,
            "quality": self.quality.value if self.quality is not None else None,
            "evidence": self.evidence.value if self.evidence is not None else None,
        }


@dataclass(frozen=True)
class TransformerLoadingResult:
    """
    Contract defining overall transformer loading and overload analytics.
    Phase 2 Step 4: Overall transformer loading only.
    Per-phase loading fields are strictly excluded and deferred to Step 6.
    """
    is_computed: bool = False
    loading_ratio_pu: Optional[Measurement[float]] = None
    loading_percent: Optional[Measurement[float]] = None
    loading_state: Optional[LoadingState] = None
    total_apparent_power_kva: Optional[Measurement[float]] = None
    time_weighted_average_loading_pu: Optional[Measurement[float]] = None
    peak_loading_ratio_pu: Optional[Measurement[float]] = None
    peak_loading_timestamp: Optional[datetime] = None
    is_overloaded: bool = False
    is_emergency: bool = False
    total_overload_duration_seconds: float = 0.0
    overload_cycles: List[OverloadCycle] = field(default_factory=list)
    calculation_provenance: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ThermalIntervalResult:
    """
    Interval-specific thermal and loss-of-life contribution.
    Phase 2 Step 5 forward interval [t_k, t_{k+1}).
    """
    timestamp_start: datetime
    timestamp_end: datetime
    duration_hours: float
    equivalent_aging_hours: Optional[Measurement[float]] = None
    is_continuity_break: bool = False
    is_quarantined: bool = False


@dataclass(frozen=True)
class ThermalStateResult:
    """
    Contract defining thermal analysis results and insulation degradation.
    Phase 2 Step 5: Comprehensive thermal state and loss of life integration.
    """
    is_computed: bool = False

    # Absolute Temperature States (°C)
    top_oil_temp_c: Optional[Measurement[float]] = None
    hot_spot_temp_c: Optional[Measurement[float]] = None
    ambient_temp_c: Optional[Measurement[float]] = None

    # Temperature Rises (K)
    top_oil_rise_k: Optional[Measurement[float]] = None
    hot_spot_rise_k: Optional[Measurement[float]] = None

    # Independent Degradation Rates (Dimensionless)
    aging_acceleration_factor_faa: Optional[Measurement[float]] = None
    relative_ageing_rate_v: Optional[Measurement[float]] = None
    aging_acceleration_factor: Optional[Measurement[float]] = None  # Backward compatibility alias

    # Forward Interval Contribution
    forward_interval_result: Optional[ThermalIntervalResult] = None

    # Cumulative Batch Metrics
    equivalent_loss_of_life_hours: Optional[Measurement[float]] = None  # Cumulative equivalent aging hours
    cumulative_aging_hours: Optional[Measurement[float]] = None        # Explicit cumulative alias
    loss_of_life_percent: Optional[Measurement[float]] = None
    reference_life_hours: Optional[float] = None
    is_integration_complete: bool = True

    # Metadata & Provenance
    timestamp: Optional[datetime] = None
    asset_id: Optional[str] = None
    thermal_model_standard: Optional[Union[ThermalModelStandard, str]] = None
    aging_standard: Optional[AgingStandardPreference] = None
    insulation_system: Optional[InsulationSystemType] = None
    faa_reference_temperature_c: Optional[float] = None
    v_reference_temperature_c: Optional[float] = None

    # Operational & Diagnostic Flags
    is_continuity_break: bool = False
    is_thermal_quarantined: bool = False
    issues: List[ProcessingIssue] = field(default_factory=list)
    calculation_provenance: Dict[str, Any] = field(default_factory=dict)

    # Stage 4.4: Optional modeled-only reference fields (separate from measured outputs).
    # Limitation: When modeled_reference_basis == "ONE_STEP_AHEAD_PRIOR_STATE", values are
    # teacher-forced one-step-ahead predictions from prior thermal state. Slow cumulative
    # sensor-offset drift may be damped; this reference is not independent model validation.
    modeled_top_oil_temp_c: Optional[Measurement[float]] = None
    modeled_top_oil_rise_k: Optional[Measurement[float]] = None
    modeled_hot_spot_temp_c: Optional[Measurement[float]] = None
    modeled_hot_spot_rise_k: Optional[Measurement[float]] = None
    modeled_reference_basis: Optional[str] = None



@dataclass(frozen=True)
class PhaseImbalanceResult:
    """
    Contract defining phase imbalance, symmetrical components, and derating results.
    Phase 2 Step 6: Phase magnitude unbalance, Fortescue sequence components,
    negative-sequence ratios (VUF, CUF), neutral current, and evidence-grounded derating.
    """
    is_computed: bool = False
    voltage_unbalance_factor_vuf: Optional[Measurement[float]] = None
    phase_voltage_unbalance_rate_pvur: Optional[Measurement[float]] = None
    current_unbalance_factor_cuf: Optional[Measurement[float]] = None
    neutral_current_a: Optional[Measurement[float]] = None
    derating_factor_pu: Optional[Measurement[float]] = None

    # Extended Phase 2 Step 6 fields
    timestamp: Optional[datetime] = None
    asset_id: Optional[str] = None
    voltage_magnitude_imbalance: Optional[Any] = None
    current_magnitude_imbalance: Optional[Any] = None
    voltage_symmetrical_components: Optional[Any] = None
    current_symmetrical_components: Optional[Any] = None
    derating_assessment: Optional[Any] = None
    issues: List[ProcessingIssue] = field(default_factory=list)
    calculation_provenance: Dict[str, Any] = field(default_factory=dict)



@dataclass(frozen=True)
class AnomalyAssessmentResult:
    """
    Contract defining anomaly detection assessment results.
    Preserves Step 1 fields and positional compatibility; Stage 4.4 extends
    the contract with optional trailing fields for event-level auditing.
    """
    is_computed: bool = False
    anomaly_detected: bool = False
    anomaly_score: Optional[Measurement[float]] = None
    drift_detected: bool = False
    drift_score: Optional[Measurement[float]] = None
    flagged_dimensions: List[str] = field(default_factory=list)
    confidence: Optional[float] = None
    # Stage 4.4 optional trailing fields
    asset_id: Optional[str] = None
    evaluation_status: Optional[str] = None
    time_window_start: Optional[datetime] = None
    time_window_end: Optional[datetime] = None
    events: List[Any] = field(default_factory=list)
    detector_statuses: Dict[str, Any] = field(default_factory=dict)
    data_quality_event_count: int = 0
    qualifying_anomaly_event_count: int = 0
    baseline_id: Optional[str] = None
    config_digest: Optional[str] = None
    issues: List[ProcessingIssue] = field(default_factory=list)
    calculation_provenance: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.anomaly_score is not None:
            if not isinstance(self.anomaly_score, Measurement):
                raise ValueError("anomaly_score must be a Measurement instance or None.")
            if self.anomaly_score.unit != "ratio":
                raise ValueError(
                    f"anomaly_score must use canonical dimensionless unit 'ratio', got {self.anomaly_score.unit!r}."
                )
        if self.drift_score is not None:
            if not isinstance(self.drift_score, Measurement):
                raise ValueError("drift_score must be a Measurement instance or None.")
            if self.drift_score.unit != "ratio":
                raise ValueError(
                    f"drift_score must use canonical dimensionless unit 'ratio', got {self.drift_score.unit!r}."
                )
        if self.confidence is not None:
            if not is_finite_real(self.confidence):
                raise ValueError(
                    f"confidence must be a finite numeric value (not bool) or None, got {self.confidence!r}."
                )
        if self.asset_id is not None:
            if not isinstance(self.asset_id, str) or not self.asset_id or self.asset_id != self.asset_id.strip():
                raise ValueError(
                    f"asset_id must be a non-empty trimmed string or None, got {self.asset_id!r}."
                )
        if self.evaluation_status is not None:
            valid_statuses = {s.value for s in EvaluationStatus}
            if isinstance(self.evaluation_status, EvaluationStatus):
                object.__setattr__(self, "evaluation_status", self.evaluation_status.value)
            elif not isinstance(self.evaluation_status, str) or self.evaluation_status not in valid_statuses:
                raise ValueError(
                    f"evaluation_status must be one of {sorted(valid_statuses)} or None, "
                    f"got {self.evaluation_status!r}."
                )
        if self.time_window_start is not None:
            _validate_strict_utc_timestamp(self.time_window_start, "AnomalyAssessmentResult.time_window_start")
        if self.time_window_end is not None:
            _validate_strict_utc_timestamp(self.time_window_end, "AnomalyAssessmentResult.time_window_end")
        if (
            self.time_window_start is not None
            and self.time_window_end is not None
            and self.time_window_end < self.time_window_start
        ):
            raise ValueError("time_window_end cannot precede time_window_start.")
        for count_name, count_val in (
            ("data_quality_event_count", self.data_quality_event_count),
            ("qualifying_anomaly_event_count", self.qualifying_anomaly_event_count),
        ):
            if isinstance(count_val, bool) or not isinstance(count_val, int) or count_val < 0:
                raise ValueError(
                    f"{count_name} must be a non-negative integer (not bool), got {count_val!r}."
                )
        if self.baseline_id is not None:
            if not isinstance(self.baseline_id, str) or not self.baseline_id or self.baseline_id != self.baseline_id.strip():
                raise ValueError(
                    f"baseline_id must be a non-empty trimmed string or None, got {self.baseline_id!r}."
                )
        if self.config_digest is not None:
            if (
                not isinstance(self.config_digest, str)
                or len(self.config_digest) != 64
                or not all(c in "0123456789abcdefABCDEF" for c in self.config_digest)
            ):
                raise ValueError(
                    f"config_digest must be a 64-character SHA-256 hex string or None, got {self.config_digest!r}."
                )


@dataclass(frozen=True)
class AssetDecisionResult:
    """
    Contract defining future decision intelligence results.
    Health index weighting, operational risk scoring, and heuristic
    rules are deferred to later steps.
    """
    is_computed: bool = False
    health_index: Optional[Measurement[float]] = None
    risk_category: Optional[str] = None  # e.g., 'LOW', 'MODERATE', 'HIGH', 'CRITICAL'
    action_urgency: Optional[str] = None  # e.g., 'NORMAL', 'MONITOR', 'SCHEDULE_MAINTENANCE', 'IMMEDIATE'
    active_limit_violations: List[str] = field(default_factory=list)
    recommendations: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class ScientificRunResult:
    """
    Unified immutable container for complete scientific pipeline execution results.
    Guarantees structural consistency, full provenance, and schema stability.
    """
    run_id: str
    asset_id: str
    time_window_start: datetime
    time_window_end: datetime
    pipeline_version: str
    provenance: ProvenanceMetadata
    validation_summary: ValidationSummary
    electrical_features: Optional[ElectricalFeaturesResult] = None
    transformer_loading: Optional[TransformerLoadingResult] = None
    thermal_state: Optional[ThermalStateResult] = None
    phase_imbalance: Optional[PhaseImbalanceResult] = None
    anomaly_assessment: Optional[AnomalyAssessmentResult] = None
    decision_intelligence: Optional[AssetDecisionResult] = None
    issues: List[ProcessingIssue] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.run_id:
            object.__setattr__(self, "run_id", str(uuid.uuid4()))
        if not self.asset_id or not self.asset_id.strip():
            raise ValueError("asset_id must be a non-empty string.")
        _validate_strict_utc_timestamp(self.time_window_start, "time_window_start")
        _validate_strict_utc_timestamp(self.time_window_end, "time_window_end")
        if self.time_window_end < self.time_window_start:
            raise ValueError("time_window_end cannot precede time_window_start.")

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the result to a lossless, strictly JSON-compatible dictionary."""
        def serialize_measurement(m: Optional[Measurement[Any]]) -> Optional[Dict[str, Any]]:
            if m is None:
                return None
            return _to_json_compatible(m)

        return {
            "run_id": self.run_id,
            "asset_id": self.asset_id,
            "time_window_start": self.time_window_start.isoformat(),
            "time_window_end": self.time_window_end.isoformat(),
            "pipeline_version": self.pipeline_version,
            "provenance": {
                "pipeline_version": self.provenance.pipeline_version,
                "execution_timestamp": self.provenance.execution_timestamp.isoformat(),
                "telemetry_digest": self.provenance.telemetry_digest,
                "asset_id": self.provenance.asset_id,
                "standards_referenced": [
                    {
                        "standard_id": s.standard_id,
                        "edition_year": s.edition_year,
                        "purpose_context": s.purpose_context,
                        "associated_target": s.associated_target,
                    }
                    for s in self.provenance.standards_referenced
                ],
                "assumptions_applied": [
                    {
                        "parameter_name": a.parameter_name,
                        "assumed_value": _to_json_compatible(a.assumed_value),
                        "unit": a.unit,
                        "rationale": a.rationale,
                        "standard_reference": (
                            {
                                "standard_id": a.standard_reference.standard_id,
                                "edition_year": a.standard_reference.edition_year,
                                "purpose_context": a.standard_reference.purpose_context,
                                "associated_target": a.standard_reference.associated_target,
                            }
                            if a.standard_reference
                            else None
                        ),
                        "sensitivity_impact": a.sensitivity_impact,
                    }
                    for a in self.provenance.assumptions_applied
                ],
                "evidence_tally": _to_json_compatible(self.provenance.evidence_tally),
            },
            "validation_summary": {
                "total_records": self.validation_summary.total_records,
                "valid_records": self.validation_summary.valid_records,
                "suspect_records": self.validation_summary.suspect_records,
                "bad_records": self.validation_summary.bad_records,
                "missing_records": self.validation_summary.missing_records,
                "dropped_records": self.validation_summary.dropped_records,
                "out_of_range_records": self.validation_summary.out_of_range_records,
                "calibration_expired_records": self.validation_summary.calibration_expired_records,
            },
            "electrical_features": (
                {
                    "is_computed": self.electrical_features.is_computed,
                    "v_a_rms": serialize_measurement(self.electrical_features.v_a_rms),
                    "v_b_rms": serialize_measurement(self.electrical_features.v_b_rms),
                    "v_c_rms": serialize_measurement(self.electrical_features.v_c_rms),
                    "v_avg_rms": serialize_measurement(self.electrical_features.v_avg_rms),
                    "i_a_rms": serialize_measurement(self.electrical_features.i_a_rms),
                    "i_b_rms": serialize_measurement(self.electrical_features.i_b_rms),
                    "i_c_rms": serialize_measurement(self.electrical_features.i_c_rms),
                    "i_avg_rms": serialize_measurement(self.electrical_features.i_avg_rms),
                    "active_power_kw": serialize_measurement(self.electrical_features.active_power_kw),
                    "reactive_power_kvar": serialize_measurement(self.electrical_features.reactive_power_kvar),
                    "apparent_power_kva": serialize_measurement(self.electrical_features.apparent_power_kva),
                    "power_factor": serialize_measurement(self.electrical_features.power_factor),
                    "frequency_hz": serialize_measurement(self.electrical_features.frequency_hz),
                    "apparent_power_measured_kva": serialize_measurement(self.electrical_features.apparent_power_measured_kva),
                    "apparent_power_calculated_kva": serialize_measurement(self.electrical_features.apparent_power_calculated_kva),
                    "power_factor_measured": serialize_measurement(self.electrical_features.power_factor_measured),
                    "power_factor_calculated": serialize_measurement(self.electrical_features.power_factor_calculated),
                    "calculation_provenance": _to_json_compatible(self.electrical_features.calculation_provenance),
                    "asset_id": self.electrical_features.asset_id,
                }
                if self.electrical_features
                else None
            ),
            "transformer_loading": (
                {
                    "is_computed": self.transformer_loading.is_computed,
                    "loading_ratio_pu": serialize_measurement(self.transformer_loading.loading_ratio_pu),
                    "loading_percent": serialize_measurement(self.transformer_loading.loading_percent),
                    "loading_state": _to_json_compatible(self.transformer_loading.loading_state),
                    "total_apparent_power_kva": serialize_measurement(self.transformer_loading.total_apparent_power_kva),
                    "time_weighted_average_loading_pu": serialize_measurement(self.transformer_loading.time_weighted_average_loading_pu),
                    "peak_loading_ratio_pu": serialize_measurement(self.transformer_loading.peak_loading_ratio_pu),
                    "peak_loading_timestamp": self.transformer_loading.peak_loading_timestamp.isoformat() if self.transformer_loading.peak_loading_timestamp else None,
                    "is_overloaded": self.transformer_loading.is_overloaded,
                    "is_emergency": self.transformer_loading.is_emergency,
                    "total_overload_duration_seconds": _to_json_compatible(self.transformer_loading.total_overload_duration_seconds),
                    "overload_cycles": [_to_json_compatible(c.to_dict()) for c in self.transformer_loading.overload_cycles],
                    "calculation_provenance": _to_json_compatible(self.transformer_loading.calculation_provenance),
                }
                if self.transformer_loading
                else None
            ),
            "thermal_state": (
                {
                    "is_computed": self.thermal_state.is_computed,
                    "top_oil_temp_c": serialize_measurement(self.thermal_state.top_oil_temp_c),
                    "hot_spot_temp_c": serialize_measurement(self.thermal_state.hot_spot_temp_c),
                    "ambient_temp_c": serialize_measurement(self.thermal_state.ambient_temp_c),
                    "top_oil_rise_k": serialize_measurement(self.thermal_state.top_oil_rise_k),
                    "hot_spot_rise_k": serialize_measurement(self.thermal_state.hot_spot_rise_k),
                    "aging_acceleration_factor_faa": serialize_measurement(self.thermal_state.aging_acceleration_factor_faa),
                    "relative_ageing_rate_v": serialize_measurement(self.thermal_state.relative_ageing_rate_v),
                    "aging_acceleration_factor": serialize_measurement(self.thermal_state.aging_acceleration_factor),
                    "forward_interval_result": _to_json_compatible(self.thermal_state.forward_interval_result),
                    "equivalent_loss_of_life_hours": serialize_measurement(self.thermal_state.equivalent_loss_of_life_hours),
                    "cumulative_aging_hours": serialize_measurement(self.thermal_state.cumulative_aging_hours),
                    "loss_of_life_percent": serialize_measurement(self.thermal_state.loss_of_life_percent),
                    "reference_life_hours": _to_json_compatible(self.thermal_state.reference_life_hours),
                    "is_continuity_break": self.thermal_state.is_continuity_break,
                    "is_thermal_quarantined": self.thermal_state.is_thermal_quarantined,
                    "is_integration_complete": self.thermal_state.is_integration_complete,
                    "timestamp": self.thermal_state.timestamp.isoformat() if self.thermal_state.timestamp is not None else None,
                    "asset_id": self.thermal_state.asset_id,
                    "thermal_model_standard": _to_json_compatible(self.thermal_state.thermal_model_standard),
                    "aging_standard": _to_json_compatible(self.thermal_state.aging_standard),
                    "insulation_system": _to_json_compatible(self.thermal_state.insulation_system),
                    "faa_reference_temperature_c": _to_json_compatible(self.thermal_state.faa_reference_temperature_c),
                    "v_reference_temperature_c": _to_json_compatible(self.thermal_state.v_reference_temperature_c),
                    "issues": [_serialize_issue(issue) for issue in self.thermal_state.issues],
                    "calculation_provenance": _to_json_compatible(self.thermal_state.calculation_provenance),
                    "modeled_top_oil_temp_c": serialize_measurement(self.thermal_state.modeled_top_oil_temp_c),
                    "modeled_top_oil_rise_k": serialize_measurement(self.thermal_state.modeled_top_oil_rise_k),
                    "modeled_hot_spot_temp_c": serialize_measurement(self.thermal_state.modeled_hot_spot_temp_c),
                    "modeled_hot_spot_rise_k": serialize_measurement(self.thermal_state.modeled_hot_spot_rise_k),
                    "modeled_reference_basis": self.thermal_state.modeled_reference_basis,
                }
                if self.thermal_state
                else None
            ),
            "phase_imbalance": (
                {
                    "is_computed": self.phase_imbalance.is_computed,
                    "voltage_unbalance_factor_vuf": serialize_measurement(self.phase_imbalance.voltage_unbalance_factor_vuf),
                    "phase_voltage_unbalance_rate_pvur": serialize_measurement(self.phase_imbalance.phase_voltage_unbalance_rate_pvur),
                    "current_unbalance_factor_cuf": serialize_measurement(self.phase_imbalance.current_unbalance_factor_cuf),
                    "neutral_current_a": serialize_measurement(self.phase_imbalance.neutral_current_a),
                    "derating_factor_pu": serialize_measurement(self.phase_imbalance.derating_factor_pu),
                    "timestamp": self.phase_imbalance.timestamp.isoformat() if self.phase_imbalance.timestamp is not None else None,
                    "asset_id": self.phase_imbalance.asset_id,
                    "voltage_magnitude_imbalance": _to_json_compatible(self.phase_imbalance.voltage_magnitude_imbalance),
                    "current_magnitude_imbalance": _to_json_compatible(self.phase_imbalance.current_magnitude_imbalance),
                    "voltage_symmetrical_components": _to_json_compatible(self.phase_imbalance.voltage_symmetrical_components),
                    "current_symmetrical_components": _to_json_compatible(self.phase_imbalance.current_symmetrical_components),
                    "derating_assessment": _to_json_compatible(self.phase_imbalance.derating_assessment),
                    "issues": [_serialize_issue(issue) for issue in self.phase_imbalance.issues],
                    "calculation_provenance": _to_json_compatible(self.phase_imbalance.calculation_provenance),
                }
                if self.phase_imbalance
                else None
            ),
            "anomaly_assessment": (
                {
                    "is_computed": self.anomaly_assessment.is_computed,
                    "anomaly_detected": self.anomaly_assessment.anomaly_detected,
                    "anomaly_score": serialize_measurement(self.anomaly_assessment.anomaly_score),
                    "drift_detected": self.anomaly_assessment.drift_detected,
                    "drift_score": serialize_measurement(self.anomaly_assessment.drift_score),
                    "flagged_dimensions": _to_json_compatible(self.anomaly_assessment.flagged_dimensions),
                    "confidence": _to_json_compatible(self.anomaly_assessment.confidence),
                    "asset_id": self.anomaly_assessment.asset_id,
                    "evaluation_status": self.anomaly_assessment.evaluation_status,
                    "time_window_start": (
                        self.anomaly_assessment.time_window_start.isoformat()
                        if self.anomaly_assessment.time_window_start is not None
                        else None
                    ),
                    "time_window_end": (
                        self.anomaly_assessment.time_window_end.isoformat()
                        if self.anomaly_assessment.time_window_end is not None
                        else None
                    ),
                    "events": _to_json_compatible(self.anomaly_assessment.events),
                    "detector_statuses": _to_json_compatible(self.anomaly_assessment.detector_statuses),
                    "data_quality_event_count": self.anomaly_assessment.data_quality_event_count,
                    "qualifying_anomaly_event_count": self.anomaly_assessment.qualifying_anomaly_event_count,
                    "baseline_id": self.anomaly_assessment.baseline_id,
                    "config_digest": self.anomaly_assessment.config_digest,
                    "issues": [_serialize_issue(issue) for issue in self.anomaly_assessment.issues],
                    "calculation_provenance": _to_json_compatible(
                        self.anomaly_assessment.calculation_provenance
                    ),
                }
                if self.anomaly_assessment
                else None
            ),
            "decision_intelligence": (
                {
                    "is_computed": self.decision_intelligence.is_computed,
                    "health_index": serialize_measurement(self.decision_intelligence.health_index),
                    "risk_category": self.decision_intelligence.risk_category,
                    "action_urgency": self.decision_intelligence.action_urgency,
                    "active_limit_violations": _to_json_compatible(self.decision_intelligence.active_limit_violations),
                    "recommendations": _to_json_compatible(self.decision_intelligence.recommendations),
                }
                if self.decision_intelligence
                else None
            ),
            "issues": [_serialize_issue(issue) for issue in self.issues],
        }
