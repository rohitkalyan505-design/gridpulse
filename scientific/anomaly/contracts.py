"""
GridPulse — Anomaly Detection Module Contracts (Stage 4.4 Foundation)
Defines validated, immutable, evidence-aware boundary contracts for anomaly
detection, statistical baselines, detector configuration, grouped events,
and detector execution statuses.

Architectural Rules:
- No anomaly detector algorithms (M1–M7) or ML training live here.
- All timestamps are strictly UTC (offset +00:00); local time is never inferred.
- Statistical scores use canonical dimensionless unit 'ratio' with score_method metadata.
- Thresholds are explicitly caller-configured; no universal electrical limits are invented.
- Event IDs are anchored on (asset_id, detector_id, category, channel_name, start_time)
  and never depend on mutable event end_time.
- AnomalyDetectionInput requires the full ScientificPipelineResult and rejects compact dicts.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    AnomalyAttribution,
    AnomalyCategory,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
    ParameterSourceClass,
)
from scientific.contracts.measurement import (
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)
from scientific.contracts.results import (
    AnomalyAssessmentResult,
    _to_json_compatible,
)
from scientific.features.calculations import NEAR_ZERO_APPARENT_POWER_KVA
from scientific.pipeline.contracts import ScientificPipelineResult

_EVIDENCE_RANK: Dict[EvidenceClassification, int] = {
    EvidenceClassification.MEASURED: 0,
    EvidenceClassification.CALCULATED: 1,
    EvidenceClassification.MODELED: 2,
    EvidenceClassification.INFERRED: 3,
    EvidenceClassification.UNKNOWN: 4,
}


# ==============================================================================
# Validation & Identity Helpers
# ==============================================================================

def _validate_non_empty_trimmed_str(value: Any, field_name: str) -> str:
    """Requires a non-empty string with no leading or trailing whitespace."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(
            f"{field_name} must be a non-empty string without leading/trailing whitespace, got {value!r}."
        )
    return value


def _validate_optional_trimmed_str(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    return _validate_non_empty_trimmed_str(value, field_name)


def _validate_finite_float(
    value: Any,
    field_name: str,
    *,
    allow_none: bool = False,
    allow_negative: bool = False,
    allow_zero: bool = True,
) -> Optional[float]:
    """Validates a non-bool finite real number (catches overflowing integers)."""
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name} must be a finite numeric value, got None.")
    if not is_finite_real(value):
        raise ValueError(
            f"{field_name} must be a finite numeric value (not bool), got {value!r}."
        )
    numeric = float(value)
    if not allow_negative and numeric < 0.0:
        raise ValueError(f"{field_name} must be non-negative, got {value!r}.")
    if not allow_zero and numeric == 0.0:
        raise ValueError(f"{field_name} must be strictly positive, got {value!r}.")
    return 0.0 if numeric == 0.0 else numeric


def _validate_int_bound(
    value: Any,
    field_name: str,
    *,
    min_value: int = 0,
    allow_none: bool = False,
) -> Optional[int]:
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name} must be an integer >= {min_value}, got None.")
    if isinstance(value, bool) or not isinstance(value, int) or value < min_value:
        raise ValueError(
            f"{field_name} must be an integer (not bool) >= {min_value}, got {value!r}."
        )
    return value


def _validate_sha256_hex(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 64
        or not all(c in "0123456789abcdefABCDEF" for c in value)
    ):
        raise ValueError(
            f"{field_name} must be a 64-character SHA-256 hex string or None, got {value!r}."
        )
    return value


def _validate_strict_str_dict(mapping: Any, field_name: str) -> None:
    if not isinstance(mapping, dict):
        raise ValueError(f"{field_name} must be a dict, got {type(mapping).__name__}.")
    for k in mapping:
        if type(k) is not str or not k or k != k.strip():
            raise ValueError(
                f"{field_name} keys must be exact non-empty trimmed built-in strings, got {k!r}."
            )


def _validate_json_compatible_dict(mapping: Any, field_name: str) -> None:
    _validate_strict_str_dict(mapping, field_name)
    encoded = _to_json_compatible(mapping)
    json.dumps(encoded, sort_keys=True, separators=(",", ":"), allow_nan=False)


