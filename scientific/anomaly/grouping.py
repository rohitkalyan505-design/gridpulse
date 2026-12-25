"""
GridPulse — Deterministic Anomaly Event Grouping & Identity Helpers
Groups contiguous anomalous points into AnomalyEvent episodes with:
- Stable event_id anchored strictly on (asset_id, detector_id, category, channel_name, start_time).
- Explicit continuity breaks across missing/unusable samples or gaps > max_gap_seconds.
- Configurable min_consecutive_samples, min_persistence_duration_seconds, merge_gap_seconds,
  and cooldown_seconds.
- Deterministic output sorting.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from scientific.anomaly.contracts import AnomalyEvent, compute_anomaly_event_id
from scientific.anomaly.quality import (
    derive_event_evidence,
    worst_quality,
)
from scientific.contracts.enums import (
    AnomalyAttribution,
    AnomalyCategory,
    DetectorMethodType,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.measurement import Measurement

_SEVERITY_RANK: Dict[IssueSeverity, int] = {
    IssueSeverity.INFO: 0,
    IssueSeverity.WARNING: 1,
    IssueSeverity.CRITICAL: 2,
}


@dataclass(frozen=True)
class PointObservation:
    """Single detector observation candidate prior to episode grouping."""

    timestamp: datetime
    is_anomalous: bool
    quality: MeasurementQuality
    evidence: EvidenceClassification
    severity: IssueSeverity = IssueSeverity.WARNING
    observed: Optional[Measurement[float]] = None
    reference: Optional[Measurement[float]] = None
    score: Optional[Measurement[float]] = None
    message: str = ""
    supporting_issue_codes: List[str] = field(default_factory=list)


def sort_events_deterministically(events: List[AnomalyEvent]) -> List[AnomalyEvent]:
    """Deterministic total order: CRITICAL first, then start_time, detector, channel, event_id."""
    return sorted(
        events,
        key=lambda e: (
            -_SEVERITY_RANK.get(e.severity, 0),
            e.start_time,
            e.detector_id,
            e.category.value,
            e.channel_name,
            e.event_id,
        ),
    )


def group_contiguous_observations(
    *,
    observations: List[PointObservation],
    asset_id: str,
    detector_id: str,
    method_type: DetectorMethodType,
    category: AnomalyCategory,
    attribution: AnomalyAttribution,
    channel_name: str,
    threshold_applied: Dict[str, Any],
    max_gap_seconds: Optional[float],
    min_consecutive_samples: int = 1,
    min_persistence_duration_seconds: float = 0.0,
    merge_gap_seconds: Optional[float] = None,
    cooldown_seconds: float = 0.0,
    is_statistical: bool = False,
    alternative_explanations: Optional[List[str]] = None,
    limitations: Optional[List[str]] = None,
    summary_message_prefix: str = "Observed anomaly",
) -> List[AnomalyEvent]:
    """
    Groups chronological PointObservation entries into immutable AnomalyEvent episodes.

    Normal terminating records and unusable gaps NEVER contribute to sample_count,
    quality, evidence, or duration unless continuity is preserved strictly between
    contributing anomalous records.
    """
    if not observations:
        return []

    raw_episodes: List[Dict[str, Any]] = []
    active: Optional[Dict[str, Any]] = None

    def _close_active(continuity_break: bool) -> None:
        nonlocal active
        if active is None:
            return
        active["continuity_break"] = continuity_break
        raw_episodes.append(active)
        active = None

    for idx, obs in enumerate(observations):
        prev_obs = observations[idx - 1] if idx > 0 else None
        gap_break = False
        if prev_obs is not None:
            dt = (obs.timestamp - prev_obs.timestamp).total_seconds()
            if dt <= 0.0:
                gap_break = True
            elif max_gap_seconds is not None and dt > max_gap_seconds:
                gap_break = True

        if not obs.is_anomalous:
            if active is not None:
                _close_active(continuity_break=gap_break)
            continue

        if active is not None and gap_break:
            _close_active(continuity_break=True)

        if active is None:
            active = {
                "start_time": obs.timestamp,
                "end_time": obs.timestamp,
                "duration_seconds": 0.0,
                "samples": [obs],
                "continuity_break": False,
            }
        else:
            dt_step = (obs.timestamp - active["end_time"]).total_seconds()
            if dt_step > 0.0:
                active["duration_seconds"] += dt_step
            active["end_time"] = obs.timestamp
            active["samples"].append(obs)

    if active is not None:
        _close_active(continuity_break=False)

    # Optional deterministic merging of nearby episodes separated by <= merge_gap_seconds
    if merge_gap_seconds is not None and merge_gap_seconds >= 0.0 and len(raw_episodes) > 1:
        merged: List[Dict[str, Any]] = [raw_episodes[0]]
        for ep in raw_episodes[1:]:
            prev_ep = merged[-1]
            inter_gap = (ep["start_time"] - prev_ep["end_time"]).total_seconds()
            if not prev_ep["continuity_break"] and 0.0 <= inter_gap <= merge_gap_seconds:
                prev_ep["end_time"] = ep["end_time"]
                prev_ep["duration_seconds"] = (
                    prev_ep["end_time"] - prev_ep["start_time"]
                ).total_seconds()
                prev_ep["samples"].extend(ep["samples"])
                prev_ep["continuity_break"] = ep["continuity_break"]
            else:
                merged.append(ep)
        raw_episodes = merged

    events: List[AnomalyEvent] = []
    last_emitted_end: Optional[datetime] = None

    for ep in raw_episodes:
        samples: List[PointObservation] = ep["samples"]
        if len(samples) < min_consecutive_samples:
            continue
        if ep["duration_seconds"] < min_persistence_duration_seconds:
            continue
        if (
            cooldown_seconds > 0.0
            and last_emitted_end is not None
            and (ep["start_time"] - last_emitted_end).total_seconds() < cooldown_seconds
        ):
            continue

        # Aggregate conservatively strictly over contributing anomalous samples
        qualities = [s.quality for s in samples]
        evidences = [s.evidence for s in samples]
        max_sev = max((s.severity for s in samples), key=lambda sv: _SEVERITY_RANK.get(sv, 0))

        peak_score: Optional[Measurement[float]] = None
        for s in samples:
            if s.score is not None and s.score.value is not None:
                if peak_score is None or abs(s.score.value) > abs(peak_score.value):
                    peak_score = s.score

        observed_peak: Optional[Measurement[float]] = None
        reference_val: Optional[Measurement[float]] = None
        for s in samples:
            if s.observed is not None and s.observed.value is not None:
                if observed_peak is None or abs(s.observed.value) > abs(observed_peak.value):
                    observed_peak = s.observed
                    reference_val = s.reference
        if reference_val is None:
            for s in samples:
                if s.reference is not None:
                    reference_val = s.reference
                    break

        all_ev = list(evidences)
        if peak_score is not None:
            all_ev.append(peak_score.evidence)
        if observed_peak is not None:
            all_ev.append(observed_peak.evidence)
        event_ev = derive_event_evidence(all_ev, is_statistical=is_statistical)

        issue_codes = sorted({c for s in samples for c in s.supporting_issue_codes})
        ev_id = compute_anomaly_event_id(
            asset_id=asset_id,
            detector_id=detector_id,
            category=category,
            channel_name=channel_name,
            start_time=ep["start_time"],
        )
        msg = (
            f"{summary_message_prefix} on '{channel_name}' for asset '{asset_id}' "
            f"from {ep['start_time'].isoformat()} to {ep['end_time'].isoformat()} "
            f"({len(samples)} contributing sample(s), duration={ep['duration_seconds']:.1f}s)."
        )
        events.append(
            AnomalyEvent(
                event_id=ev_id,
                asset_id=asset_id,
                detector_id=detector_id,
                method_type=method_type,
                category=category,
                attribution=attribution,
                channel_name=channel_name,
                severity=max_sev,
                start_time=ep["start_time"],
                end_time=ep["end_time"],
                duration_seconds=float(ep["duration_seconds"]),
                sample_count=len(samples),
                continuity_break_detected=bool(ep["continuity_break"]),
                peak_score=peak_score,
                observed_peak=observed_peak,
                reference_value=reference_val,
                threshold_applied=dict(threshold_applied),
                quality=worst_quality(qualities),
                evidence=event_ev,
                supporting_issue_codes=issue_codes,
                alternative_explanations=list(alternative_explanations or []),
                limitations=list(limitations or []),
                message=msg,
            )
        )
        last_emitted_end = ep["end_time"]

    return sort_events_deterministically(events)
