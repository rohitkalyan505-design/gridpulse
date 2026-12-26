"""
GridPulse — Compact Decision Assessment Serialization & Pagination (Stage 5.4)
Mirrors Stage 4.8 anomaly serialization guarantees:
- Strict RFC 8259 JSON compatibility.
- Every recommendation preserved deterministically across ordered pages with
  SHA-256 page_digest (never silently drops URGENT or HIGH recommendations).
- Oversize single items are kept intact with oversize_single_item=True.
- audit_artifact_ref stays None until a real external object is verified.
"""

from collections import Counter
import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from scientific.contracts.results import _to_json_compatible
from scientific.decisions.adapters.base import sort_recommendations_deterministically
from scientific.decisions.contracts import (
    DecisionAssessmentResult,
    DecisionRecommendation,
    RecommendationPriorityBand,
)

COMPACT_DECISION_SCHEMA_VERSION = "gridpulse.decisions.compact.v1"


def serialize_compact_recommendation(rec: DecisionRecommendation) -> Dict[str, Any]:
    return {
        "recommendation_id": rec.recommendation_id,
        "asset_id": rec.asset_id,
        "asset_class": rec.asset_class,
        "action_type": rec.action_type.value,
        "priority": rec.priority.value,
        "title": rec.title,
        "explanation": rec.explanation,
        "rule_id": rec.rule_id,
        "rule_version": rec.rule_version,
        "policy_id": rec.policy_id,
        "policy_digest": rec.policy_digest,
        "run_id": rec.run_id,
        "quality": rec.quality.value,
        "evidence": rec.evidence.value,
        "execution_timestamp": rec.execution_timestamp.isoformat(),
        "anchor_start_time": rec.anchor_start_time.isoformat() if rec.anchor_start_time else None,
        "end_time": rec.end_time.isoformat() if rec.end_time else None,
        "primary_channels": list(rec.primary_channels),
        "source_event_ids": list(rec.source_event_ids),
        "source_measurement_refs": list(rec.source_measurement_refs),
        "evidence_ref_count": len(rec.evidence_refs),
        "limitations": list(rec.limitations),
        "missing_information": list(rec.missing_information),
        "suggested_review_role": rec.suggested_review_role,
        "requires_human_review": rec.requires_human_review,
        "is_synthetic": rec.is_synthetic,
    }


def paginate_recommendations(
    recommendations: Sequence[DecisionRecommendation],
    *,
    page_size: Optional[int] = None,
    max_page_bytes: Optional[int] = None,
) -> List[Dict[str, Any]]:
    if page_size is not None and (isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1):
        raise ValueError(f"page_size must be an integer >= 1 or None, got {page_size!r}.")
    if max_page_bytes is not None and (
        isinstance(max_page_bytes, bool) or not isinstance(max_page_bytes, int) or max_page_bytes < 1
    ):
        raise ValueError(f"max_page_bytes must be an integer >= 1 or None, got {max_page_bytes!r}.")

    ordered = sort_recommendations_deterministically(recommendations)
    serialized = [serialize_compact_recommendation(r) for r in ordered]
    if not serialized:
        return []

    raw_pages: List[Tuple[List[Dict[str, Any]], bool]] = []
    current: List[Dict[str, Any]] = []
    current_bytes = 2
    current_oversize = False

    for item in serialized:
        item_len = len(
            json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        )
        would_exceed_count = page_size is not None and len(current) >= page_size
        would_exceed_bytes = (
            max_page_bytes is not None
            and len(current) > 0
            and (current_bytes + item_len + 1) > max_page_bytes
        )
        if would_exceed_count or would_exceed_bytes:
            raw_pages.append((current, current_oversize))
            current = []
            current_bytes = 2
            current_oversize = False
        current.append(item)
        current_bytes += item_len + (1 if len(current) > 1 else 0)
        if max_page_bytes is not None and item_len > max_page_bytes:
            current_oversize = True
    if current:
        raw_pages.append((current, current_oversize))

    total_pages = len(raw_pages)
    total_recs = len(serialized)
    pages: List[Dict[str, Any]] = []
    for idx, (page_items, oversize) in enumerate(raw_pages):
        digest = hashlib.sha256(
            json.dumps(page_items, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        pages.append(
            {
                "page_index": idx,
                "total_pages": total_pages,
                "page_item_count": len(page_items),
                "total_recommendations": total_recs,
                "page_digest": digest,
                "oversize_single_item": oversize,
                "recommendations": page_items,
            }
        )
    return pages


def serialize_compact_decision_assessment(
    assessment: DecisionAssessmentResult,
    *,
    page_size: Optional[int] = None,
    max_page_bytes: Optional[int] = None,
    page_index: int = 0,
    audit_artifact_ref: Optional[str] = None,
) -> Dict[str, Any]:
    if isinstance(page_index, bool) or not isinstance(page_index, int) or page_index < 0:
        raise ValueError(f"page_index must be an integer >= 0, got {page_index!r}.")

    ordered = sort_recommendations_deterministically(assessment.recommendations)
    prio_counts: Counter = Counter(r.priority.value for r in ordered)
    action_counts: Counter = Counter(r.action_type.value for r in ordered)
    pages = paginate_recommendations(ordered, page_size=page_size, max_page_bytes=max_page_bytes)

    if pages:
        if page_index >= len(pages):
            raise IndexError(
                f"page_index={page_index} out of range (total_pages={len(pages)})."
            )
        selected = pages[page_index]
        page_items = selected["recommendations"]
        total_pages = selected["total_pages"]
        pending_count = len(ordered) - len(page_items)
        page_digest = selected["page_digest"]
        oversize = selected["oversize_single_item"]
    else:
        page_items = []
        total_pages = 0
        pending_count = 0
        page_digest = None
        oversize = False

    omissions: List[str] = ["per_recommendation.evidence_refs_detail"]
    if pending_count > 0:
        omissions.append("recommendations_on_other_pages")

    return {
        "schema_version": COMPACT_DECISION_SCHEMA_VERSION,
        "audit_artifact_ref": audit_artifact_ref,
        "is_computed": assessment.is_computed,
        "asset_id": assessment.asset_id,
        "asset_class": assessment.asset_class,
        "evaluation_status": assessment.evaluation_status.value,
        "run_id": assessment.run_id,
        "config_digest": assessment.config_digest,
        "policy_id": assessment.policy_id,
        "policy_version": assessment.policy_version,
        "policy_digest": assessment.policy_digest,
        "execution_timestamp": assessment.execution_timestamp.isoformat(),
        "time_window_start": (
            assessment.time_window_start.isoformat() if assessment.time_window_start else None
        ),
        "time_window_end": (
            assessment.time_window_end.isoformat() if assessment.time_window_end else None
        ),
        "tenant_id": assessment.tenant_id,
        "recommendation_count_total": len(ordered),
        "counts_by_priority": {band.value: prio_counts[band.value] for band in RecommendationPriorityBand},
        "counts_by_action": {k: action_counts[k] for k in sorted(action_counts)},
        "recommendations": page_items,
        "pagination": {
            "is_paginated": total_pages > 1,
            "page_index": page_index if pages else 0,
            "total_pages": total_pages,
            "page_size": page_size,
            "max_page_bytes": max_page_bytes,
            "total_recommendations": len(ordered),
            "returned_count": len(page_items),
            "pending_count": pending_count,
            "page_digest": page_digest,
            "oversize_single_item": oversize,
        },
        "rule_statuses": _to_json_compatible(assessment.rule_statuses),
        "insufficient_evidence_reasons": list(assessment.insufficient_evidence_reasons),
        "omissions": omissions,
    }