def compute_anomaly_event_id(
    asset_id: str,
    detector_id: str,
    category: AnomalyCategory,
    channel_name: str,
    start_time: datetime,
) -> str:
    """
    Computes a stable, deterministic anomaly event identifier anchored on:
    (asset_id, detector_id, category, channel_name, start_time).

    Mutable properties such as end_time, duration_seconds, sample_count, and
    peak_score are intentionally excluded so an ongoing event preserves its ID
    as it expands.
    """
    _validate_non_empty_trimmed_str(asset_id, "asset_id")
    _validate_non_empty_trimmed_str(detector_id, "detector_id")
    if not isinstance(category, AnomalyCategory):
        raise ValueError(f"category must be an AnomalyCategory enum, got {category!r}.")
    _validate_non_empty_trimmed_str(channel_name, "channel_name")
    _validate_strict_utc_timestamp(start_time, "start_time")

    payload = {
        "asset_id": asset_id,
        "detector_id": detector_id,
        "category": category.value,
        "channel_name": channel_name,
        "start_time": start_time.isoformat(),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"evt-{hashlib.sha256(encoded).hexdigest()[:24]}"


# ==============================================================================
# Statistical Baseline Contracts
# ==============================================================================

@dataclass(frozen=True)
class FeatureBaselineStats:
    """Frozen robust univariate historical baseline summary for a single feature."""

    feature_name: str
    unit: str
    median: float
    mad: float
    sample_count: int
    evidence: EvidenceClassification = EvidenceClassification.INFERRED
    iqr: Optional[float] = None
    min_value: Optional[float] = None
    max_value: Optional[float] = None

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.feature_name, "feature_name")
        _validate_non_empty_trimmed_str(self.unit, "unit")
        _validate_finite_float(self.median, "median", allow_negative=True, allow_zero=True)
        _validate_finite_float(self.mad, "mad", allow_negative=False, allow_zero=True)
        _validate_int_bound(self.sample_count, "sample_count", min_value=1)
        if not isinstance(self.evidence, EvidenceClassification):
            raise ValueError(
                f"evidence must be an EvidenceClassification enum, got {self.evidence!r}."
            )
        if self.evidence == EvidenceClassification.UNKNOWN:
            raise ValueError("FeatureBaselineStats cannot carry evidence=UNKNOWN.")
        _validate_finite_float(self.iqr, "iqr", allow_none=True, allow_negative=False, allow_zero=True)
        _validate_finite_float(
            self.min_value, "min_value", allow_none=True, allow_negative=True, allow_zero=True
        )
        _validate_finite_float(
            self.max_value, "max_value", allow_none=True, allow_negative=True, allow_zero=True
        )
        if self.min_value is not None and self.max_value is not None and self.min_value > self.max_value:
            raise ValueError("min_value cannot exceed max_value.")


@dataclass(frozen=True)
class AnomalyBaselineSpec:
    """
    Contract defining statistical baseline specification for an asset.
    Preserves Step 1 positional fields and legacy defaults:
    - anomaly_threshold = 3.0
    - drift_sensitivity = 0.05
    NOTE: Legacy defaults are preserved for compatibility only and do not
    represent universal electrical engineering limits.
    """

    baseline_id: str
    asset_id: str
    feature_names: List[str] = field(default_factory=list)
    anomaly_threshold: float = 3.0
    drift_sensitivity: float = 0.05
    model_metadata: Dict[str, Any] = field(default_factory=dict)
    # Stage 4.4 optional trailing fields
    baseline_window_start: Optional[datetime] = None
    baseline_window_end: Optional[datetime] = None
    feature_stats: Dict[str, FeatureBaselineStats] = field(default_factory=dict)
    min_baseline_samples: Optional[int] = None
    source_class: ParameterSourceClass = ParameterSourceClass.UNKNOWN
    is_verified: bool = False
    source_pipeline_version: Optional[str] = None
    source_config_digest: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.baseline_id, "baseline_id")
        _validate_non_empty_trimmed_str(self.asset_id, "asset_id")
        if not isinstance(self.feature_names, (list, tuple)):
            raise ValueError("feature_names must be a list or tuple of non-empty strings.")
        for name in self.feature_names:
            _validate_non_empty_trimmed_str(name, "feature_names entry")
        _validate_finite_float(
            self.anomaly_threshold, "anomaly_threshold", allow_negative=False, allow_zero=False
        )
        _validate_finite_float(
            self.drift_sensitivity, "drift_sensitivity", allow_negative=False, allow_zero=False
        )
        _validate_json_compatible_dict(self.model_metadata, "model_metadata")
        if self.baseline_window_start is not None:
            _validate_strict_utc_timestamp(self.baseline_window_start, "baseline_window_start")
        if self.baseline_window_end is not None:
            _validate_strict_utc_timestamp(self.baseline_window_end, "baseline_window_end")
        if (
            self.baseline_window_start is not None
            and self.baseline_window_end is not None
            and self.baseline_window_end < self.baseline_window_start
        ):
            raise ValueError("baseline_window_end cannot precede baseline_window_start.")
        _validate_strict_str_dict(self.feature_stats, "feature_stats")
        for key, stats in self.feature_stats.items():
            if not isinstance(stats, FeatureBaselineStats):
                raise ValueError(
                    f"feature_stats[{key!r}] must be a FeatureBaselineStats instance, got {type(stats).__name__}."
                )
            if stats.feature_name != key:
                raise ValueError(
                    f"feature_stats key {key!r} does not match stats.feature_name {stats.feature_name!r}."
                )
        _validate_int_bound(
            self.min_baseline_samples, "min_baseline_samples", min_value=1, allow_none=True
        )
        if not isinstance(self.source_class, ParameterSourceClass):
            raise ValueError(
                f"source_class must be a ParameterSourceClass enum, got {self.source_class!r}."
            )
        if not isinstance(self.is_verified, bool):
            raise ValueError(f"is_verified must be a bool, got {self.is_verified!r}.")
        _validate_optional_trimmed_str(self.source_pipeline_version, "source_pipeline_version")
        _validate_sha256_hex(self.source_config_digest, "source_config_digest")


