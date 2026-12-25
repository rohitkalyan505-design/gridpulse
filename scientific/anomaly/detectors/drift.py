"""
GridPulse — M7: Temporal Drift Detector
Implements deterministic, explainable drift screening using:
- Bounded Theil–Sen slope (deterministically strided to <= max_pairwise_samples,
  default 500, preventing unbounded O(N^2) runtime).
- Mann–Kendall monotonic trend test (tie-adjusted variance, normal erfc p-value).
- Two-sided Page–Hinkley sequential mean-shift test (reset cleanly across
  continuity breaks).

Safety rules:
- Excludes SUSPECT and unusable observations (GOOD-only).
- Requires explicit thresholds, min_drift_samples, and min_elapsed_hours.
- Emits DRIFT_OBSERVATION events with evidence=INFERRED and unit='ratio' scores.
- Never claims confirmed equipment degradation or failure.
"""

from collections import Counter
from datetime import datetime
import math
from typing import List, Optional, Tuple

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
from scientific.contracts.measurement import (
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)

DETECTOR_ID = "M7_DRIFT"


def _deterministic_stride(
    points: List[Tuple[datetime, float]],
    max_points: int,
) -> Tuple[List[Tuple[datetime, float]], bool]:
    """Deterministically downsamples points preserving first and last timestamps."""
    n = len(points)
    if n <= max_points:
        return points, False
    if max_points <= 2:
        return [points[0], points[-1]], True
    step = (n - 1) / float(max_points - 1)
    indices = [int(round(i * step)) for i in range(max_points)]
    indices[0] = 0
    indices[-1] = n - 1
    unique_idx = sorted(set(indices))
    return [points[i] for i in unique_idx], True


def _median(values: List[float]) -> float:
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return 0.5 * (s[mid - 1] + s[mid])


def compute_theil_sen_and_mann_kendall(
    points: List[Tuple[datetime, float]],
    max_pairwise_samples: int = 500,
) -> Optional[dict]:
    """
    Computes bounded Theil–Sen slope (units/day) and tie-adjusted Mann–Kendall
    monotonic trend statistics over strictly increasing UTC timestamps.

    Timestamp consistency policy (F-A3):
    - Drops entries with missing/non-UTC timestamps or non-finite/bool values.
    - Sorts deterministically by UTC timestamp so input order never affects results.
    - Rejects series containing duplicate UTC timestamps (returns None) so zero-time
      pairs can never inconsistently enter Mann–Kendall S/tau while excluded from slopes.
    - Returns None if fewer than 3 strictly-increasing valid points remain.
    """
    clean_pts: List[Tuple[datetime, float]] = []
    for item in points:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        ts, val = item
        if ts is None or not is_finite_real(val):
            continue
        try:
            _validate_strict_utc_timestamp(ts, "drift.timestamp")
        except ValueError:
            continue
        clean_pts.append((ts, float(val)))

    if len(clean_pts) < 3:
        return None

    # Order-independent canonical sort
    clean_pts.sort(key=lambda p: (p[0], p[1]))

    # Reject duplicate UTC timestamps explicitly (consistent policy across Theil-Sen & MK)
    for idx in range(1, len(clean_pts)):
        if clean_pts[idx][0] == clean_pts[idx - 1][0]:
            return None

    sampled, was_strided = _deterministic_stride(clean_pts, max_pairwise_samples)
    n = len(sampled)
    if n < 3:
        return None

    t0 = sampled[0][0]
    days = [(p[0] - t0).total_seconds() / 86400.0 for p in sampled]
    vals = [p[1] for p in sampled]

    slopes: List[float] = []
    s_stat = 0
    for i in range(n - 1):
        di = days[i]
        vi = vals[i]
        for j in range(i + 1, n):
            dt_days = days[j] - di
            if dt_days <= 0.0:
                # Defensive guard (already ruled out by uniqueness check above)
                return None
            diff_v = vals[j] - vi
            if diff_v > 0.0:
                s_stat += 1
            elif diff_v < 0.0:
                s_stat -= 1
            slope = diff_v / dt_days
            if math.isfinite(slope):
                slopes.append(slope)

    if not slopes:
        return None

    tie_counts = Counter(vals)
    tie_term = sum(c * (c - 1) * (2 * c + 5) for c in tie_counts.values() if c > 1)
    var_s = (n * (n - 1) * (2 * n + 5) - tie_term) / 18.0
    total_pairs = n * (n - 1) // 2
    tau = s_stat / float(total_pairs) if total_pairs > 0 else 0.0

    if var_s > 0.0:
        if s_stat > 0:
            z_mk = (s_stat - 1.0) / math.sqrt(var_s)
        elif s_stat < 0:
            z_mk = (s_stat + 1.0) / math.sqrt(var_s)
        else:
            z_mk = 0.0
        p_val = math.erfc(abs(z_mk) / math.sqrt(2.0))
    else:
        z_mk = 0.0
        p_val = 1.0

    return {
        "slope_per_day": _median(slopes),
        "mann_kendall_s": s_stat,
        "mann_kendall_tau": tau,
        "mann_kendall_z": z_mk,
        "mann_kendall_p_value": p_val,
        "original_count": len(clean_pts),
        "sampled_count": n,
        "strided": was_strided,
        "pair_count": len(slopes),
        "total_pairs": total_pairs,
    }


