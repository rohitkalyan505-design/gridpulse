"""
GridPulse — Decision Intelligence & Operational Decision Support Contracts
(Legacy Step 1 Stub Preserved + Stage 5.2 Validated Contracts)

Approved Founder Decisions enforced here:
- J1: Categorical priority bands only (INFO, LOW, MEDIUM, HIGH, URGENT).
      No 0–100 Health Index, failure probability, or remaining useful life.
- J2: Legacy DecisionRuleCriteria, DecisionIntelligenceInput, and AssetDecisionResult
      remain untouched for backward compatibility.
- J3: Explicit caller-supplied DecisionPolicyConfig is required (no silent defaults).
- J4: Telemetry-only findings never auto-trigger maintenance/repair/switching.
      requires_human_review=True is an immutable contract invariant.
- J5: Core contracts are asset-agnostic; transformer-specific logic lives strictly
      in scientific.decisions.adapters.transformer.
"""

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    EvaluationStatus,
    EvidenceClassification,
    MeasurementQuality,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import (
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)
from scientific.contracts.results import (
    AnomalyAssessmentResult,
    ElectricalFeaturesResult,
    PhaseImbalanceResult,
    ThermalStateResult,
    TransformerLoadingResult,
    _to_json_compatible,
)


# ==============================================================================
# Legacy Step 1 Stub Contracts (PRESERVED UNCHANGED — Decision J2)
# ==============================================================================

@dataclass(frozen=True)
class DecisionRuleCriteria:
    """
    Legacy contract defining decision and health index configuration criteria.
    Preserved for backward compatibility only. Stage 5 operational decision
    support uses DecisionPolicyConfig with categorical priority bands (J1/J3).
    """
    health_index_scale_min: float = 0.0
    health_index_scale_max: float = 100.0
    critical_risk_threshold: float = 85.0
    high_risk_threshold: float = 70.0
    moderate_risk_threshold: float = 50.0
    criteria_weights: Dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class DecisionIntelligenceInput:
    """
    Legacy single-record input contract preserved for backward compatibility.
    Stage 5 batch operational decision support uses DecisionAssessmentInput.
    """
    asset_spec: TransformerAssetSpec
    features: ElectricalFeaturesResult
    loading: TransformerLoadingResult
    thermal: ThermalStateResult
    imbalance: PhaseImbalanceResult
    anomaly: AnomalyAssessmentResult
    operational_limits: OperationalLimits
    rule_criteria: Optional[DecisionRuleCriteria] = None


# ==============================================================================
# Stage 5.2 Enumerations (Locked Decisions J1 & J4)
# ==============================================================================

class RecommendationActionType(str, Enum):
    """Approved seven operational recommendation action classes."""
    DATA_QUALITY_INVESTIGATION = "DATA_QUALITY_INVESTIGATION"
    MEASUREMENT_VERIFICATION = "MEASUREMENT_VERIFICATION"
    INCREASED_MONITORING = "INCREASED_MONITORING"
    ENGINEERING_REVIEW = "ENGINEERING_REVIEW"
    SITE_INSPECTION_RECOMMENDED = "SITE_INSPECTION_RECOMMENDED"
    MAINTENANCE_REVIEW = "MAINTENANCE_REVIEW"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


class RecommendationPriorityBand(str, Enum):
    """Locked categorical priority bands only (J1 — no 0–100 score)."""
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    URGENT = "URGENT"


class RecommendationSourceKind(str, Enum):
    """Originating source type cited inside RecommendationEvidenceRef."""
    ANOMALY_EVENT = "ANOMALY_EVENT"
    OVERLOAD_CYCLE = "OVERLOAD_CYCLE"
    PROCESSING_ISSUE = "PROCESSING_ISSUE"
    STAGE_STATUS = "STAGE_STATUS"
    PIPELINE_METRIC = "PIPELINE_METRIC"


PRIORITY_RANK: Dict[RecommendationPriorityBand, int] = {
    RecommendationPriorityBand.INFO: 0,
    RecommendationPriorityBand.LOW: 1,
    RecommendationPriorityBand.MEDIUM: 2,
    RecommendationPriorityBand.HIGH: 3,
    RecommendationPriorityBand.URGENT: 4,
}