# ==============================================================================
# Explicit Per-Detector Threshold Configurations (No Universal Limits)
# ==============================================================================

@dataclass(frozen=True)
class ExcursionDetectorConfig:
    """Explicit configuration for M1 persistence and excursion aggregation."""

    min_persistence_duration_seconds: float = 0.0
    min_consecutive_samples: int = 1
    use_asset_operational_limits: bool = True
    min_episode_count_for_repeat: Optional[int] = None
    voltage_lower_pu: Optional[float] = None
    voltage_upper_pu: Optional[float] = None
    max_vuf_percent: Optional[float] = None
    max_pvur_percent: Optional[float] = None
    max_cuf_percent: Optional[float] = None
    max_cmur_percent: Optional[float] = None

    def __post_init__(self) -> None:
        _validate_finite_float(
            self.min_persistence_duration_seconds,
            "min_persistence_duration_seconds",
            allow_negative=False,
            allow_zero=True,
        )
        _validate_int_bound(self.min_consecutive_samples, "min_consecutive_samples", min_value=1)
        if not isinstance(self.use_asset_operational_limits, bool):
            raise ValueError("use_asset_operational_limits must be a bool.")
        _validate_int_bound(
            self.min_episode_count_for_repeat,
            "min_episode_count_for_repeat",
            min_value=2,
            allow_none=True,
        )
        v_lo = _validate_finite_float(
            self.voltage_lower_pu, "voltage_lower_pu", allow_none=True, allow_negative=False, allow_zero=False
        )
        v_hi = _validate_finite_float(
            self.voltage_upper_pu, "voltage_upper_pu", allow_none=True, allow_negative=False, allow_zero=False
        )
        if v_lo is not None and v_hi is not None and v_lo >= v_hi:
            raise ValueError("voltage_lower_pu must be strictly less than voltage_upper_pu.")
        for fname in ("max_vuf_percent", "max_pvur_percent", "max_cuf_percent", "max_cmur_percent"):
            _validate_finite_float(
                getattr(self, fname), fname, allow_none=True, allow_negative=False, allow_zero=True
            )


@dataclass(frozen=True)
class RateLimitRule:
    """Caller-configured step-jump and/or rate-of-change rule for a single channel."""

    unit: str
    max_step_abs: Optional[float] = None
    max_rate_per_second: Optional[float] = None
    spike_return_window_samples: Optional[int] = None

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.unit, "unit")
        step = _validate_finite_float(
            self.max_step_abs, "max_step_abs", allow_none=True, allow_negative=False, allow_zero=True
        )
        rate = _validate_finite_float(
            self.max_rate_per_second,
            "max_rate_per_second",
            allow_none=True,
            allow_negative=False,
            allow_zero=True,
        )
        if step is None and rate is None:
            raise ValueError("RateLimitRule requires at least one of max_step_abs or max_rate_per_second.")
        _validate_int_bound(
            self.spike_return_window_samples,
            "spike_return_window_samples",
            min_value=1,
            allow_none=True,
        )


