"""
GridPulse — M2: Rate-of-Change and Spike Detector
Deterministic step-jump and dX/dt screening across consecutive strictly-UTC,
continuous, valid observations. Zero interpolation across missing samples or gaps.
"""

from typing import List, Optional, Tuple

from scientific.anomaly.contracts import (
    AnomalyCategory,
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
)
from scientific.anomaly.detectors.base import AnomalyDetector, DetectionContext
from scientific.anomaly.grouping import (
    PointObservation,
    group_contiguous_observations,
    sort_events_deterministically,
)
from scientific.anomaly.quality import (
    build_ratio_score,
    derive_event_evidence,
    extract_channel_series,
    is_usable_for_monitoring,
)
from scientific.contracts.enums import (
    AnomalyAttribution,
    DetectorMethodType,
    EvaluationStatus,
    IssueSeverity,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import is_finite_real

DETECTOR_ID = "M2_RATE_OF_CHANGE"


def _channel_category(channel_name: str) -> AnomalyCategory:
    if channel_name in ("loading_ratio_pu", "loading_percent"):
        return AnomalyCategory.LOADING
    if channel_name in ("i_a_rms", "i_b_rms", "i_c_rms", "i_avg_rms", "vuf", "pvur", "cuf", "cmur", "neutral_current_a"):
        return AnomalyCategory.PHASE_IMBALANCE
    if channel_name in ("ambient_temp_c", "top_oil_temp_c", "hot_spot_temp_c", "top_oil_rise_k", "hot_spot_rise_k"):
        return AnomalyCategory.THERMAL
    return AnomalyCategory.VOLTAGE_ELECTRICAL


class RateOfChangeDetector(AnomalyDetector):
    """M2 deterministic rate-of-change and spike-and-return detector."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.DETERMINISTIC

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m2_cfg = cfg.m2_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m2_rate_of_change or m2_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M2 rate-of-change detector is disabled in configuration.",
                ),
                issues,
            )

        events: List[AnomalyEvent] = []
        evaluated = 0
        excluded = 0
        suppressed = 0
        pipe = input_data.pipeline_result

        for channel_name in sorted(m2_cfg.channel_limits):
            rule = m2_cfg.channel_limits[channel_name]
            series = extract_channel_series(pipe, channel_name, input_data.record_timestamps)
            obs_list: List[PointObservation] = []
            prev_ts = None
            prev_meas = None

            for idx, (ts, meas) in enumerate(series):
                if not is_usable_for_monitoring(
                    meas, include_suspect=context.include_suspect_in_monitoring
                ):
                    excluded += 1
                    prev_ts = None
                    prev_meas = None
                    continue

                if meas.unit != rule.unit:
                    excluded += 1
                    issues.append(
                        ProcessingIssue(
                            stage="anomaly",
                            severity=IssueSeverity.WARNING,
                            code="WARN_ANOMALY_UNIT_MISMATCH",
                            message=(
                                f"M2 skipped '{channel_name}' at {meas.timestamp.isoformat()}: "
                                f"unit {meas.unit!r} != configured rule unit {rule.unit!r}."
                            ),
                            field_name=channel_name,
                            timestamp=meas.timestamp,
                        )
                    )
                    prev_ts = None
                    prev_meas = None
                    continue

                if prev_meas is None or prev_ts is None:
                    prev_ts = meas.timestamp
                    prev_meas = meas
                    continue

                dt = (meas.timestamp - prev_ts).total_seconds()
                if dt <= 0.0 or not is_finite_real(dt):
                    suppressed += 1
                    prev_ts = meas.timestamp
                    prev_meas = meas
                    continue
                if context.max_gap_seconds is not None and dt > context.max_gap_seconds:
                    suppressed += 1
                    prev_ts = meas.timestamp
                    prev_meas = meas
                    continue

                evaluated += 1
                delta = meas.value - prev_meas.value
                abs_delta = abs(delta)
                abs_rate = abs_delta / dt

                step_viol = rule.max_step_abs is not None and abs_delta > rule.max_step_abs
                rate_viol = rule.max_rate_per_second is not None and abs_rate > rule.max_rate_per_second
                violated = step_viol or rate_viol

                # Classify spike-and-return vs persistent step change deterministically
                is_spike = False
                if violated and rule.spike_return_window_samples is not None:
                    upper = min(len(series), idx + 1 + rule.spike_return_window_samples)
                    for j in range(idx + 1, upper):
                        _, fut_m = series[j]
                        if not is_usable_for_monitoring(
                            fut_m, include_suspect=context.include_suspect_in_monitoring
                        ) or fut_m.unit != rule.unit:
                            break
                        ret_delta = abs(fut_m.value - prev_meas.value)
                        if rule.max_step_abs is not None and ret_delta <= rule.max_step_abs:
                            is_spike = True
                            break
                        if rule.max_step_abs is None and rule.max_rate_per_second is not None:
                            fut_dt = (fut_m.timestamp - prev_meas.timestamp).total_seconds()
                            if fut_dt > 0 and (ret_delta / fut_dt) <= rule.max_rate_per_second:
                                is_spike = True
                                break

                score_ratio: Optional[float] = None
                if step_viol and rule.max_step_abs and rule.max_step_abs > 0:
                    score_ratio = abs_delta / rule.max_step_abs
                if rate_viol and rule.max_rate_per_second and rule.max_rate_per_second > 0:
                    rr = abs_rate / rule.max_rate_per_second
                    score_ratio = rr if (score_ratio is None or rr > score_ratio) else score_ratio

                ev_class = derive_event_evidence([prev_meas.evidence, meas.evidence])
                score_meas = (
                    build_ratio_score(
                        score_ratio,
                        "RATE_OR_STEP_TO_THRESHOLD_RATIO",
                        meas.timestamp,
                        ev_class,
                        meas.quality,
                        extra_metadata={
                            "delta": delta,
                            "dt_seconds": dt,
                            "rate_per_second": abs_rate,
                            "classification": "SPIKE" if is_spike else "STEP_CHANGE",
                        },
                    )
                    if score_ratio is not None
                    else None
                )
                code = "RATE_SPIKE_DETECTED" if is_spike else "RATE_OF_CHANGE_EXCEEDED"
                obs_list.append(
                    PointObservation(
                        timestamp=meas.timestamp,
                        is_anomalous=violated,
                        quality=meas.quality,
                        evidence=ev_class,
                        severity=IssueSeverity.WARNING,
                        observed=meas,
                        reference=prev_meas,
                        score=score_meas,
                        supporting_issue_codes=[code] if violated else [],
                    )
                )
                prev_ts = meas.timestamp
                prev_meas = meas

            events.extend(
                group_contiguous_observations(
                    observations=obs_list,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=_channel_category(channel_name),
                    attribution=AnomalyAttribution.BEHAVIORAL_DEVIATION,
                    channel_name=channel_name,
                    threshold_applied={
                        "unit": rule.unit,
                        "max_step_abs": rule.max_step_abs,
                        "max_rate_per_second": rule.max_rate_per_second,
                        "spike_return_window_samples": rule.spike_return_window_samples,
                        "provenance": cfg.threshold_provenance,
                    },
                    max_gap_seconds=context.max_gap_seconds,
                    merge_gap_seconds=cfg.merge_gap_seconds,
                    cooldown_seconds=cfg.cooldown_seconds,
                    alternative_explanations=[
                        "Planned feeder switching, load transfer, or cold-load pickup",
                        "Tap-changer step operation or capacitor bank switching",
                        "Transient meter communication glitch",
                    ],
                    limitations=[
                        "Rate-of-change threshold is caller-configured, not a universal transformer limit.",
                        "Zero interpolation is performed across telemetry gaps.",
                    ],
                    summary_message_prefix="Observed sudden change",
                )
            )

        events = sort_events_deterministically(events)
        status = EvaluationStatus.EVALUATED if evaluated > 0 else EvaluationStatus.INSUFFICIENT_EVIDENCE
        reason = None if evaluated > 0 else "Insufficient continuous valid sample pairs for M2 rate-of-change checks."
        return (
            events,
            AnomalyDetectorStatus(
                detector_id=self.detector_id,
                method_type=self.method_type,
                status=status,
                evaluated_samples=evaluated,
                excluded_unusable_samples=excluded,
                suppressed_samples=suppressed,
                event_count=len(events),
                reason=reason,
            ),
            issues,
        )
