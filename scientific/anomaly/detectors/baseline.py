"""
GridPulse — M6: Robust Statistical Baseline Deviation Detector
Computes modified z-score using caller-supplied historical Median and MAD:
    modified_z = 0.67448975 * (observed_value - median) / MAD

Safety rules:
- Never silently creates a baseline.
- Never uses legacy AnomalyBaselineSpec defaults as universal thresholds.
- Strictly enforces matching asset_id, unit compatibility, and min_baseline_samples.
- Excludes SUSPECT and unusable observations by default (GOOD-only).
- When MAD == 0 and no explicit mad_floor is configured, suppresses with explicit
  insufficient-variance diagnostic (never divides by zero or fabricates a score).
- Stores scores strictly with unit='ratio' and score_method metadata.
- Output evidence is strictly INFERRED.
"""

from typing import List, Tuple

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
    extract_channel_series,
    is_usable_for_baseline_or_drift,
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
from scientific.contracts.measurement import Measurement, is_finite_real

DETECTOR_ID = "M6_BASELINE_MAD"
_MAD_CONSISTENCY_CONSTANT = 0.67448975


def _category_for_feature(name: str) -> AnomalyCategory:
    if name in ("loading_ratio_pu", "loading_percent"):
        return AnomalyCategory.LOADING
    if name in ("i_a_rms", "i_b_rms", "i_c_rms", "i_avg_rms", "vuf", "pvur", "cuf", "cmur", "neutral_current_a"):
        return AnomalyCategory.PHASE_IMBALANCE
    if "temp" in name or "oil" in name or "hot_spot" in name:
        return AnomalyCategory.THERMAL
    return AnomalyCategory.VOLTAGE_ELECTRICAL