EVIDENCE_RANK: Dict[EvidenceClassification, int] = {
    EvidenceClassification.MEASURED: 0,
    EvidenceClassification.CALCULATED: 1,
    EvidenceClassification.MODELED: 2,
    EvidenceClassification.INFERRED: 3,
    EvidenceClassification.UNKNOWN: 4,
}

QUALITY_RANK: Dict[MeasurementQuality, int] = {
    MeasurementQuality.GOOD: 0,
    MeasurementQuality.SUSPECT: 1,
    MeasurementQuality.MISSING: 2,
    MeasurementQuality.CALIBRATION_EXPIRED: 3,
    MeasurementQuality.OUT_OF_RANGE: 4,
    MeasurementQuality.BAD: 5,
}

TELEMETRY_ONLY_ALLOWED_ACTIONS = frozenset({
    RecommendationActionType.DATA_QUALITY_INVESTIGATION,
    RecommendationActionType.MEASUREMENT_VERIFICATION,
    RecommendationActionType.INCREASED_MONITORING,
    RecommendationActionType.ENGINEERING_REVIEW,
    RecommendationActionType.SITE_INSPECTION_RECOMMENDED,
    RecommendationActionType.INSUFFICIENT_EVIDENCE,
})

ALL_ALLOWED_ASSET_CRITICALITIES = frozenset({"LOW", "STANDARD", "HIGH", "CRITICAL"})

# Explicit prohibited phrases for decision explanations (no confirmed-fault or autonomous claims)
PROHIBITED_RECOMMENDATION_PHRASES: Tuple[str, ...] = (
    "confirmed fault",
    "confirmed equipment failure",
    "will fail",
    "remaining useful life =",
    "failure probability",
    "automatically disconnect",
    "autonomous shutdown",
    "switch off breaker",
    "issue switching command",
    "replace immediately without inspection",
)


# ==============================================================================
# Validation & Deterministic Identity Helpers
# ==============================================================================

def _validate_non_empty_trimmed_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(
            f"{field_name} must be a non-empty string without leading/trailing whitespace, got {value!r}."
        )
    return value


def _validate_optional_trimmed_str(value: Any, field_name: str) -> Optional[str]:
    if value is None:
        return None
    return _validate_non_empty_trimmed_str(value, field_name)


def _validate_non_negative_finite_float(value: Any, field_name: str) -> float:
    if not is_finite_real(value):
        raise ValueError(
            f"{field_name} must be a finite numeric value (not bool), got {value!r}."
        )
    numeric = float(value)
    if numeric < 0.0:
        raise ValueError(f"{field_name} must be non-negative, got {value!r}.")
    return 0.0 if numeric == 0.0 else numeric


def _validate_int_min(
    value: Any,
    field_name: str,
    *,
    min_value: int,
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


def _validate_sha256_hex(value: Any, field_name: str, *, allow_none: bool = False) -> Optional[str]:
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name} must be a 64-character SHA-256 hex string, got None.")
    if (
        not isinstance(value, str)
        or len(value) != 64
        or not all(c in "0123456789abcdefABCDEF" for c in value)
    ):
        raise ValueError(
            f"{field_name} must be a 64-character SHA-256 hex string, got {value!r}."
        )
    return value


def _validate_json_dict(mapping: Any, field_name: str) -> None:
    if not isinstance(mapping, dict):
        raise ValueError(f"{field_name} must be a dict, got {type(mapping).__name__}.")
    for k in mapping:
        if type(k) is not str or not k or k != k.strip():
            raise ValueError(
                f"{field_name} keys must be exact non-empty trimmed built-in strings, got {k!r}."
            )
    encoded = _to_json_compatible(mapping)
    json.dumps(encoded, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_str_seq(seq: Any, field_name: str) -> Tuple[str, ...]:
    if not isinstance(seq, (list, tuple)):
        raise ValueError(f"{field_name} must be a list or tuple of strings.")
    out: List[str] = []
    for item in seq:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name} entries must be non-empty strings, got {item!r}.")
        out.append(item)
    return tuple(out)


def _validate_safe_text(text: str, field_name: str) -> None:
    lowered = text.lower()
    for phrase in PROHIBITED_RECOMMENDATION_PHRASES:
        if phrase in lowered:
            raise ValueError(
                f"{field_name} contains prohibited overclaim/actuation phrase {phrase!r}."
            )


