"""
GridPulse — Asset-Agnostic Decision Rule Adapter Interface
Defines shared adapter contracts and conservative evidence/priority helpers
so asset-specific rules (starting with TransformerRuleAdapter) never contaminate
the generic DecisionSupportEngine (Decision J5).
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from scientific.anomaly.contracts import AnomalyEvent
from scientific.contracts.enums import (
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.decisions.contracts import (
    DecisionAssessmentInput,
    DecisionPolicyConfig,
    DecisionRecommendation,
    DecisionRuleStatus,
    EVIDENCE_RANK,
    PRIORITY_RANK,
    QUALITY_RANK,
    RecommendationActionType,
    RecommendationEvidenceRef,
    RecommendationPriorityBand,
    RecommendationSourceKind,
)

UNUSABLE_FOR_PHYSICAL_ACTION = frozenset({
    MeasurementQuality.BAD,
    MeasurementQuality.OUT_OF_RANGE,
    MeasurementQuality.MISSING,
    MeasurementQuality.CALIBRATION_EXPIRED,
})


@dataclass(frozen=True)
class DecisionContext:
    """Resolved execution metadata shared by rules in a single deterministic run."""
    asset_id: str
    run_id: str
    policy_digest: str
    execution_timestamp: datetime
    is_synthetic: bool


def worst_quality(qualities: Iterable[MeasurementQuality]) -> MeasurementQuality:
    items = list(qualities)
    if not items:
        return MeasurementQuality.MISSING
    return max(items, key=lambda q: QUALITY_RANK.get(q, 5))


def weakest_evidence(evidences: Iterable[EvidenceClassification]) -> EvidenceClassification:
    items = list(evidences)
    if not items:
        return EvidenceClassification.UNKNOWN
    return max(items, key=lambda e: EVIDENCE_RANK.get(e, 4))


def resolve_priority(
    rule_id: str,
    base_priority: RecommendationPriorityBand,
    policy: DecisionPolicyConfig,
) -> RecommendationPriorityBand:
    """Applies explicit caller-configured priority override for rule_id, if present."""
    return policy.priority_overrides.get(rule_id, base_priority)


def escalate_priority_for_criticality(
    priority: RecommendationPriorityBand,
    asset_criticality: Optional[str],
) -> RecommendationPriorityBand:
    """
    Steps categorical priority up by one band only when the caller explicitly
    supplied asset_criticality='CRITICAL' (never invents criticality or scores).
    """
    if asset_criticality != "CRITICAL":
        return priority
    ladder = [
        RecommendationPriorityBand.INFO,
        RecommendationPriorityBand.LOW,
        RecommendationPriorityBand.MEDIUM,
        RecommendationPriorityBand.HIGH,
        RecommendationPriorityBand.URGENT,
    ]
    idx = ladder.index(priority)
    return ladder[min(idx + 1, len(ladder) - 1)]


def evidence_ref_from_event(event: AnomalyEvent) -> RecommendationEvidenceRef:
    return RecommendationEvidenceRef(
        source_kind=RecommendationSourceKind.ANOMALY_EVENT,
        source_id=event.event_id,
        channel_name=event.channel_name,
        detector_id=event.detector_id,
        method_type=event.method_type.value,
        quality=event.quality,
        evidence=event.evidence,
        start_time=event.start_time,
        end_time=event.end_time,
        observed_value=event.observed_peak,
        reference_value=event.reference_value,
        score=event.peak_score,
        threshold_applied=dict(event.threshold_applied),
    )


def evidence_ref_from_issue(issue: ProcessingIssue) -> RecommendationEvidenceRef:
    return RecommendationEvidenceRef(
        source_kind=RecommendationSourceKind.PROCESSING_ISSUE,
        source_id=f"{issue.stage}:{issue.code}",
        channel_name=issue.field_name,
        detector_id=None,
        method_type="DETERMINISTIC",
        quality=MeasurementQuality.SUSPECT if issue.severity == IssueSeverity.WARNING else MeasurementQuality.BAD,
        evidence=EvidenceClassification.UNKNOWN if issue.severity == IssueSeverity.CRITICAL else EvidenceClassification.CALCULATED,
        start_time=issue.timestamp,
        end_time=issue.timestamp,
        threshold_applied={"severity": issue.severity.value, "stage": issue.stage},
    )


def sort_recommendations_deterministically(
    recommendations: Sequence[DecisionRecommendation],
) -> Tuple[DecisionRecommendation, ...]:
    """Stable total ordering: URGENT first, then action, asset, anchor time, rule, ID."""
    return tuple(
        sorted(
            recommendations,
            key=lambda r: (
                -PRIORITY_RANK.get(r.priority, 0),
                r.action_type.value,
                r.asset_id,
                r.anchor_start_time.isoformat() if r.anchor_start_time is not None else "",
                r.rule_id,
                r.recommendation_id,
            ),
        )
    )


class DecisionRuleAdapter(ABC):
    """Asset-specific rule adapter plugged into the generic DecisionSupportEngine."""

    asset_class: str
    adapter_version: str

    @abstractmethod
    def validate_asset_spec(
        self,
        asset_spec: Optional[object],
        asset_id: str,
    ) -> Optional[ProcessingIssue]:
        """Validates optional asset_spec against this adapter's expected class and asset_id."""
        raise NotImplementedError

    @abstractmethod
    def evaluate(
        self,
        input_data: DecisionAssessmentInput,
        context: DecisionContext,
    ) -> Tuple[
        List[DecisionRecommendation],
        Dict[str, DecisionRuleStatus],
        List[str],
        List[ProcessingIssue],
    ]:
        """Evaluates deterministic rules without mutating inputs or running physics formulas."""
        raise NotImplementedError
