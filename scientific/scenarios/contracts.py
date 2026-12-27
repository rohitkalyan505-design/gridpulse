"""
GridPulse — Deterministic Synthetic Scenario Suite Contracts (Stage 7C.1)

IMPORTANT:
- All scenarios generated under this module are strictly SYNTHETIC.
- Synthetic validation is NOT field validation and does NOT establish
  real-world transformer fault prediction accuracy or asset health.
- No wall-clock timestamps, uncontrolled randomness, or fabricated defaults.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    AnomalyCategory,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    MeasurementQuality,
)
from scientific.contracts.measurement import _validate_strict_utc_timestamp
from scientific.decisions.contracts import (
    RecommendationActionType,
    RecommendationPriorityBand,
)
from scientific.pipeline.contracts import ScientificPipelineConfig


SCENARIO_SCHEMA_VERSION = "gridpulse.scenario.v1"


class ScenarioCategory(str, Enum):
    NORMAL_OPERATION = "NORMAL_OPERATION"
    LOADING_AND_OVERLOAD = "LOADING_AND_OVERLOAD"
    PHASE_IMBALANCE = "PHASE_IMBALANCE"
    THERMAL_BEHAVIOR = "THERMAL_BEHAVIOR"
    TELEMETRY_INTEGRITY = "TELEMETRY_INTEGRITY"
    ANOMALY_DETECTION = "ANOMALY_DETECTION"
    DECISION_SUPPORT = "DECISION_SUPPORT"


class BehaviorClassification(str, Enum):
    DETERMINISTIC = "DETERMINISTIC"
    CONFIG_CONDITIONAL = "CONFIG_CONDITIONAL"


@dataclass(frozen=True)
class ScenarioExpectation:
    """Machine-checkable expectations for a deterministic synthetic scenario."""

    behavior_classification: BehaviorClassification = BehaviorClassification.DETERMINISTIC
    unverifiable_without_field_data: Tuple[str, ...] = ()

    # Pipeline & validation expectations
    expect_stage_statuses: Dict[str, EvaluationStatus] = field(default_factory=dict)
    expect_has_critical_issues: Optional[bool] = None
    expect_issue_codes_present: Tuple[str, ...] = ()
    expect_issue_codes_absent: Tuple[str, ...] = ()
    expect_min_records: Optional[int] = None
    expect_fail_closed: Optional[bool] = None

    # Loading / overload expectations
    expect_min_overload_cycles: Optional[int] = None
    expect_no_overload_cycles: bool = False
    expect_all_loading_missing: bool = False

    # Phase imbalance expectations
    expect_cmur_valid_count: Optional[int] = None
    expect_cmur_max_value: Optional[float] = None
    expect_cmur_min_value: Optional[float] = None
    expect_cmur_strictly_increasing: bool = False

    # Thermal expectations
    expect_thermal_available: Optional[bool] = None
    expect_thermal_modeled_available: Optional[bool] = None
    expect_min_non_quarantined_thermal: Optional[int] = None

    # Integrity / provenance expectations
    expect_chronologically_sorted_output: bool = False
    expect_all_sensor_ids_none: bool = False

    # Evidence & quality lineage expectations
    expect_evidence_present: Tuple[EvidenceClassification, ...] = ()
    expect_quality_present: Tuple[MeasurementQuality, ...] = ()
    expect_evidence_absent: Tuple[EvidenceClassification, ...] = ()

    # Anomaly expectations
    expect_anomaly_detected: Optional[bool] = None
    expect_drift_detected: Optional[bool] = None
    expect_detector_statuses: Dict[str, EvaluationStatus] = field(default_factory=dict)
    expect_anomaly_categories_present: Tuple[AnomalyCategory, ...] = ()
    expect_anomaly_methods_present: Tuple[DetectorMethodType, ...] = ()
    expect_max_anomaly_events: Optional[int] = None

    # Decision support expectations
    expect_recommendation_actions_present: Tuple[RecommendationActionType, ...] = ()
    expect_recommendation_actions_absent: Tuple[RecommendationActionType, ...] = ()
    expect_priority_bands_present: Tuple[RecommendationPriorityBand, ...] = ()
    expect_no_recommendations: bool = False
    expect_human_review_required: bool = True

    # Optional CSV round-trip consistency check
    expect_csv_roundtrip: bool = False


@dataclass(frozen=True)
class ScenarioCheckResult:
    """Single machine-checked assertion outcome within a scenario run."""

    name: str
    passed: bool
    expected: Any
    actual: Any

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "expected": self.expected,
            "actual": self.actual,
        }


@dataclass(frozen=True)
class SyntheticScenario:
    """
    Immutable definition of a deterministic synthetic transformer scenario.
    `build_input` must return a brand-new raw telemetry object (RawTelemetryBatch
    or dict) and fresh ScientificPipelineConfig on every invocation so scenarios
    never share mutable state.
    """

    scenario_id: str
    name: str
    description: str
    category: ScenarioCategory
    asset_spec: Optional[TransformerAssetSpec]
    nominal_interval_seconds: float
    start_timestamp: datetime
    execution_timestamp: datetime
    sample_count: int
    units_declared: Dict[str, str]
    sensor_ids: Tuple[str, ...]
    build_input: Callable[[], Tuple[Any, ScientificPipelineConfig]]
    expectation: ScenarioExpectation
    seed: Optional[int] = None
    generation_params: Dict[str, Any] = field(default_factory=dict)
    assumption_notes: Tuple[str, ...] = ()
    known_limitations: Tuple[str, ...] = ()
    is_synthetic: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_id, str) or not self.scenario_id or self.scenario_id != self.scenario_id.strip():
            raise ValueError(f"scenario_id must be a non-empty trimmed string, got {self.scenario_id!r}.")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name must be a non-empty string.")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("description must be a non-empty string.")
        if not isinstance(self.category, ScenarioCategory):
            raise ValueError(f"category must be a ScenarioCategory, got {self.category!r}.")
        if isinstance(self.nominal_interval_seconds, bool) or self.nominal_interval_seconds <= 0:
            raise ValueError("nominal_interval_seconds must be > 0.")
        _validate_strict_utc_timestamp(self.start_timestamp, "start_timestamp")
        _validate_strict_utc_timestamp(self.execution_timestamp, "execution_timestamp")
        if isinstance(self.sample_count, bool) or not isinstance(self.sample_count, int) or self.sample_count < 0:
            raise ValueError("sample_count must be an integer >= 0.")
        if self.seed is not None and (isinstance(self.seed, bool) or not isinstance(self.seed, int)):
            raise ValueError("seed must be an int or None.")
        if not callable(self.build_input):
            raise ValueError("build_input must be callable.")
        if self.is_synthetic is not True:
            raise ValueError("SyntheticScenario.is_synthetic must always be True.")


@dataclass(frozen=True)
class ScenarioRunOutcome:
    """Structured outcome of executing one SyntheticScenario."""

    scenario_id: str
    name: str
    category: str
    behavior_classification: str
    passed: bool
    checks: Tuple[ScenarioCheckResult, ...]
    run_id: Optional[str] = None
    config_digest: Optional[str] = None
    telemetry_digest: Optional[str] = None
    stage_statuses: Dict[str, str] = field(default_factory=dict)
    anomaly_detected: Optional[bool] = None
    drift_detected: Optional[bool] = None
    anomaly_event_count: int = 0
    recommendation_actions: Tuple[str, ...] = ()
    error: Optional[str] = None
    is_synthetic: bool = True
    schema_version: str = SCENARIO_SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "is_synthetic": self.is_synthetic,
            "scenario_id": self.scenario_id,
            "name": self.name,
            "category": self.category,
            "behavior_classification": self.behavior_classification,
            "passed": self.passed,
            "checks": [c.to_dict() for c in self.checks],
            "run_id": self.run_id,
            "config_digest": self.config_digest,
            "telemetry_digest": self.telemetry_digest,
            "stage_statuses": dict(self.stage_statuses),
            "anomaly_detected": self.anomaly_detected,
            "drift_detected": self.drift_detected,
            "anomaly_event_count": self.anomaly_event_count,
            "recommendation_actions": list(self.recommendation_actions),
            "error": self.error,
        }