def _canonical_json(obj: Any) -> bytes:
    if is_dataclass(obj) and not isinstance(obj, type):
        payload = {f.name: _to_json_compatible(getattr(obj, f.name)) for f in fields(obj)}
    else:
        payload = _to_json_compatible(obj)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def compute_recommendation_id(
    *,
    asset_id: str,
    rule_id: str,
    action_type: RecommendationActionType,
    primary_channels: Tuple[str, ...],
    anchor_start_time: Optional[datetime],
) -> str:
    """
    Computes a stable, deterministic recommendation identity anchored on:
    (asset_id, rule_id, action_type, sorted unique primary_channels, anchor_start_time).

    Mutable properties (priority, end_time, explanation prose, sample counts) are
    excluded so an ongoing issue retains stable identity across updates/re-runs.
    """
    _validate_non_empty_trimmed_str(asset_id, "asset_id")
    _validate_non_empty_trimmed_str(rule_id, "rule_id")
    if not isinstance(action_type, RecommendationActionType):
        raise ValueError(f"action_type must be a RecommendationActionType, got {action_type!r}.")
    if anchor_start_time is not None:
        _validate_strict_utc_timestamp(anchor_start_time, "anchor_start_time")

    payload = {
        "asset_id": asset_id,
        "rule_id": rule_id,
        "action_type": action_type.value,
        "primary_channels": sorted({c for c in primary_channels if c}),
        "anchor_start_time": anchor_start_time.isoformat() if anchor_start_time is not None else None,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    return f"rec-{digest}"


# ==============================================================================
# Stage 5.2 Core Immutable Contracts (Asset-Agnostic — Decision J5)
# ==============================================================================

@dataclass(frozen=True)
class OperationalContext:
    """
    Optional explicit caller-supplied customer operational context.
    Missing fields remain None / empty — never guessed or defaulted.
    """
    asset_criticality: Optional[str] = None
    criticality_source: Optional[str] = None
    has_maintenance_history: bool = False
    last_inspection_utc: Optional[datetime] = None
    last_maintenance_utc: Optional[datetime] = None
    open_work_order_refs: Tuple[str, ...] = ()
    operating_constraints: Tuple[str, ...] = ()
    customer_policy_reference: Optional[str] = None
    is_synthetic: bool = False

    def __post_init__(self) -> None:
        if self.asset_criticality is not None:
            _validate_non_empty_trimmed_str(self.asset_criticality, "asset_criticality")
            if self.asset_criticality not in ALL_ALLOWED_ASSET_CRITICALITIES:
                raise ValueError(
                    f"asset_criticality must be one of {sorted(ALL_ALLOWED_ASSET_CRITICALITIES)}, "
                    f"got {self.asset_criticality!r}."
                )
        _validate_optional_trimmed_str(self.criticality_source, "criticality_source")
        if self.asset_criticality is not None and self.criticality_source is None:
            raise ValueError("criticality_source is required when asset_criticality is supplied.")
        if not isinstance(self.has_maintenance_history, bool):
            raise ValueError("has_maintenance_history must be a bool.")
        if not isinstance(self.is_synthetic, bool):
            raise ValueError("is_synthetic must be a bool.")
        if self.last_inspection_utc is not None:
            _validate_strict_utc_timestamp(self.last_inspection_utc, "last_inspection_utc")
        if self.last_maintenance_utc is not None:
            _validate_strict_utc_timestamp(self.last_maintenance_utc, "last_maintenance_utc")
            if not self.has_maintenance_history:
                raise ValueError(
                    "last_maintenance_utc cannot be supplied when has_maintenance_history=False."
                )
        object.__setattr__(
            self,
            "open_work_order_refs",
            _validate_str_seq(self.open_work_order_refs, "open_work_order_refs"),
        )
        object.__setattr__(
            self,
            "operating_constraints",
            _validate_str_seq(self.operating_constraints, "operating_constraints"),
        )
        _validate_optional_trimmed_str(self.customer_policy_reference, "customer_policy_reference")


@dataclass(frozen=True)
class DecisionPolicyConfig:
    """
    Explicit caller-supplied policy governing deterministic recommendation eligibility
    and categorical priority mapping (Decisions J1, J3, J4).

    No hidden default policy exists; required thresholds and enabled_actions must be
    explicitly passed by the caller.
    """
    policy_id: str
    policy_version: str
    policy_provenance: str
    enabled_actions: Tuple[RecommendationActionType, ...]
    min_persistence_seconds_for_engineering_review: float
    min_corroborating_signals_for_inspection: int
    min_corroborating_signals_for_maintenance_review: int
    allow_maintenance_review: bool = False
    require_operational_context_for_maintenance_review: bool = True
    include_suspect_in_monitoring: bool = False
    compact_lower_band_cap: int = 50
    is_verified: bool = False
    is_synthetic_preset: bool = False
    priority_overrides: Dict[str, RecommendationPriorityBand] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.policy_id, "policy_id")
        _validate_non_empty_trimmed_str(self.policy_version, "policy_version")
        _validate_non_empty_trimmed_str(self.policy_provenance, "policy_provenance")
        if not isinstance(self.enabled_actions, (list, tuple)) or not self.enabled_actions:
            raise ValueError("enabled_actions must be a non-empty tuple/list of RecommendationActionType.")
        dedup_actions: List[RecommendationActionType] = []
        for action in self.enabled_actions:
            if not isinstance(action, RecommendationActionType):
                raise ValueError(
                    f"enabled_actions entries must be RecommendationActionType, got {action!r}."
                )
            if action not in dedup_actions:
                dedup_actions.append(action)
        object.__setattr__(self, "enabled_actions", tuple(sorted(dedup_actions, key=lambda a: a.value)))

        _validate_non_negative_finite_float(
            self.min_persistence_seconds_for_engineering_review,
            "min_persistence_seconds_for_engineering_review",
        )
        _validate_int_min(
            self.min_corroborating_signals_for_inspection,
            "min_corroborating_signals_for_inspection",
            min_value=2,
        )
        _validate_int_min(
            self.min_corroborating_signals_for_maintenance_review,
            "min_corroborating_signals_for_maintenance_review",
            min_value=2,
        )
        for flag_name in (
            "allow_maintenance_review",
            "require_operational_context_for_maintenance_review",
            "include_suspect_in_monitoring",
            "is_verified",
            "is_synthetic_preset",
        ):
            if not isinstance(getattr(self, flag_name), bool):
                raise ValueError(f"{flag_name} must be a bool.")
        _validate_int_min(self.compact_lower_band_cap, "compact_lower_band_cap", min_value=0)
        if self.is_synthetic_preset and self.is_verified:
            raise ValueError("A synthetic/demo policy preset cannot be marked is_verified=True.")
        if (
            self.allow_maintenance_review
            and RecommendationActionType.MAINTENANCE_REVIEW not in self.enabled_actions
        ):
            raise ValueError(
                "allow_maintenance_review=True requires MAINTENANCE_REVIEW in enabled_actions."
            )
        if not isinstance(self.priority_overrides, dict):
            raise ValueError("priority_overrides must be a dict.")
        clean_overrides: Dict[str, RecommendationPriorityBand] = {}
        for k, v in self.priority_overrides.items():
            if type(k) is not str or not k or k != k.strip():
                raise ValueError(
                    f"priority_overrides keys must be exact non-empty trimmed str, got {k!r}."
                )
            if not isinstance(v, RecommendationPriorityBand):
                raise ValueError(
                    f"priority_overrides[{k!r}] must be a RecommendationPriorityBand, got {v!r}."
                )
            clean_overrides[k] = v
        object.__setattr__(self, "priority_overrides", dict(sorted(clean_overrides.items())))

    def compute_policy_digest(self) -> str:
        """Returns deterministic SHA-256 hex digest over all policy fields."""
        payload = {
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "policy_provenance": self.policy_provenance,
            "enabled_actions": [a.value for a in self.enabled_actions],
            "min_persistence_seconds_for_engineering_review": float(
                self.min_persistence_seconds_for_engineering_review
            ),
            "min_corroborating_signals_for_inspection": self.min_corroborating_signals_for_inspection,
            "min_corroborating_signals_for_maintenance_review": (
                self.min_corroborating_signals_for_maintenance_review
            ),
            "allow_maintenance_review": self.allow_maintenance_review,
            "require_operational_context_for_maintenance_review": (
                self.require_operational_context_for_maintenance_review
            ),
            "include_suspect_in_monitoring": self.include_suspect_in_monitoring,
            "compact_lower_band_cap": self.compact_lower_band_cap,
            "is_verified": self.is_verified,
            "is_synthetic_preset": self.is_synthetic_preset,
            "priority_overrides": {k: v.value for k, v in sorted(self.priority_overrides.items())},
        }
        return hashlib.sha256(_canonical_json(payload)).hexdigest()


