"""
GridPulse — Compact Anomaly Serialization & Critical-Event Pagination (Stage 4.8)
Provides strict RFC 8259 JSON compact serialization with:
- Readable measurement objects ({value, unit, quality, evidence}); no positional arrays.
- Guaranteed preservation of EVERY CRITICAL anomaly event individually.
- Deterministic pagination/chunking for CRITICAL events when a page size or byte
  budget is supplied (never silently truncates CRITICAL events).
- Deterministic WARNING/INFO capping with exact total counts, exact omitted counts,
  and grouped summaries (never downgrades severity).
- audit_artifact_ref remains None until a real external object is persisted.
- Storage-compatible Protocol for future external storage integration.
"""

from collections import Counter
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

from scientific.anomaly.contracts import AnomalyEvent
from scientific.anomaly.grouping import sort_events_deterministically
from scientific.contracts.enums import IssueSeverity
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import (
    AnomalyAssessmentResult,
    _to_json_compatible,
)

COMPACT_ANOMALY_SCHEMA_VERSION = "gridpulse.anomaly.compact.v1"


class AuditArtifactStore(Protocol):
    """Future external storage contract for persisting full audit payloads."""

    def store_audit_artifact(self, run_id: str, payload_json_bytes: bytes) -> str:
        """Persists full audit JSON and returns a real, verifiable artifact reference."""
        ...


def _compact_measurement(m: Optional[Measurement[Any]]) -> Optional[Dict[str, Any]]:
    if m is None:
        return None
    return {
        "value": _to_json_compatible(m.value),
        "unit": m.unit,
        "quality": m.quality.value if isinstance(m.quality, Enum) else m.quality,
        "evidence": m.evidence.value if isinstance(m.evidence, Enum) else m.evidence,
    }


def serialize_compact_anomaly_event(event: AnomalyEvent) -> Dict[str, Any]:
    """Serializes a single AnomalyEvent with readable measurement objects."""
    return {
        "event_id": event.event_id,
        "asset_id": event.asset_id,
        "detector_id": event.detector_id,
        "method_type": event.method_type.value,
        "category": event.category.value,
        "attribution": event.attribution.value,
        "channel_name": event.channel_name,
        "severity": event.severity.value,
        "start_time": event.start_time.isoformat(),
        "end_time": event.end_time.isoformat(),
        "duration_seconds": _to_json_compatible(event.duration_seconds),
        "sample_count": event.sample_count,
        "continuity_break_detected": event.continuity_break_detected,
        "peak_score": _compact_measurement(event.peak_score),
        "observed_peak": _compact_measurement(event.observed_peak),
        "reference_value": _compact_measurement(event.reference_value),
        "quality": event.quality.value,
        "evidence": event.evidence.value,
        "supporting_issue_codes": list(event.supporting_issue_codes),
        "message": event.message,
    }


