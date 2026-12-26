"""
GridPulse — Decision Intelligence & Operational Decision Support Module
Asset-agnostic deterministic core + TransformerRuleAdapter (Stage 5).
Preserves legacy DecisionRuleCriteria / DecisionIntelligenceInput compatibility.
"""

from scientific.decisions.adapters import (
    DecisionContext,
    DecisionRuleAdapter,
    TransformerRuleAdapter,
    sort_recommendations_deterministically,
)
from scientific.decisions.contracts import (
    DecisionAssessmentInput,
    DecisionAssessmentResult,
    DecisionIntelligenceInput,
    DecisionPolicyConfig,
    DecisionRecommendation,
    DecisionRuleCriteria,
    DecisionRuleStatus,
    OperationalContext,
    PROHIBITED_RECOMMENDATION_PHRASES,
    RecommendationActionType,
    RecommendationEvidenceRef,
    RecommendationPriorityBand,
    RecommendationSourceKind,
    TELEMETRY_ONLY_ALLOWED_ACTIONS,
    compute_recommendation_id,
)
from scientific.decisions.engine import DecisionSupportEngine
from scientific.decisions.serialization import (
    COMPACT_DECISION_SCHEMA_VERSION,
    paginate_recommendations,
    serialize_compact_decision_assessment,
    serialize_compact_recommendation,
)

__all__ = [
    "COMPACT_DECISION_SCHEMA_VERSION",
    "DecisionAssessmentInput",
    "DecisionAssessmentResult",
    "DecisionContext",
    "DecisionIntelligenceInput",
    "DecisionPolicyConfig",
    "DecisionRecommendation",
    "DecisionRuleAdapter",
    "DecisionRuleCriteria",
    "DecisionRuleStatus",
    "DecisionSupportEngine",
    "OperationalContext",
    "PROHIBITED_RECOMMENDATION_PHRASES",
    "RecommendationActionType",
    "RecommendationEvidenceRef",
    "RecommendationPriorityBand",
    "RecommendationSourceKind",
    "TELEMETRY_ONLY_ALLOWED_ACTIONS",
    "TransformerRuleAdapter",
    "compute_recommendation_id",
    "paginate_recommendations",
    "serialize_compact_decision_assessment",
    "serialize_compact_recommendation",
    "sort_recommendations_deterministically",
]