@dataclass(frozen=True)
class RecommendationEvidenceRef:
    """Immutable citation linking a recommendation to exact upstream evidence."""
    source_kind: RecommendationSourceKind
    source_id: str
    quality: MeasurementQuality
    evidence: EvidenceClassification
    channel_name: Optional[str] = None
    detector_id: Optional[str] = None
    method_type: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    observed_value: Optional[Measurement[float]] = None
    reference_value: Optional[Measurement[float]] = None
    score: Optional[Measurement[float]] = None
    threshold_applied: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.source_kind, RecommendationSourceKind):
            raise ValueError(f"source_kind must be RecommendationSourceKind, got {self.source_kind!r}.")
        _validate_non_empty_trimmed_str(self.source_id, "source_id")
        if not isinstance(self.quality, MeasurementQuality):
            raise ValueError(f"quality must be MeasurementQuality, got {self.quality!r}.")
        if not isinstance(self.evidence, EvidenceClassification):
            raise ValueError(f"evidence must be EvidenceClassification, got {self.evidence!r}.")
        _validate_optional_trimmed_str(self.channel_name, "channel_name")
        _validate_optional_trimmed_str(self.detector_id, "detector_id")
        _validate_optional_trimmed_str(self.method_type, "method_type")
        if self.start_time is not None:
            _validate_strict_utc_timestamp(self.start_time, "RecommendationEvidenceRef.start_time")
        if self.end_time is not None:
            _validate_strict_utc_timestamp(self.end_time, "RecommendationEvidenceRef.end_time")
        if self.start_time is not None and self.end_time is not None and self.end_time < self.start_time:
            raise ValueError("RecommendationEvidenceRef.end_time cannot precede start_time.")
        for m_name in ("observed_value", "reference_value", "score"):
            m_val = getattr(self, m_name)
            if m_val is not None and not isinstance(m_val, Measurement):
                raise ValueError(f"{m_name} must be a Measurement instance or None.")
        _validate_json_dict(self.threshold_applied, "threshold_applied")


