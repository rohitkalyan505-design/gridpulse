"""
GridPulse — M5: Telemetry Integrity and Cadence Diagnostics Detector
Reuses and deduplicates existing validation/pipeline/loading/thermal/imbalance
diagnostics and checks cadence regularity using nominal_interval_seconds ONLY
when legitimately supplied.

Safety rule:
- Every event emitted by M5 carries attribution = DATA_QUALITY_OBSERVATION.
- M5 events NEVER independently set anomaly_detected = True.
"""

from datetime import datetime
from typing import Dict, List, Optional, Tuple

from scientific.anomaly.contracts import (
    AnomalyCategory,
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
    compute_anomaly_event_id,
)
from scientific.anomaly.detectors.base import AnomalyDetector, DetectionContext
from scientific.anomaly.grouping import sort_events_deterministically
from scientific.anomaly.quality import (
    build_ratio_score,
    extract_record_timestamp,
)
from scientific.contracts.enums import (
    AnomalyAttribution,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import ProcessingIssue

DETECTOR_ID = "M5_TELEMETRY_INTEGRITY"

_TELEMETRY_ISSUE_CODES = frozenset({
    "WARN_FLATLINE_DETECTED",
    "WARN_DUPLICATE_CONFLICTING",
    "INFO_DUPLICATE_IDENTICAL",
    "ERR_CALIBRATION_EXPIRED",
    "ERR_SANITY_LIMIT_EXCEEDED",
    "ERR_POWER_FACTOR_OUT_OF_BOUNDS",
    "ERR_INVALID_NUMERIC",
    "ERR_MISSING_UNIT",
    "ERR_UNSUPPORTED_UNIT",
    "WARN_UNKNOWN_RAW_STATUS_FLAG",
    "WARN_READING_TIMESTAMP_MISMATCH",
    "WARN_TIMESTAMP_OUT_OF_ORDER",
    "WARN_NON_MONOTONIC_TIMESTAMPS",
    "WARN_TELEMETRY_GAP",
    "WARN_TELEMETRY_CONTINUITY_BREAK",
    "ERR_MISSING_TIMESTAMP",
    "ERR_TIMEZONE_NAIVE",
    "ERR_NON_UTC_TIMESTAMP",
    "ERR_MALFORMED_TIMESTAMP",
    "ERR_INVALID_TIMESTAMP_TYPE",
    "WARN_AMBIENT_TEMP_EXCLUDED",
    "WARN_INVALID_SIDECAR_TEMPERATURE",
    "ERR_SIDECAR_TIMESTAMP_MISMATCH",
    "ERR_AMBIGUOUS_SIDECAR_TIMESTAMP",
    "ERR_INVALID_INPUT_QUALITY",
    "ERR_INVALID_LOADING_QUALITY",
    "INFO_MISSING_TELEMETRY",
})

_SEVERITY_RANK = {
    IssueSeverity.INFO: 0,
    IssueSeverity.WARNING: 1,
    IssueSeverity.CRITICAL: 2,
}


def _quality_for_code(code: str) -> MeasurementQuality:
    if code == "ERR_CALIBRATION_EXPIRED":
        return MeasurementQuality.CALIBRATION_EXPIRED
    if code in ("ERR_SANITY_LIMIT_EXCEEDED", "ERR_POWER_FACTOR_OUT_OF_BOUNDS"):
        return MeasurementQuality.OUT_OF_RANGE
    if code in ("INFO_MISSING_TELEMETRY", "ERR_MISSING_TIMESTAMP"):
        return MeasurementQuality.MISSING
    if code.startswith("ERR_"):
        return MeasurementQuality.BAD
    return MeasurementQuality.SUSPECT


class TelemetryIntegrityDetector(AnomalyDetector):
    """M5 deterministic telemetry-integrity, deduplication, and cadence detector."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.DETERMINISTIC

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m5_cfg = cfg.m5_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m5_telemetry_integrity or m5_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M5 telemetry integrity detector is disabled in configuration.",
                ),
                issues,
            )

        pipe = input_data.pipeline_result
        events: List[AnomalyEvent] = []
        fallback_ts = pipe.time_window_start or pipe.time_window_end

        # 1. Deduplicate upstream telemetry-integrity issues (prevents Step 5 N-way inflation)
        dedup_seen = set()
        grouped: Dict[Tuple[str, str], Dict[str, object]] = {}
        for issue in pipe.issues:
            if issue.code not in _TELEMETRY_ISSUE_CODES:
                continue
            dedup_key = (
                issue.stage,
                issue.code,
                issue.field_name or "",
                issue.timestamp.isoformat() if issue.timestamp is not None else "",
                issue.message,
            )
            if dedup_key in dedup_seen:
                continue
            dedup_seen.add(dedup_key)

            g_key = (issue.code, issue.field_name or "telemetry")
            entry = grouped.get(g_key)
            if entry is None:
                entry = {
                    "code": issue.code,
                    "field_name": issue.field_name or "telemetry",
                    "severity": issue.severity,
                    "count": 0,
                    "missing_ts_count": 0,
                    "timestamps": [],
                    "sample_message": issue.message,
                }
                grouped[g_key] = entry
            entry["count"] = int(entry["count"]) + 1
            if _SEVERITY_RANK[issue.severity] > _SEVERITY_RANK[entry["severity"]]:
                entry["severity"] = issue.severity
            if issue.timestamp is None:
                entry["missing_ts_count"] = int(entry["missing_ts_count"]) + 1
            else:
                entry["timestamps"].append(issue.timestamp)

        for g_key in sorted(grouped):
            entry = grouped[g_key]
            ts_list: List[datetime] = sorted(entry["timestamps"])
            start_ts = ts_list[0] if ts_list else fallback_ts
            end_ts = ts_list[-1] if ts_list else fallback_ts
            if start_ts is None or end_ts is None:
                # Without any strict-UTC timestamp, preserve diagnostic issue without fabricating one
                issues.append(
                    ProcessingIssue(
                        stage="anomaly",
                        severity=entry["severity"],
                        code=str(entry["code"]),
                        message=(
                            f"M5 recorded {entry['count']} deduplicated issue(s) of code "
                            f"{entry['code']} with no authoritative UTC timestamp."
                        ),
                        field_name=str(entry["field_name"]),
                        timestamp=None,
                    )
                )
                continue

            ch_name = f"{entry['code']}:{entry['field_name']}"
            ev_id = compute_anomaly_event_id(
                asset_id=context.asset_id,
                detector_id=self.detector_id,
                category=AnomalyCategory.TELEMETRY_SENSOR,
                channel_name=ch_name,
                start_time=start_ts,
            )
            events.append(
                AnomalyEvent(
                    event_id=ev_id,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.TELEMETRY_SENSOR,
                    attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                    channel_name=ch_name,
                    severity=entry["severity"],
                    start_time=start_ts,
                    end_time=end_ts,
                    duration_seconds=(end_ts - start_ts).total_seconds(),
                    sample_count=int(entry["count"]),
                    continuity_break_detected=entry["code"] in (
                        "WARN_TELEMETRY_GAP",
                        "WARN_TELEMETRY_CONTINUITY_BREAK",
                    ),
                    threshold_applied={
                        "issue_code": entry["code"],
                        "missing_timestamp_count": int(entry["missing_ts_count"]),
                    },
                    quality=_quality_for_code(str(entry["code"])),
                    evidence=EvidenceClassification.CALCULATED,
                    supporting_issue_codes=[str(entry["code"])],
                    alternative_explanations=[
                        "Communication timeout, SCADA polling dropout, or metering configuration issue",
                        "Stable light-load interval may produce flatline diagnostics without sensor fault",
                    ],
                    limitations=[
                        "Data-quality observation only; does NOT assert sensor failure or transformer fault."
                    ],
                    message=(
                        f"Data-quality diagnostic {entry['code']} on '{entry['field_name']}' "
                        f"({entry['count']} deduplicated occurrence(s), "
                        f"missing_timestamps={entry['missing_ts_count']})."
                    ),
                )
            )

        # 2. Cadence, duplicate timestamp, and non-monotonic checks on record timestamps
        ef_list = pipe.electrical_features
        rl_list = pipe.record_loadings
        pi_list = pipe.phase_imbalances
        th_list = pipe.thermal_states
        n = max(len(ef_list), len(rl_list), len(pi_list), len(th_list))
        rec_ts_list: List[datetime] = []
        missing_rec_ts = 0
        for idx in range(n):
            ov_ts = (
                input_data.record_timestamps[idx]
                if (input_data.record_timestamps is not None and idx < len(input_data.record_timestamps))
                else None
            )
            ts = extract_record_timestamp(
                ef_list[idx] if idx < len(ef_list) else None,
                rl_list[idx] if idx < len(rl_list) else None,
                pi_list[idx] if idx < len(pi_list) else None,
                th_list[idx] if idx < len(th_list) else None,
                ov_ts,
            )
            if ts is None:
                missing_rec_ts += 1
            else:
                rec_ts_list.append(ts)

        nominal = context.nominal_interval_seconds
        max_gap = context.max_gap_seconds
        dup_ts: List[datetime] = []
        non_mono_ts: List[datetime] = []
        gap_pairs: List[Tuple[datetime, datetime, float]] = []

        for idx in range(1, len(rec_ts_list)):
            prev_t = rec_ts_list[idx - 1]
            curr_t = rec_ts_list[idx]
            dt = (curr_t - prev_t).total_seconds()
            if dt == 0.0:
                dup_ts.append(curr_t)
            elif dt < 0.0:
                non_mono_ts.append(curr_t)
            elif max_gap is not None and dt > max_gap:
                gap_pairs.append((prev_t, curr_t, dt))

        if m5_cfg.flag_duplicate_timestamps and dup_ts:
            events.append(
                AnomalyEvent(
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.TELEMETRY_SENSOR,
                    attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                    channel_name="cadence:duplicate_timestamp",
                    severity=IssueSeverity.WARNING,
                    start_time=min(dup_ts),
                    end_time=max(dup_ts),
                    duration_seconds=(max(dup_ts) - min(dup_ts)).total_seconds(),
                    sample_count=len(dup_ts),
                    continuity_break_detected=True,
                    quality=MeasurementQuality.SUSPECT,
                    evidence=EvidenceClassification.CALCULATED,
                    supporting_issue_codes=["CADENCE_DUPLICATE_TIMESTAMP"],
                    alternative_explanations=["Retransmitted telemetry packet or clock sync replay"],
                    limitations=["Data-quality observation only."],
                    message=f"Detected {len(dup_ts)} duplicate record timestamp(s) for asset '{context.asset_id}'.",
                )
            )

        if m5_cfg.flag_non_monotonic and non_mono_ts:
            events.append(
                AnomalyEvent(
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.TELEMETRY_SENSOR,
                    attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                    channel_name="cadence:non_monotonic_timestamp",
                    severity=IssueSeverity.WARNING,
                    start_time=min(non_mono_ts),
                    end_time=max(non_mono_ts),
                    duration_seconds=(max(non_mono_ts) - min(non_mono_ts)).total_seconds(),
                    sample_count=len(non_mono_ts),
                    continuity_break_detected=True,
                    quality=MeasurementQuality.SUSPECT,
                    evidence=EvidenceClassification.CALCULATED,
                    supporting_issue_codes=["WARN_NON_MONOTONIC_TIMESTAMPS"],
                    alternative_explanations=["Out-of-order ingestion buffer or clock drift"],
                    limitations=["Data-quality observation only."],
                    message=f"Detected {len(non_mono_ts)} non-monotonic timestamp jump(s) for asset '{context.asset_id}'.",
                )
            )

        if m5_cfg.flag_irregular_intervals and nominal is not None and gap_pairs:
            first_gap_start = gap_pairs[0][0]
            last_gap_end = gap_pairs[-1][1]
            max_observed_gap = max(g[2] for g in gap_pairs)
            events.append(
                AnomalyEvent(
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.TELEMETRY_SENSOR,
                    attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                    channel_name="cadence:irregular_interval",
                    severity=IssueSeverity.WARNING,
                    start_time=first_gap_start,
                    end_time=last_gap_end,
                    duration_seconds=sum(g[2] for g in gap_pairs),
                    sample_count=len(gap_pairs),
                    continuity_break_detected=True,
                    peak_score=build_ratio_score(
                        max_observed_gap / max_gap,
                        "GAP_TO_MAX_ALLOWED_RATIO",
                        last_gap_end,
                        EvidenceClassification.CALCULATED,
                        MeasurementQuality.SUSPECT,
                        extra_metadata={
                            "max_gap_observed_seconds": max_observed_gap,
                            "nominal_interval_seconds": nominal,
                            "max_gap_allowed_seconds": max_gap,
                        },
                    ),
                    threshold_applied={
                        "nominal_interval_seconds": nominal,
                        "gap_multiplier": cfg.gap_multiplier,
                        "max_gap_seconds": max_gap,
                    },
                    quality=MeasurementQuality.MISSING,
                    evidence=EvidenceClassification.CALCULATED,
                    supporting_issue_codes=["WARN_TELEMETRY_GAP"],
                    alternative_explanations=["Planned outage, network interruption, or meter buffer drop"],
                    limitations=["Data-quality observation only; no missing samples interpolated."],
                    message=(
                        f"Detected {len(gap_pairs)} irregular sampling gap(s) exceeding "
                        f"{max_gap:.1f}s (max observed={max_observed_gap:.1f}s)."
                    ),
                )
            )

        # Completeness check strictly when nominal_interval_seconds is legitimately supplied
        if (
            m5_cfg.min_completeness_ratio is not None
            and nominal is not None
            and len(rec_ts_list) >= 2
        ):
            span = (max(rec_ts_list) - min(rec_ts_list)).total_seconds()
            expected_count = int(span // nominal) + 1 if span >= 0 else 1
            actual_unique = len(set(rec_ts_list))
            completeness = min(1.0, actual_unique / max(1, expected_count))
            if completeness < m5_cfg.min_completeness_ratio:
                start_t = min(rec_ts_list)
                end_t = max(rec_ts_list)
                events.append(
                    AnomalyEvent(
                        asset_id=context.asset_id,
                        detector_id=self.detector_id,
                        method_type=self.method_type,
                        category=AnomalyCategory.TELEMETRY_SENSOR,
                        attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                        channel_name="cadence:completeness",
                        severity=IssueSeverity.WARNING,
                        start_time=start_t,
                        end_time=end_t,
                        duration_seconds=span,
                        sample_count=actual_unique,
                        continuity_break_detected=True,
                        peak_score=build_ratio_score(
                            completeness,
                            "WINDOW_COMPLETENESS_RATIO",
                            end_t,
                            EvidenceClassification.CALCULATED,
                            MeasurementQuality.SUSPECT,
                            extra_metadata={"expected_samples": expected_count, "actual_unique_samples": actual_unique},
                        ),
                        threshold_applied={
                            "min_completeness_ratio": m5_cfg.min_completeness_ratio,
                            "nominal_interval_seconds": nominal,
                        },
                        quality=MeasurementQuality.MISSING,
                        evidence=EvidenceClassification.CALCULATED,
                        supporting_issue_codes=["CADENCE_LOW_COMPLETENESS"],
                        alternative_explanations=["Partial batch window or communication outages"],
                        limitations=["Data-quality observation only."],
                        message=(
                            f"Window completeness {completeness:.3f} below configured minimum "
                            f"{m5_cfg.min_completeness_ratio:.3f} ({actual_unique}/{expected_count} expected samples)."
                        ),
                    )
                )

        events = sort_events_deterministically(events)
        evaluated = len(rec_ts_list) + len(dedup_seen)
        if nominal is None and m5_cfg.flag_irregular_intervals:
            status = EvaluationStatus.PARTIAL if evaluated > 0 else EvaluationStatus.INSUFFICIENT_EVIDENCE
            reason = "nominal_interval_seconds unavailable; cadence gap checks skipped without inferring interval."
        elif evaluated == 0:
            status = EvaluationStatus.INSUFFICIENT_EVIDENCE
            reason = "No telemetry records or diagnostic issues available for M5 screening."
        else:
            status = EvaluationStatus.EVALUATED
            reason = None

        return (
            events,
            AnomalyDetectorStatus(
                detector_id=self.detector_id,
                method_type=self.method_type,
                status=status,
                evaluated_samples=evaluated,
                excluded_unusable_samples=missing_rec_ts,
                event_count=len(events),
                reason=reason,
            ),
            issues,
        )