@dataclass(frozen=True)
class RateOfChangeDetectorConfig:
    """Explicit configuration for M2 rate-of-change and spike detection."""

    channel_limits: Dict[str, RateLimitRule]

    def __post_init__(self) -> None:
        _validate_strict_str_dict(self.channel_limits, "channel_limits")
        if not self.channel_limits:
            raise ValueError("RateOfChangeDetectorConfig.channel_limits must not be empty.")
        for key, rule in self.channel_limits.items():
            if not isinstance(rule, RateLimitRule):
                raise ValueError(
                    f"channel_limits[{key!r}] must be a RateLimitRule instance, got {type(rule).__name__}."
                )


@dataclass(frozen=True)
class ConsistencyDetectorConfig:
    """Explicit configuration for M3 cross-channel electrical consistency checks."""

    min_apparent_power_kva: float = NEAR_ZERO_APPARENT_POWER_KVA
    s_abs_tolerance_kva: Optional[float] = None
    s_rel_tolerance_ratio: Optional[float] = None
    pf_abs_tolerance: Optional[float] = None
    min_consecutive_samples: int = 1

    def __post_init__(self) -> None:
        min_s = _validate_finite_float(
            self.min_apparent_power_kva,
            "min_apparent_power_kva",
            allow_negative=False,
            allow_zero=False,
        )
        if min_s is None or min_s < NEAR_ZERO_APPARENT_POWER_KVA:
            raise ValueError(
                f"min_apparent_power_kva must be >= NEAR_ZERO_APPARENT_POWER_KVA "
                f"({NEAR_ZERO_APPARENT_POWER_KVA}), got {self.min_apparent_power_kva!r}."
            )
        s_abs = _validate_finite_float(
            self.s_abs_tolerance_kva, "s_abs_tolerance_kva", allow_none=True, allow_negative=False, allow_zero=True
        )
        s_rel = _validate_finite_float(
            self.s_rel_tolerance_ratio,
            "s_rel_tolerance_ratio",
            allow_none=True,
            allow_negative=False,
            allow_zero=True,
        )
        pf_tol = _validate_finite_float(
            self.pf_abs_tolerance, "pf_abs_tolerance", allow_none=True, allow_negative=False, allow_zero=True
        )
        if s_abs is None and s_rel is None and pf_tol is None:
            raise ValueError(
                "ConsistencyDetectorConfig requires at least one explicit tolerance "
                "(s_abs_tolerance_kva, s_rel_tolerance_ratio, or pf_abs_tolerance)."
            )
        _validate_int_bound(self.min_consecutive_samples, "min_consecutive_samples", min_value=1)


@dataclass(frozen=True)
class ThermalResidualConfig:
    """Explicit configuration for M4 measured-vs-modeled thermal residuals."""

    top_oil_abs_tolerance_k: Optional[float] = None
    hot_spot_abs_tolerance_k: Optional[float] = None
    min_consecutive_samples: int = 1
    min_duration_seconds: float = 0.0

    def __post_init__(self) -> None:
        oil_tol = _validate_finite_float(
            self.top_oil_abs_tolerance_k,
            "top_oil_abs_tolerance_k",
            allow_none=True,
            allow_negative=False,
            allow_zero=True,
        )
        hs_tol = _validate_finite_float(
            self.hot_spot_abs_tolerance_k,
            "hot_spot_abs_tolerance_k",
            allow_none=True,
            allow_negative=False,
            allow_zero=True,
        )
        if oil_tol is None and hs_tol is None:
            raise ValueError(
                "ThermalResidualConfig requires at least one explicit tolerance "
                "(top_oil_abs_tolerance_k or hot_spot_abs_tolerance_k)."
            )
        _validate_int_bound(self.min_consecutive_samples, "min_consecutive_samples", min_value=1)
        _validate_finite_float(
            self.min_duration_seconds, "min_duration_seconds", allow_negative=False, allow_zero=True
        )


@dataclass(frozen=True)
class TelemetryIntegrityConfig:
    """Explicit configuration for M5 telemetry integrity and cadence diagnostics."""

    min_completeness_ratio: Optional[float] = None
    flag_duplicate_timestamps: bool = True
    flag_irregular_intervals: bool = True
    flag_non_monotonic: bool = True

    def __post_init__(self) -> None:
        ratio = _validate_finite_float(
            self.min_completeness_ratio,
            "min_completeness_ratio",
            allow_none=True,
            allow_negative=False,
            allow_zero=False,
        )
        if ratio is not None and ratio > 1.0:
            raise ValueError(f"min_completeness_ratio must be in (0.0, 1.0], got {ratio!r}.")
        for fname in ("flag_duplicate_timestamps", "flag_irregular_intervals", "flag_non_monotonic"):
            if not isinstance(getattr(self, fname), bool):
                raise ValueError(f"{fname} must be a bool.")