@dataclass(frozen=True)
class DecisionRuleStatus:
    """Explicit execution accounting for a single deterministic decision rule."""
    rule_id: str
    rule_version: str
    status: EvaluationStatus
    evaluated_items: int
    emitted_recommendations: int
    reason: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.rule_id, "rule_id")
        _validate_non_empty_trimmed_str(self.rule_version, "rule_version")
        if not isinstance(self.status, EvaluationStatus):
            raise ValueError(f"status must be EvaluationStatus, got {self.status!r}.")
        _validate_int_min(self.evaluated_items, "evaluated_items", min_value=0)
        _validate_int_min(self.emitted_recommendations, "emitted_recommendations", min_value=0)
        if self.status != EvaluationStatus.EVALUATED:
            _validate_non_empty_trimmed_str(self.reason, "reason")
        elif self.reason is not None:
            _validate_non_empty_trimmed_str(self.reason, "reason")


@dataclass(frozen=True)
class DecisionRecommendation:
    """
    Immutable, human-review-required, evidence-linked operational recommendation.
    Never asserts confirmed equipment failure or autonomous control.
    """
    asset_id: str
    asset_class: str
    action_type: RecommendationActionType
    priority: RecommendationPriorityBand
    title: str
    explanation: str
    rule_id: str
    rule_version: str
    policy_id: str
    policy_digest: str
    run_id: str
    quality: MeasurementQuality
    evidence: EvidenceClassification
    execution_timestamp: datetime
    suggested_review_role: str
    recommendation_id: str = ""
    anchor_start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    primary_channels: Tuple[str, ...] = ()
    evidence_refs: Tuple[RecommendationEvidenceRef, ...] = ()
    source_event_ids: Tuple[str, ...] = ()
    source_measurement_refs: Tuple[str, ...] = ()
    limitations: Tuple[str, ...] = ()
    missing_information: Tuple[str, ...] = ()
    alternative_explanations: Tuple[str, ...] = ()
    requires_human_review: bool = True
    is_synthetic: bool = False

    def __post_init__(self) -> None:
        _validate_non_empty_trimmed_str(self.asset_id, "asset_id")
        _validate_non_empty_trimmed_str(self.asset_class, "asset_class")
        if not isinstance(self.action_type, RecommendationActionType):
            raise ValueError(f"action_type must be RecommendationActionType, got {self.action_type!r}.")
        if not isinstance(self.priority, RecommendationPriorityBand):
            raise ValueError(f"priority must be RecommendationPriorityBand, got {self.priority!r}.")
        _validate_non_empty_trimmed_str(self.title, "title")
        _validate_non_empty_trimmed_str(self.explanation, "explanation")
        _validate_safe_text(self.title, "title")
        _validate_safe_text(self.explanation, "explanation")
        _validate_non_empty_trimmed_str(self.rule_id, "rule_id")
        _validate_non_empty_trimmed_str(self.rule_version, "rule_version")
        _validate_non_empty_trimmed_str(self.policy_id, "policy_id")
        _validate_sha256_hex(self.policy_digest, "policy_digest")
        _validate_non_empty_trimmed_str(self.run_id, "run_id")
        if not isinstance(self.quality, MeasurementQuality):
            raise ValueError(f"quality must be MeasurementQuality, got {self.quality!r}.")
        if not isinstance(self.evidence, EvidenceClassification):
            raise ValueError(f"evidence must be EvidenceClassification, got {self.evidence!r}.")
        _validate_strict_utc_timestamp(self.execution_timestamp, "execution_timestamp")
        _validate_non_empty_trimmed_str(self.suggested_review_role, "suggested_review_role")
        if self.requires_human_review is not True:
            raise ValueError("requires_human_review must be True; autonomous execution is prohibited (J4).")
        if not isinstance(self.is_synthetic, bool):
            raise ValueError("is_synthetic must be a bool.")

        if self.anchor_start_time is not None:
            _validate_strict_utc_timestamp(self.anchor_start_time, "anchor_start_time")
        if self.end_time is not None:
            _validate_strict_utc_timestamp(self.end_time, "end_time")
        if self.anchor_start_time is not None and self.end_time is not None and self.end_time < self.anchor_start_time:
            raise ValueError("end_time cannot precede anchor_start_time.")

        channels = tuple(sorted(set(_validate_str_seq(self.primary_channels, "primary_channels"))))
        object.__setattr__(self, "primary_channels", channels)
        object.__setattr__(self, "source_event_ids", _validate_str_seq(self.source_event_ids, "source_event_ids"))
        object.__setattr__(
            self,
            "source_measurement_refs",
            _validate_str_seq(self.source_measurement_refs, "source_measurement_refs"),
        )
        object.__setattr__(self, "limitations", _validate_str_seq(self.limitations, "limitations"))
        object.__setattr__(
            self,
            "missing_information",
            _validate_str_seq(self.missing_information, "missing_information"),
        )
        object.__setattr__(
            self,
            "alternative_explanations",
            _validate_str_seq(self.alternative_explanations, "alternative_explanations"),
        )
        # L-02: Apply prohibited overclaim/actuation phrase checks across all text fields
        for seq_name in ("limitations", "missing_information", "alternative_explanations"):
            for idx, entry in enumerate(getattr(self, seq_name)):
                _validate_safe_text(entry, f"{seq_name}[{idx}]")

        if not isinstance(self.evidence_refs, (list, tuple)):
            raise ValueError("evidence_refs must be a list or tuple of RecommendationEvidenceRef.")
        refs_tuple = tuple(self.evidence_refs)
        for ref in refs_tuple:
            if not isinstance(ref, RecommendationEvidenceRef):
                raise ValueError(
                    f"evidence_refs entries must be RecommendationEvidenceRef, got {type(ref).__name__}."
                )
            # Never upgrade evidence or quality beyond cited source references
            if EVIDENCE_RANK[self.evidence] < EVIDENCE_RANK[ref.evidence]:
                raise ValueError(
                    f"Recommendation evidence ({self.evidence.value}) cannot be stronger than "
                    f"cited source evidence ({ref.evidence.value}) for source_id={ref.source_id!r}."
                )
            if QUALITY_RANK[self.quality] < QUALITY_RANK[ref.quality]:
                raise ValueError(
                    f"Recommendation quality ({self.quality.value}) cannot be better than "
                    f"cited source quality ({ref.quality.value}) for source_id={ref.source_id!r}."
                )
        object.__setattr__(self, "evidence_refs", refs_tuple)

        if self.action_type != RecommendationActionType.INSUFFICIENT_EVIDENCE and not refs_tuple:
            raise ValueError(
                f"Action {self.action_type.value} requires at least one RecommendationEvidenceRef."
            )

        # L-03: Every source_event_id must correspond to an ANOMALY_EVENT evidence_ref
        cited_event_ids = {
            ref.source_id
            for ref in refs_tuple
            if ref.source_kind == RecommendationSourceKind.ANOMALY_EVENT
        }
        for evt_id in self.source_event_ids:
            if evt_id not in cited_event_ids:
                raise ValueError(
                    f"source_event_id {evt_id!r} does not match any ANOMALY_EVENT in evidence_refs."
                )

        expected_id = compute_recommendation_id(
            asset_id=self.asset_id,
            rule_id=self.rule_id,
            action_type=self.action_type,
            primary_channels=channels,
            anchor_start_time=self.anchor_start_time,
        )
        if not self.recommendation_id:
            object.__setattr__(self, "recommendation_id", expected_id)
        elif self.recommendation_id != expected_id:
            raise ValueError(
                f"recommendation_id {self.recommendation_id!r} does not match deterministic identity "
                f"{expected_id!r}."
            )