def detect_page_hinkley_shifts(
    points: List[Tuple[datetime, float]],
    *,
    delta: float,
    lam: float,
    max_gap_seconds: Optional[float],
) -> List[Tuple[datetime, float, str, int]]:
    """
    Two-sided sequential Page–Hinkley change detector.
    Resets running mean and cumulative sums across continuity breaks.
    Returns list of (timestamp, statistic, direction, segment_count).
    """
    detections: List[Tuple[datetime, float, str, int]] = []
    if len(points) < 2:
        return detections

    seg_count = 0
    mean = 0.0
    u_sum = 0.0
    u_min = 0.0
    d_sum = 0.0
    d_min = 0.0
    prev_ts: Optional[datetime] = None

    for ts, val in points:
        if prev_ts is not None:
            dt = (ts - prev_ts).total_seconds()
            if dt <= 0.0 or (max_gap_seconds is not None and dt > max_gap_seconds):
                seg_count = 0
                mean = 0.0
                u_sum = 0.0
                u_min = 0.0
                d_sum = 0.0
                d_min = 0.0

        prev_ts = ts
        seg_count += 1
        mean += (val - mean) / float(seg_count)
        if seg_count == 1:
            continue

        u_sum += val - mean - delta
        if u_sum < u_min:
            u_min = u_sum
        up_stat = u_sum - u_min

        d_sum += mean - val - delta
        if d_sum < d_min:
            d_min = d_sum
        dn_stat = d_sum - d_min

        if up_stat > lam:
            detections.append((ts, up_stat, "UPWARD_SHIFT", seg_count))
            seg_count = 0
            mean = 0.0
            u_sum = 0.0
            u_min = 0.0
            d_sum = 0.0
            d_min = 0.0
        elif dn_stat > lam:
            detections.append((ts, dn_stat, "DOWNWARD_SHIFT", seg_count))
            seg_count = 0
            mean = 0.0
            u_sum = 0.0
            u_min = 0.0
            d_sum = 0.0
            d_min = 0.0

    return detections