@dataclass(frozen=True)
class BaselineDetectorConfig:
    """Explicit configuration for M6 robust median/MAD baseline deviation scoring."""

    feature_thresholds_mad_z: Dict[str, float]
    min_baseline_samples: int
    min_consecutive_samples: int = 1
    mad_floor_by_feature: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_strict_str_dict(self.feature_thresholds_mad_z, "feature_thresholds_mad_z")
        if not self.feature_thresholds_mad_z:
            raise ValueError("feature_thresholds_mad_z must not be empty.")
        for k, v in self.feature_thresholds_mad_z.items():
            _validate_finite_float(
                v, f"feature_thresholds_mad_z[{k!r}]", allow_negative=False, allow_zero=False
            )
        _validate_int_bound(self.min_baseline_samples, "min_baseline_samples", min_value=1)
        _validate_int_bound(self.min_consecutive_samples, "min_consecutive_samples", min_value=1)
        _validate_strict_str_dict(self.mad_floor_by_feature, "mad_floor_by_feature")
        for k, v in self.mad_floor_by_feature.items():
            _validate_finite_float(
                v, f"mad_floor_by_feature[{k!r}]", allow_negative=False, allow_zero=False
            )


@dataclass(frozen=True)
class DriftDetectorConfig:
    """Explicit configuration for M7 long-horizon trend and drift detection."""

    min_drift_samples: int
    min_elapsed_hours: float
    max_pairwise_samples: int = 500
    slope_thresholds_per_day: Dict[str, float] = field(default_factory=dict)
    significance_alpha: Optional[float] = None
    page_hinkley_delta: Dict[str, float] = field(default_factory=dict)
    page_hinkley_lambda: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_int_bound(self.min_drift_samples, "min_drift_samples", min_value=3)
        _validate_finite_float(
            self.min_elapsed_hours, "min_elapsed_hours", allow_negative=False, allow_zero=False
        )
        _validate_int_bound(self.max_pairwise_samples, "max_pairwise_samples", min_value=3)
        _validate_strict_str_dict(self.slope_thresholds_per_day, "slope_thresholds_per_day")
        for k, v in self.slope_thresholds_per_day.items():
            _validate_finite_float(
                v, f"slope_thresholds_per_day[{k!r}]", allow_negative=False, allow_zero=False
            )
        alpha = _validate_finite_float(
            self.significance_alpha,
            "significance_alpha",
            allow_none=True,
            allow_negative=False,
            allow_zero=False,
        )
        if alpha is not None and alpha >= 1.0:
            raise ValueError(f"significance_alpha must be strictly inside (0.0, 1.0), got {alpha!r}.")
        _validate_strict_str_dict(self.page_hinkley_delta, "page_hinkley_delta")
        for k, v in self.page_hinkley_delta.items():
            _validate_finite_float(
                v, f"page_hinkley_delta[{k!r}]", allow_negative=False, allow_zero=True
            )
        _validate_strict_str_dict(self.page_hinkley_lambda, "page_hinkley_lambda")
        for k, v in self.page_hinkley_lambda.items():
            _validate_finite_float(
                v, f"page_hinkley_lambda[{k!r}]", allow_negative=False, allow_zero=False
            )
        if not self.slope_thresholds_per_day and not self.page_hinkley_lambda:
            raise ValueError(
                "DriftDetectorConfig requires at least one explicit threshold mapping "
                "(slope_thresholds_per_day or page_hinkley_lambda)."
            )