@dataclass(frozen=True)
class DecisionAssessmentInput:
    """
    Validated Stage 5 input container requiring the full ScientificPipelineResult
    and an explicit caller-supplied DecisionPolicyConfig (no silent defaults).
    """
    pipeline_result: Any
    policy: DecisionPolicyConfig
    asset_spec: Optional[Any] = None
    operational_context: Optional[OperationalContext] = None
    tenant_id: Optional[str] = None

    def __post_init__(self) -> None:
        from scientific.pipeline.contracts import ScientificPipelineResult

        if not isinstance(self.pipeline_result, ScientificPipelineResult):
            raise TypeError(
                "DecisionAssessmentInput requires a full ScientificPipelineResult instance; "
                f"compact dicts and {type(self.pipeline_result).__name__} are rejected."
            )
        if not isinstance(self.policy, DecisionPolicyConfig):
            raise TypeError(
                f"policy must be an explicit DecisionPolicyConfig instance, "
                f"got {type(self.policy).__name__}."
            )
        if self.operational_context is not None and not isinstance(self.operational_context, OperationalContext):
            raise TypeError(
                f"operational_context must be OperationalContext or None, "
                f"got {type(self.operational_context).__name__}."
            )
        _validate_optional_trimmed_str(self.tenant_id, "tenant_id")

        target_asset = self.pipeline_result.asset_id
        if target_asset is not None:
            _validate_non_empty_trimmed_str(target_asset, "pipeline_result.asset_id")
        if self.asset_spec is not None:
            spec_asset = getattr(self.asset_spec, "asset_id", None)
            if not isinstance(spec_asset, str) or not spec_asset.strip():
                raise ValueError("asset_spec must expose a non-empty string asset_id.")
            if target_asset is not None and spec_asset != target_asset:
                raise ValueError(
                    f"asset_spec.asset_id ({spec_asset!r}) does not match "
                    f"pipeline_result.asset_id ({target_asset!r})."
                )
        aa = self.pipeline_result.anomaly_assessment
        if aa is not None and aa.asset_id is not None and target_asset is not None:
            if aa.asset_id != target_asset:
                raise ValueError(
                    f"anomaly_assessment.asset_id ({aa.asset_id!r}) does not match "
                    f"pipeline_result.asset_id ({target_asset!r})."
                )
        if self.pipeline_result.provenance is None:
            raise ValueError(
                "DecisionAssessmentInput requires pipeline_result.provenance for authoritative "
                "execution_timestamp and run lineage."
            )