class DriftDetector(AnomalyDetector):
    """M7 deterministic temporal drift and change-point detector."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.STATISTICAL

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m7_cfg = cfg.m7_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m7_drift or m7_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M7 drift detector is disabled in configuration.",
                ),
                issues,
            )

        pipe = input_data.pipeline_result
        channels = sorted(set(m7_cfg.slope_thresholds_per_day) | set(m7_cfg.page_hinkley_lambda))
        events: List[AnomalyEvent] = []
        evaluated = 0
        excluded = 0
        suppressed = 0
        reasons: List[str] = []

        for ch in channels:
            series = extract_channel_series(pipe, ch, input_data.record_timestamps)
            valid_pts: List[Tuple[datetime, float]] = []
            unit: Optional[str] = None
            unit_mismatch = False

            for _, meas in series:
                # Strict GOOD-only gate (SUSPECT always excluded from drift)
                if not is_usable_for_baseline_or_drift(meas):
                    excluded += 1
                    continue
                if unit is None:
                    unit = meas.unit
                elif meas.unit != unit:
                    excluded += 1
                    unit_mismatch = True
                    continue
                if is_finite_real(meas.value):
                    valid_pts.append((meas.timestamp, float(meas.value)))

            if unit_mismatch:
                issues.append(
                    ProcessingIssue(
                        stage="anomaly",
                        severity=IssueSeverity.WARNING,
                        code="WARN_ANOMALY_UNIT_MISMATCH",
                        message=f"M7 excluded mixed-unit observations for '{ch}' (expected {unit!r}).",
                        field_name=ch,
                        timestamp=None,
                    )
                )

            if len(valid_pts) < m7_cfg.min_drift_samples:
                suppressed += len(valid_pts)
                reasons.append(f"'{ch}': {len(valid_pts)} samples < min={m7_cfg.min_drift_samples}")
                continue

            # Canonical chronological order before elapsed-time and trend/shift checks
            valid_pts.sort(key=lambda p: (p[0], p[1]))
            elapsed_hours = (valid_pts[-1][0] - valid_pts[0][0]).total_seconds() / 3600.0
            if elapsed_hours < m7_cfg.min_elapsed_hours:
                suppressed += len(valid_pts)
                reasons.append(f"'{ch}': elapsed {elapsed_hours:.2f}h < min={m7_cfg.min_elapsed_hours:.2f}h")
                continue

            evaluated += len(valid_pts)
            start_t = valid_pts[0][0]
            end_t = valid_pts[-1][0]

            # 1. Bounded Theil–Sen + Mann–Kendall monotonic trend
            slope_thresh = m7_cfg.slope_thresholds_per_day.get(ch)
            if slope_thresh is not None:
                has_dup_ts = any(
                    valid_pts[idx][0] == valid_pts[idx - 1][0]
                    for idx in range(1, len(valid_pts))
                )
                if has_dup_ts:
                    reasons.append(f"'{ch}': duplicate timestamps rejected for Theil-Sen/Mann-Kendall")
                    issues.append(
                        ProcessingIssue(
                            stage="anomaly",
                            severity=IssueSeverity.WARNING,
                            code="WARN_DUPLICATE_DRIFT_TIMESTAMPS",
                            message=(
                                f"M7 skipped Theil-Sen/Mann-Kendall on '{ch}' due to duplicate UTC "
                                f"timestamps (zero-time pairs cannot be evaluated consistently)."
                            ),
                            field_name=ch,
                            timestamp=None,
                        )
                    )
                    stats = None
                else:
                    stats = compute_theil_sen_and_mann_kendall(valid_pts, m7_cfg.max_pairwise_samples)
                if stats is not None:
                    abs_slope = abs(stats["slope_per_day"])
                    sig_ok = (
                        m7_cfg.significance_alpha is None
                        or stats["mann_kendall_p_value"] < m7_cfg.significance_alpha
                    )
                    if abs_slope > slope_thresh and sig_ok:
                        ev_id = compute_anomaly_event_id(
                            asset_id=context.asset_id,
                            detector_id=self.detector_id,
                            category=AnomalyCategory.TEMPORAL_DRIFT,
                            channel_name=f"{ch}:trend",
                            start_time=start_t,
                        )
                        events.append(
                            AnomalyEvent(
                                event_id=ev_id,
                                asset_id=context.asset_id,
                                detector_id=self.detector_id,
                                method_type=self.method_type,
                                category=AnomalyCategory.TEMPORAL_DRIFT,
                                attribution=AnomalyAttribution.DRIFT_OBSERVATION,
                                channel_name=f"{ch}:trend",
                                severity=IssueSeverity.WARNING,
                                start_time=start_t,
                                end_time=end_t,
                                duration_seconds=(end_t - start_t).total_seconds(),
                                sample_count=stats["sampled_count"],
                                continuity_break_detected=False,
                                peak_score=build_ratio_score(
                                    abs_slope / slope_thresh,
                                    "THEIL_SEN_MANN_KENDALL",
                                    end_t,
                                    EvidenceClassification.INFERRED,
                                    MeasurementQuality.GOOD,
                                    extra_metadata=stats,
                                ),
                                observed_peak=Measurement(
                                    value=stats["slope_per_day"],
                                    unit=f"{unit or 'ratio'}/day",
                                    evidence=EvidenceClassification.INFERRED,
                                    quality=MeasurementQuality.GOOD,
                                    timestamp=end_t,
                                    metadata={
                                        "source_unit": unit or "ratio",
                                        "rate_unit": f"{unit or 'ratio'}/day",
                                        "fallback_unit_used": unit is None,
                                    },
                                ),
                                threshold_applied={
                                    "slope_threshold_per_day": slope_thresh,
                                    "significance_alpha": m7_cfg.significance_alpha,
                                    "max_pairwise_samples": m7_cfg.max_pairwise_samples,
                                    "provenance": cfg.threshold_provenance,
                                },
                                quality=MeasurementQuality.GOOD,
                                evidence=EvidenceClassification.INFERRED,
                                supporting_issue_codes=["DRIFT_MONOTONIC_TREND"],
                                alternative_explanations=[
                                    "Seasonal ambient temperature or load-growth trend",
                                    "Gradual sensor calibration drift",
                                ],
                                limitations=[
                                    "Statistical INFERRED trend only; does NOT confirm equipment degradation or failure.",
                                    f"Theil-Sen bounded to <= {m7_cfg.max_pairwise_samples} points (strided={stats['strided']}).",
                                ],
                                message=(
                                    f"Observed monotonic drift trend on '{ch}' "
                                    f"(slope={stats['slope_per_day']:.4g}/day, "
                                    f"MK p={stats['mann_kendall_p_value']:.4g}, "
                                    f"n={stats['sampled_count']}/{stats['original_count']})."
                                ),
                            )
                        )

            # 2. Sequential two-sided Page–Hinkley change detection (resets across gaps)
            lam = m7_cfg.page_hinkley_lambda.get(ch)
            if lam is not None:
                delta = m7_cfg.page_hinkley_delta.get(ch, 0.0)
                shifts = detect_page_hinkley_shifts(
                    valid_pts,
                    delta=delta,
                    lam=lam,
                    max_gap_seconds=context.max_gap_seconds,
                )
                for sh_ts, sh_stat, sh_dir, sh_n in shifts:
                    ev_id = compute_anomaly_event_id(
                        asset_id=context.asset_id,
                        detector_id=self.detector_id,
                        category=AnomalyCategory.TEMPORAL_DRIFT,
                        channel_name=f"{ch}:shift",
                        start_time=sh_ts,
                    )
                    events.append(
                        AnomalyEvent(
                            event_id=ev_id,
                            asset_id=context.asset_id,
                            detector_id=self.detector_id,
                            method_type=self.method_type,
                            category=AnomalyCategory.TEMPORAL_DRIFT,
                            attribution=AnomalyAttribution.DRIFT_OBSERVATION,
                            channel_name=f"{ch}:shift",
                            severity=IssueSeverity.WARNING,
                            start_time=sh_ts,
                            end_time=sh_ts,
                            duration_seconds=0.0,
                            sample_count=sh_n,
                            continuity_break_detected=False,
                            peak_score=build_ratio_score(
                                sh_stat / lam,
                                "PAGE_HINKLEY_TWO_SIDED",
                                sh_ts,
                                EvidenceClassification.INFERRED,
                                MeasurementQuality.GOOD,
                                extra_metadata={
                                    "statistic": sh_stat,
                                    "lambda": lam,
                                    "delta": delta,
                                    "direction": sh_dir,
                                },
                            ),
                            threshold_applied={
                                "page_hinkley_delta": delta,
                                "page_hinkley_lambda": lam,
                                "provenance": cfg.threshold_provenance,
                            },
                            quality=MeasurementQuality.GOOD,
                            evidence=EvidenceClassification.INFERRED,
                            supporting_issue_codes=["DRIFT_PAGE_HINKLEY_SHIFT"],
                            alternative_explanations=[
                                "Feeder reconfiguration, load transfer, or step tariff change",
                                "Sensor zero-offset or calibration shift",
                            ],
                            limitations=[
                                "Statistical INFERRED regime shift; detector resets across continuity breaks.",
                            ],
                            message=(
                                f"Observed Page-Hinkley {sh_dir} shift on '{ch}' at {sh_ts.isoformat()} "
                                f"(stat={sh_stat:.4g}, lambda={lam:.4g})."
                            ),
                        )
                    )

        events = sort_events_deterministically(events)
        if evaluated == 0:
            status = EvaluationStatus.INSUFFICIENT_EVIDENCE
            reason = "; ".join(reasons) if reasons else "Insufficient GOOD-quality historical observations for M7 drift."
        elif reasons:
            status = EvaluationStatus.PARTIAL
            reason = "; ".join(reasons)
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