@dataclass(frozen=True)
class AnomalyDetectionConfig:
    """
    Top-level caller-supplied configuration for the anomaly detection engine.
    ScientificPipelineConfig.execution_timestamp is the single authoritative
    execution timestamp; AnomalyDetectionConfig intentionally carries no
    execution_timestamp field.
    Enforces strict UTC semantics (no local timezone bucketing) and explicit
    detector configs (no silent universal electrical thresholds).
    """

    enable_m1_excursions: bool = False
    enable_m2_rate_of_change: bool = False
    enable_m3_consistency: bool = False
    enable_m4_thermal_residual: bool = False
    enable_m5_telemetry_integrity: bool = False
    enable_m6_baseline: bool = False
    enable_m7_drift: bool = False
    include_suspect_in_monitoring: bool = False
    threshold_provenance: str = "CALLER_CONFIGURED"
    max_gap_seconds: Optional[float] = None
    gap_multiplier: float = 2.0
    merge_gap_seconds: Optional[float] = None
    cooldown_seconds: float = 0.0
    compact_warning_info_cap: int = 50
    compact_max_critical_events: Optional[int] = None
    m1_config: Optional[ExcursionDetectorConfig] = None
    m2_config: Optional[RateOfChangeDetectorConfig] = None
    m3_config: Optional[ConsistencyDetectorConfig] = None
    m4_config: Optional[ThermalResidualConfig] = None
    m5_config: Optional[TelemetryIntegrityConfig] = None
    m6_config: Optional[BaselineDetectorConfig] = None
    m7_config: Optional[DriftDetectorConfig] = None

    def __post_init__(self) -> None:
        for flag_name in (
            "enable_m1_excursions",
            "enable_m2_rate_of_change",
            "enable_m3_consistency",
            "enable_m4_thermal_residual",
            "enable_m5_telemetry_integrity",
            "enable_m6_baseline",
            "enable_m7_drift",
            "include_suspect_in_monitoring",
        ):
            if not isinstance(getattr(self, flag_name), bool):
                raise ValueError(f"{flag_name} must be a bool.")
        _validate_non_empty_trimmed_str(self.threshold_provenance, "threshold_provenance")
        _validate_finite_float(
            self.max_gap_seconds, "max_gap_seconds", allow_none=True, allow_negative=False, allow_zero=False
        )
        _validate_finite_float(
            self.gap_multiplier, "gap_multiplier", allow_negative=False, allow_zero=False
        )
        _validate_finite_float(
            self.merge_gap_seconds,
            "merge_gap_seconds",
            allow_none=True,
            allow_negative=False,
            allow_zero=True,
        )
        _validate_finite_float(
            self.cooldown_seconds, "cooldown_seconds", allow_negative=False, allow_zero=True
        )
        _validate_int_bound(self.compact_warning_info_cap, "compact_warning_info_cap", min_value=0)
        _validate_int_bound(
            self.compact_max_critical_events,
            "compact_max_critical_events",
            min_value=1,
            allow_none=True,
        )
        required_pairs = (
            ("enable_m1_excursions", "m1_config", ExcursionDetectorConfig),
            ("enable_m2_rate_of_change", "m2_config", RateOfChangeDetectorConfig),
            ("enable_m3_consistency", "m3_config", ConsistencyDetectorConfig),
            ("enable_m4_thermal_residual", "m4_config", ThermalResidualConfig),
            ("enable_m5_telemetry_integrity", "m5_config", TelemetryIntegrityConfig),
            ("enable_m6_baseline", "m6_config", BaselineDetectorConfig),
            ("enable_m7_drift", "m7_config", DriftDetectorConfig),
        )
        for flag_name, cfg_name, cfg_type in required_pairs:
            cfg_val = getattr(self, cfg_name)
            if cfg_val is not None and not isinstance(cfg_val, cfg_type):
                raise ValueError(f"{cfg_name} must be a {cfg_type.__name__} instance or None.")
            if getattr(self, flag_name) and cfg_val is None:
                raise ValueError(f"{cfg_name} is required when {flag_name}=True.")


# ==============================================================================
# Event, Detector Status & Input Contracts
# ==============================================================================