class RobustBaselineDetector(AnomalyDetector):
    """M6 robust median/MAD modified z-score baseline deviation detector."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.STATISTICAL

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m6_cfg = cfg.m6_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m6_baseline or m6_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M6 baseline detector is disabled in configuration.",
                ),
                issues,
            )

        baseline = input_data.baseline_spec
        if baseline is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_MISSING_BASELINE,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="No AnomalyBaselineSpec supplied; baselines are never silently fabricated.",
                ),
                issues,
            )

        events: List[AnomalyEvent] = []
        evaluated = 0
        excluded = 0
        suppressed = 0
        pipe = input_data.pipeline_result
        insufficient_reasons: List[str] = []

        for feat_name in sorted(m6_cfg.feature_thresholds_mad_z):
            threshold_z = m6_cfg.feature_thresholds_mad_z[feat_name]
            stats = baseline.feature_stats.get(feat_name)
            if stats is None:
                suppressed += 1
                insufficient_reasons.append(f"missing baseline stats for '{feat_name}'")
                continue
            if stats.sample_count < m6_cfg.min_baseline_samples:
                suppressed += 1
                insufficient_reasons.append(
                    f"baseline sample_count={stats.sample_count} < min={m6_cfg.min_baseline_samples} for '{feat_name}'"
                )
                continue

            mad = stats.mad
            if mad == 0.0:
                floor = m6_cfg.mad_floor_by_feature.get(feat_name)
                if floor is None:
                    suppressed += 1
                    insufficient_reasons.append(
                        f"insufficient baseline variance (MAD == 0 and no explicit mad_floor) for '{feat_name}'"
                    )
                    issues.append(
                        ProcessingIssue(
                            stage="anomaly",
                            severity=IssueSeverity.INFO,
                            code="INFO_INSUFFICIENT_BASELINE_VARIANCE",
                            message=(
                                f"M6 skipped '{feat_name}': historical baseline MAD is 0.0 and no "
                                f"explicit mad_floor_by_feature entry was configured."
                            ),
                            field_name=feat_name,
                            timestamp=None,
                        )
                    )
                    continue
                eff_mad = float(floor)
                mad_source = "EXPLICIT_MAD_FLOOR"
            else:
                eff_mad = float(mad)
                mad_source = "BASELINE_MAD"

            series = extract_channel_series(pipe, feat_name, input_data.record_timestamps)
            obs_list: List[PointObservation] = []

            for _, meas in series:
                # Strict GOOD-only gate (SUSPECT always excluded from statistical baseline scoring)
                if not is_usable_for_baseline_or_drift(meas):
                    excluded += 1
                    continue
                if meas.unit != stats.unit:
                    excluded += 1
                    issues.append(
                        ProcessingIssue(
                            stage="anomaly",
                            severity=IssueSeverity.WARNING,
                            code="WARN_ANOMALY_UNIT_MISMATCH",
                            message=(
                                f"M6 skipped '{feat_name}' at {meas.timestamp.isoformat()}: "
                                f"observed unit {meas.unit!r} != baseline unit {stats.unit!r}."
                            ),
                            field_name=feat_name,
                            timestamp=meas.timestamp,
                        )
                    )
                    continue

                mod_z = _MAD_CONSISTENCY_CONSTANT * (meas.value - stats.median) / eff_mad
                if not is_finite_real(mod_z):
                    excluded += 1
                    continue

                evaluated += 1
                violated = abs(mod_z) > threshold_z
                score_m = build_ratio_score(
                    abs(mod_z),
                    "MODIFIED_MAD_Z",
                    meas.timestamp,
                    EvidenceClassification.INFERRED,
                    MeasurementQuality.GOOD,
                    extra_metadata={
                        "signed_modified_z": mod_z,
                        "median": stats.median,
                        "mad": stats.mad,
                        "effective_mad": eff_mad,
                        "mad_source": mad_source,
                        "baseline_id": baseline.baseline_id,
                        "baseline_sample_count": stats.sample_count,
                    },
                )
                ref_m = Measurement(
                    value=float(stats.median),
                    unit=stats.unit,
                    evidence=EvidenceClassification.INFERRED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=meas.timestamp,
                    metadata={"baseline_id": baseline.baseline_id},
                )
                obs_list.append(
                    PointObservation(
                        timestamp=meas.timestamp,
                        is_anomalous=violated,
                        quality=MeasurementQuality.GOOD,
                        evidence=EvidenceClassification.INFERRED,
                        severity=IssueSeverity.WARNING,
                        observed=meas,
                        reference=ref_m,
                        score=score_m,
                        supporting_issue_codes=["BASELINE_MAD_Z_EXCEEDED"] if violated else [],
                    )
                )

            events.extend(
                group_contiguous_observations(
                    observations=obs_list,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=_category_for_feature(feat_name),
                    attribution=AnomalyAttribution.BEHAVIORAL_DEVIATION,
                    channel_name=feat_name,
                    threshold_applied={
                        "threshold_mad_z": threshold_z,
                        "baseline_id": baseline.baseline_id,
                        "baseline_sample_count": stats.sample_count,
                        "mad_source": mad_source,
                        "provenance": cfg.threshold_provenance,
                    },
                    max_gap_seconds=context.max_gap_seconds,
                    min_consecutive_samples=m6_cfg.min_consecutive_samples,
                    merge_gap_seconds=cfg.merge_gap_seconds,
                    cooldown_seconds=cfg.cooldown_seconds,
                    is_statistical=True,
                    alternative_explanations=[
                        "Seasonal demand shift, holiday schedule, or feeder load transfer",
                        "Outdated baseline window requiring re-characterization",
                    ],
                    limitations=[
                        "Statistical INFERRED deviation relative to caller-supplied baseline; not a confirmed fault.",
                        "Zero site-local time-of-day bucketing applied (strict UTC only).",
                    ],
                    summary_message_prefix="Observed statistical baseline deviation",
                )
            )

        events = sort_events_deterministically(events)
        if evaluated == 0:
            status = EvaluationStatus.INSUFFICIENT_EVIDENCE
            reason = "; ".join(insufficient_reasons) if insufficient_reasons else "No GOOD-quality samples matched baseline features."
        elif insufficient_reasons:
            status = EvaluationStatus.PARTIAL
            reason = "; ".join(insufficient_reasons)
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
                excluded_unusable_samples=excluded,
                suppressed_samples=suppressed,
                event_count=len(events),
                reason=reason,
            ),
            issues,
        )