@dataclass(frozen=True)
class DecisionAssessmentResult:
    """
    Immutable result emitted by the deterministic decision-support engine.
    Coexists alongside legacy AssetDecisionResult without altering it (Decision J2).
    """
    is_computed: bool
    asset_id: Optional[str]
    asset_class: str
    evaluation_status: EvaluationStatus
    run_id: str
    policy_id: str
    policy_version: str
    policy_digest: str
    execution_timestamp: datetime
    config_digest: Optional[str] = None
    time_window_start: Optional[datetime] = None
    time_window_end: Optional[datetime] = None
    recommendations: Tuple[DecisionRecommendation, ...] = ()
    rule_statuses: Dict[str, DecisionRuleStatus] = field(default_factory=dict)
    insufficient_evidence_reasons: Tuple[str, ...] = ()
    issues: Tuple[ProcessingIssue, ...] = ()
    tenant_id: Optional[str] = None
    calculation_provenance: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.is_computed, bool):
            raise ValueError("is_computed must be a bool.")
        _validate_optional_trimmed_str(self.asset_id, "asset_id")
        _validate_non_empty_trimmed_str(self.asset_class, "asset_class")
        if not isinstance(self.evaluation_status, EvaluationStatus):
            raise ValueError(
                f"evaluation_status must be EvaluationStatus, got {self.evaluation_status!r}."
            )
        _validate_non_empty_trimmed_str(self.run_id, "run_id")
        _validate_non_empty_trimmed_str(self.policy_id, "policy_id")
        _validate_non_empty_trimmed_str(self.policy_version, "policy_version")
        _validate_sha256_hex(self.policy_digest, "policy_digest")
        _validate_strict_utc_timestamp(self.execution_timestamp, "execution_timestamp")
        _validate_sha256_hex(self.config_digest, "config_digest", allow_none=True)
        if self.time_window_start is not None:
            _validate_strict_utc_timestamp(self.time_window_start, "time_window_start")
        if self.time_window_end is not None:
            _validate_strict_utc_timestamp(self.time_window_end, "time_window_end")
        if (
            self.time_window_start is not None
            and self.time_window_end is not None
            and self.time_window_end < self.time_window_start
        ):
            raise ValueError("time_window_end cannot precede time_window_start.")
        _validate_optional_trimmed_str(self.tenant_id, "tenant_id")
        if not isinstance(self.recommendations, (list, tuple)):
            raise ValueError("recommendations must be a list or tuple.")
        recs = tuple(self.recommendations)
        for rec in recs:
            if not isinstance(rec, DecisionRecommendation):
                raise ValueError(
                    f"recommendations entries must be DecisionRecommendation, got {type(rec).__name__}."
                )
            if self.asset_id is not None and rec.asset_id != self.asset_id:
                raise ValueError(
                    f"Recommendation asset_id ({rec.asset_id!r}) mismatches assessment asset_id ({self.asset_id!r})."
                )
        object.__setattr__(self, "recommendations", recs)
        object.__setattr__(
            self,
            "insufficient_evidence_reasons",
            _validate_str_seq(self.insufficient_evidence_reasons, "insufficient_evidence_reasons"),
        )
        if not isinstance(self.issues, (list, tuple)):
            raise ValueError("issues must be a list or tuple.")
        object.__setattr__(self, "issues", tuple(self.issues))
        if not isinstance(self.rule_statuses, dict):
            raise ValueError("rule_statuses must be a dict.")
        for k, v in self.rule_statuses.items():
            if type(k) is not str or not isinstance(v, DecisionRuleStatus):
                raise ValueError(f"Invalid rule_statuses entry {k!r}: {v!r}.")
        _validate_json_dict(self.calculation_provenance, "calculation_provenance")

    def to_dict(self) -> Dict[str, Any]:
        """Lossless strict RFC 8259 JSON-compatible dictionary serialization."""
        return {
            "is_computed": self.is_computed,
            "asset_id": self.asset_id,
            "asset_class": self.asset_class,
            "evaluation_status": self.evaluation_status.value,
            "run_id": self.run_id,
            "config_digest": self.config_digest,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "policy_digest": self.policy_digest,
            "execution_timestamp": self.execution_timestamp.isoformat(),
            "time_window_start": (
                self.time_window_start.isoformat() if self.time_window_start is not None else None
            ),
            "time_window_end": (
                self.time_window_end.isoformat() if self.time_window_end is not None else None
            ),
            "tenant_id": self.tenant_id,
            "recommendations": _to_json_compatible(list(self.recommendations)),
            "rule_statuses": _to_json_compatible(self.rule_statuses),
            "insufficient_evidence_reasons": list(self.insufficient_evidence_reasons),
            "issues": _to_json_compatible(list(self.issues)),
            "calculation_provenance": _to_json_compatible(self.calculation_provenance),
        }