@dataclass(frozen=True)
class AnomalyEvent:
    """
    Immutable, grouped anomaly observation with stable identity.
    event_id is anchored on (asset_id, detector_id, category, channel_name, start_time)
    and never changes as an ongoing event expands (end_time is excluded).
    """

    asset_id: str
    detector_id: str
    method_type: DetectorMethodType
    category: AnomalyCategory
    attribution: AnomalyAttribution
    channel_name: str
    severity: IssueSeverity
    start_time: datetime
    end_time: datetime
    duration_seconds: float
    sample_count: int
    quality: MeasurementQuality
    evidence: EvidenceClassification
    message: str
    continuity_break_detected: bool = False
    event_id: str = ""
    peak_score: Optional[Measurement[float]] = None
    observed_peak: Optional[Measurement[float]] = None
    reference_value: Optional[Measurement[float]] = None
    threshold_applied: Dict[str, Any] = field(default_factory=dict)
    supporting_issue_codes: List[str] = field(default_factory=list)
    alternative_explanations: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.asset_id, "asset_id")
        _validate_non_empty_trimmed_str(self.detector_id, "detector_id")
        if not isinstance(self.method_type, DetectorMethodType):
            raise ValueError(f"method_type must be a DetectorMethodType enum, got {self.method_type!r}.")
        if not isinstance(self.category, AnomalyCategory):
            raise ValueError(f"category must be an AnomalyCategory enum, got {self.category!r}.")
        if not isinstance(self.attribution, AnomalyAttribution):
            raise ValueError(f"attribution must be an AnomalyAttribution enum, got {self.attribution!r}.")
        _validate_non_empty_trimmed_str(self.channel_name, "channel_name")
        if not isinstance(self.severity, IssueSeverity):
            raise ValueError(f"severity must be an IssueSeverity enum, got {self.severity!r}.")
        _validate_strict_utc_timestamp(self.start_time, "AnomalyEvent.start_time")
        _validate_strict_utc_timestamp(self.end_time, "AnomalyEvent.end_time")
        if self.end_time < self.start_time:
            raise ValueError("AnomalyEvent.end_time cannot precede start_time.")
        _validate_finite_float(
            self.duration_seconds, "duration_seconds", allow_negative=False, allow_zero=True
        )
        _validate_int_bound(self.sample_count, "sample_count", min_value=1)
        if not isinstance(self.quality, MeasurementQuality):
            raise ValueError(f"quality must be a MeasurementQuality enum, got {self.quality!r}.")
        if not isinstance(self.evidence, EvidenceClassification):
            raise ValueError(f"evidence must be an EvidenceClassification enum, got {self.evidence!r}.")
        if not isinstance(self.continuity_break_detected, bool):
            raise ValueError("continuity_break_detected must be a bool.")
        _validate_non_empty_trimmed_str(self.message, "message")

        expected_id = compute_anomaly_event_id(
            asset_id=self.asset_id,
            detector_id=self.detector_id,
            category=self.category,
            channel_name=self.channel_name,
            start_time=self.start_time,
        )
        if not self.event_id:
            object.__setattr__(self, "event_id", expected_id)
        elif self.event_id != expected_id:
            raise ValueError(
                f"event_id {self.event_id!r} does not match stable identity {expected_id!r} "
                f"derived from (asset_id, detector_id, category, channel_name, start_time)."
            )

        if self.peak_score is not None:
            if not isinstance(self.peak_score, Measurement):
                raise ValueError("peak_score must be a Measurement instance or None.")
            if self.peak_score.unit != "ratio":
                raise ValueError(
                    f"peak_score must use canonical dimensionless unit 'ratio', got {self.peak_score.unit!r}."
                )
            score_method = self.peak_score.metadata.get("score_method")
            if not isinstance(score_method, str) or not score_method.strip():
                raise ValueError(
                    "peak_score.metadata must contain a non-empty 'score_method' string."
                )
            if _EVIDENCE_RANK[self.evidence] < _EVIDENCE_RANK[self.peak_score.evidence]:
                raise ValueError(
                    f"Event evidence ({self.evidence.value}) cannot be stronger than "
                    f"peak_score evidence ({self.peak_score.evidence.value})."
                )

        if self.observed_peak is not None:
            if not isinstance(self.observed_peak, Measurement):
                raise ValueError("observed_peak must be a Measurement instance or None.")
            if _EVIDENCE_RANK[self.evidence] < _EVIDENCE_RANK[self.observed_peak.evidence]:
                raise ValueError(
                    f"Event evidence ({self.evidence.value}) cannot be stronger than "
                    f"observed_peak evidence ({self.observed_peak.evidence.value})."
                )

        if self.reference_value is not None and not isinstance(self.reference_value, Measurement):
            raise ValueError("reference_value must be a Measurement instance or None.")

        _validate_json_compatible_dict(self.threshold_applied, "threshold_applied")
        for list_name in ("supporting_issue_codes", "alternative_explanations", "limitations"):
            lst = getattr(self, list_name)
            if not isinstance(lst, (list, tuple)):
                raise ValueError(f"{list_name} must be a list or tuple of strings.")
            for item in lst:
                if not isinstance(item, str) or not item.strip():
                    raise ValueError(f"{list_name} entries must be non-empty strings, got {item!r}.")