def paginate_critical_events(
    critical_events: Sequence[AnomalyEvent],
    *,
    page_size: Optional[int] = None,
    max_page_bytes: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Deterministically partitions CRITICAL anomaly events into ordered pages so
    every single CRITICAL event remains individually recoverable.

    Guarantees:
    - Exact input ordering preserved (callers should pass deterministically sorted events).
    - Every event appears in exactly one page (zero drops, zero duplicates).
    - Stable event_id and SHA-256 page_digest per page.
    - Never fails silently when a single event exceeds max_page_bytes (keeps it intact
      in its own single-event page with oversize=True).
    """
    if page_size is not None and (isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1):
        raise ValueError(f"page_size must be an integer >= 1 or None, got {page_size!r}.")
    if max_page_bytes is not None and (
        isinstance(max_page_bytes, bool) or not isinstance(max_page_bytes, int) or max_page_bytes < 1
    ):
        raise ValueError(f"max_page_bytes must be an integer >= 1 or None, got {max_page_bytes!r}.")

    serialized = [serialize_compact_anomaly_event(e) for e in critical_events]
    if not serialized:
        return []

    raw_pages: List[Tuple[List[Dict[str, Any]], bool]] = []
    current: List[Dict[str, Any]] = []
    current_bytes = 2  # "[]"
    current_oversize = False

    for item in serialized:
        item_json = json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        item_len = len(item_json)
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
    total_events = len(serialized)
    pages: List[Dict[str, Any]] = []
    for idx, (page_items, oversize) in enumerate(raw_pages):
        digest_bytes = json.dumps(
            page_items, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        page_digest = hashlib.sha256(digest_bytes).hexdigest()
        pages.append(
            {
                "page_index": idx,
                "total_pages": total_pages,
                "page_event_count": len(page_items),
                "total_critical_events": total_events,
                "page_digest": page_digest,
                "oversize_single_event": oversize,
                "events": page_items,
            }
        )
    return pages


def _summarize_warning_info(
    events: Sequence[AnomalyEvent],
) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    for ev in events:
        key = (ev.severity.value, ev.category.value, ev.detector_id, ev.channel_name)
        entry = groups.get(key)
        if entry is None:
            entry = {
                "severity": ev.severity.value,
                "category": ev.category.value,
                "detector_id": ev.detector_id,
                "channel_name": ev.channel_name,
                "event_count": 0,
                "sample_count": 0,
                "first_start_time": ev.start_time.isoformat(),
                "last_end_time": ev.end_time.isoformat(),
                "_first_dt": ev.start_time,
                "_last_dt": ev.end_time,
            }
            groups[key] = entry
        entry["event_count"] += 1
        entry["sample_count"] += ev.sample_count
        if ev.start_time < entry["_first_dt"]:
            entry["_first_dt"] = ev.start_time
            entry["first_start_time"] = ev.start_time.isoformat()
        if ev.end_time > entry["_last_dt"]:
            entry["_last_dt"] = ev.end_time
            entry["last_end_time"] = ev.end_time.isoformat()

    out: List[Dict[str, Any]] = []
    for key in sorted(groups):
        e = groups[key]
        out.append(
            {
                "severity": e["severity"],
                "category": e["category"],
                "detector_id": e["detector_id"],
                "channel_name": e["channel_name"],
                "event_count": e["event_count"],
                "sample_count": e["sample_count"],
                "first_start_time": e["first_start_time"],
                "last_end_time": e["last_end_time"],
            }
        )
    return out


def serialize_compact_anomaly_assessment(
    assessment: AnomalyAssessmentResult,
    *,
    warning_info_cap: int = 50,
    critical_page_size: Optional[int] = None,
    critical_max_page_bytes: Optional[int] = None,
    critical_page_index: int = 0,
    audit_artifact_ref: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Produces a strict RFC 8259 JSON-compatible compact operational block for an
    AnomalyAssessmentResult without losing critical-event recoverability or exact counts.
    """
    if isinstance(warning_info_cap, bool) or not isinstance(warning_info_cap, int) or warning_info_cap < 0:
        raise ValueError(f"warning_info_cap must be an integer >= 0, got {warning_info_cap!r}.")
    if isinstance(critical_page_index, bool) or not isinstance(critical_page_index, int) or critical_page_index < 0:
        raise ValueError(f"critical_page_index must be an integer >= 0, got {critical_page_index!r}.")

    all_events: List[AnomalyEvent] = sort_events_deterministically(list(assessment.events))
    sev_counts: Counter = Counter()
    cat_counts: Counter = Counter()
    critical_events: List[AnomalyEvent] = []
    warning_events: List[AnomalyEvent] = []
    info_events: List[AnomalyEvent] = []

    for ev in all_events:
        sev_counts[ev.severity.value] += 1
        cat_counts[ev.category.value] += 1
        if ev.severity == IssueSeverity.CRITICAL:
            critical_events.append(ev)
        elif ev.severity == IssueSeverity.WARNING:
            warning_events.append(ev)
        else:
            info_events.append(ev)

    # CRITICAL pagination (every CRITICAL event preserved individually in deterministic pages)
    pages = paginate_critical_events(
        critical_events,
        page_size=critical_page_size,
        max_page_bytes=critical_max_page_bytes,
    )
    if pages:
        if critical_page_index >= len(pages):
            raise IndexError(
                f"critical_page_index={critical_page_index} out of range (total_pages={len(pages)})."
            )
        selected_page = pages[critical_page_index]
        critical_payload = selected_page["events"]
        total_pages = selected_page["total_pages"]
        pending_critical = len(critical_events) - len(critical_payload)
        page_digest = selected_page["page_digest"]
        oversize_single = selected_page["oversize_single_event"]
    else:
        critical_payload = []
        total_pages = 0
        pending_critical = 0
        page_digest = None
        oversize_single = False

    # WARNING before INFO capping (never converts WARNING to INFO)
    non_critical = warning_events + info_events
    retained_non_crit = non_critical[:warning_info_cap]
    omitted_non_crit = non_critical[warning_info_cap:]
    omitted_warning_count = sum(1 for e in omitted_non_crit if e.severity == IssueSeverity.WARNING)
    omitted_info_count = sum(1 for e in omitted_non_crit if e.severity == IssueSeverity.INFO)

    omissions: List[str] = [
        "per_event.threshold_applied",
        "per_event.alternative_explanations",
        "per_event.limitations",
        "measurement.metadata",
        "calculation_provenance",
    ]
    if omitted_warning_count > 0 or omitted_info_count > 0:
        omissions.append("non_critical_events_beyond_cap")
    if pending_critical > 0:
        omissions.append("critical_events_on_other_pages")

    return {
        "schema_version": COMPACT_ANOMALY_SCHEMA_VERSION,
        "audit_artifact_ref": audit_artifact_ref,
        "asset_id": assessment.asset_id,
        "evaluation_status": assessment.evaluation_status,
        "is_computed": assessment.is_computed,
        "anomaly_detected": assessment.anomaly_detected,
        "drift_detected": assessment.drift_detected,
        "anomaly_score": _compact_measurement(assessment.anomaly_score),
        "drift_score": _compact_measurement(assessment.drift_score),
        "confidence": _to_json_compatible(assessment.confidence),
        "flagged_dimensions": list(assessment.flagged_dimensions),
        "baseline_id": assessment.baseline_id,
        "config_digest": assessment.config_digest,
        "time_window_start": (
            assessment.time_window_start.isoformat()
            if assessment.time_window_start is not None
            else None
        ),
        "time_window_end": (
            assessment.time_window_end.isoformat()
            if assessment.time_window_end is not None
            else None
        ),
        "detector_statuses": _to_json_compatible(assessment.detector_statuses),
        "qualifying_anomaly_event_count": assessment.qualifying_anomaly_event_count,
        "data_quality_event_count": assessment.data_quality_event_count,
        "event_counts_total": len(all_events),
        "event_counts_by_severity": {
            "CRITICAL": sev_counts["CRITICAL"],
            "WARNING": sev_counts["WARNING"],
            "INFO": sev_counts["INFO"],
        },
        "event_counts_by_category": {k: cat_counts[k] for k in sorted(cat_counts)},
        "critical_events": critical_payload,
        "critical_event_pagination": {
            "is_paginated": total_pages > 1,
            "page_index": critical_page_index if pages else 0,
            "total_pages": total_pages,
            "page_size": critical_page_size,
            "max_page_bytes": critical_max_page_bytes,
            "total_critical_events": len(critical_events),
            "returned_critical_count": len(critical_payload),
            "pending_critical_count": pending_critical,
            "page_digest": page_digest,
            "oversize_single_event": oversize_single,
        },
        "warning_info_events": [serialize_compact_anomaly_event(e) for e in retained_non_crit],
        "warning_info_summary": _summarize_warning_info(non_critical),
        "omitted_warning_count": omitted_warning_count,
        "omitted_info_count": omitted_info_count,
        "omissions": omissions,
    }