@dataclass(frozen=True)
class AnomalyDetectorStatus:
    """Explicit execution status and sample accounting for a single detector."""

    detector_id: str
    method_type: DetectorMethodType
    status: EvaluationStatus
    evaluated_samples: int
    excluded_unusable_samples: int
    suppressed_samples: int = 0
    event_count: int = 0
    reason: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.detector_id, "detector_id")
        if not isinstance(self.method_type, DetectorMethodType):
            raise ValueError(f"method_type must be a DetectorMethodType enum, got {self.method_type!r}.")
        if not isinstance(self.status, EvaluationStatus):
            raise ValueError(f"status must be an EvaluationStatus enum, got {self.status!r}.")
        _validate_int_bound(self.evaluated_samples, "evaluated_samples", min_value=0)
        _validate_int_bound(self.excluded_unusable_samples, "excluded_unusable_samples", min_value=0)
        _validate_int_bound(self.suppressed_samples, "suppressed_samples", min_value=0)
        _validate_int_bound(self.event_count, "event_count", min_value=0)
        if self.status != EvaluationStatus.EVALUATED:
            if not isinstance(self.reason, str) or not self.reason.strip():
                raise ValueError(
                    f"reason is required when detector status is {self.status.value}."
                )
        elif self.reason is not None:
            _validate_non_empty_trimmed_str(self.reason, "reason")


@dataclass(frozen=True)
class AnomalyDetectionInput:
    """
    Validated input container for anomaly detection.
    Requires the full ScientificPipelineResult; compact dictionaries and
    raw dicts are strictly rejected.
    """

    pipeline_result: ScientificPipelineResult
    config: AnomalyDetectionConfig
    asset_spec: Optional[TransformerAssetSpec] = None
    baseline_spec: Optional[AnomalyBaselineSpec] = None
    nominal_interval_seconds: Optional[float] = None
    record_timestamps: Optional[Tuple[datetime, ...]] = None

    def __post_init__(self) -> None:
        if not isinstance(self.pipeline_result, ScientificPipelineResult):
            raise TypeError(
                f"AnomalyDetectionInput requires a full ScientificPipelineResult instance; "
                f"compact dictionaries and {type(self.pipeline_result).__name__} are rejected."
            )
        if not isinstance(self.config, AnomalyDetectionConfig):
            raise TypeError(
                f"config must be an AnomalyDetectionConfig instance, got {type(self.config).__name__}."
            )

        target_asset_id = self.pipeline_result.asset_id
        if target_asset_id is not None:
            _validate_non_empty_trimmed_str(target_asset_id, "pipeline_result.asset_id")

        if self.asset_spec is not None:
            if not isinstance(self.asset_spec, TransformerAssetSpec):
                raise TypeError("asset_spec must be a TransformerAssetSpec instance or None.")
            if target_asset_id is not None and self.asset_spec.asset_id != target_asset_id:
                raise ValueError(
                    f"asset_spec.asset_id ({self.asset_spec.asset_id!r}) does not match "
                    f"pipeline_result.asset_id ({target_asset_id!r})."
                )

        if self.baseline_spec is not None:
            if not isinstance(self.baseline_spec, AnomalyBaselineSpec):
                raise TypeError("baseline_spec must be an AnomalyBaselineSpec instance or None.")
            if target_asset_id is not None and self.baseline_spec.asset_id != target_asset_id:
                raise ValueError(
                    f"baseline_spec.asset_id ({self.baseline_spec.asset_id!r}) does not match "
                    f"pipeline_result.asset_id ({target_asset_id!r})."
                )

        # Verify asset homogeneity across per-record pipeline outputs
        if target_asset_id is not None:
            for label, items in (
                ("electrical_features", self.pipeline_result.electrical_features),
                ("phase_imbalances", self.pipeline_result.phase_imbalances),
                ("thermal_states", self.pipeline_result.thermal_states),
            ):
                for idx, item in enumerate(items):
                    item_asset = getattr(item, "asset_id", None)
                    if item_asset is not None and item_asset != target_asset_id:
                        raise ValueError(
                            f"{label}[{idx}].asset_id ({item_asset!r}) does not match "
                            f"pipeline_result.asset_id ({target_asset_id!r})."
                        )

        _validate_finite_float(
            self.nominal_interval_seconds,
            "nominal_interval_seconds",
            allow_none=True,
            allow_negative=False,
            allow_zero=False,
        )
        if (
            self.nominal_interval_seconds is not None
            and self.pipeline_result.nominal_interval_seconds is not None
            and self.nominal_interval_seconds != self.pipeline_result.nominal_interval_seconds
        ):
            raise ValueError(
                f"nominal_interval_seconds ({self.nominal_interval_seconds}) conflicts with "
                f"pipeline_result.nominal_interval_seconds ({self.pipeline_result.nominal_interval_seconds})."
            )

        if self.record_timestamps is not None:
            if not isinstance(self.record_timestamps, (tuple, list)):
                raise ValueError("record_timestamps must be a tuple/list of strict UTC datetimes.")
            for idx, ts in enumerate(self.record_timestamps):
                _validate_strict_utc_timestamp(ts, f"record_timestamps[{idx}]")
