"""
GridPulse — M3: Cross-Channel Electrical Consistency Detector
Reuses existing ElectricalFeaturesResult coexistence fields (S_meas vs S_calc,
PF_meas vs PF_calc) and Step 5 WARN_ANOMALOUS_MEASURED_GRADIENT without
duplicating electrical formulas.

Safety rules:
- Suppresses PF consistency checks when apparent power <= max(NEAR_ZERO_APPARENT_POWER_KVA,
  min_apparent_power_kva).
- Derived mismatch events are never labelled MEASURED.
- Never diagnoses meter failure or internal transformer fault from a mismatch alone
  (harmonic distortion power can legitimately make S_meas > hypot(P, Q)).
"""

from typing import List, Optional, Tuple

from scientific.anomaly.contracts import (
    AnomalyCategory,
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
    compute_anomaly_event_id,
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
    is_usable_for_monitoring,
    worst_quality,
)
from scientific.contracts.enums import (
    AnomalyAttribution,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import (
    ProcessingIssue,
    WARN_ANOMALOUS_MEASURED_GRADIENT,
)
from scientific.contracts.measurement import Measurement, is_finite_real
from scientific.features.calculations import (
    NEAR_ZERO_APPARENT_POWER_KVA,
    normalize_power_to_canonical_kva,
)

DETECTOR_ID = "M3_CONSISTENCY"


class ElectricalConsistencyDetector(AnomalyDetector):
    """M3 deterministic cross-channel electrical and thermal-gradient consistency detector."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.DETERMINISTIC

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m3_cfg = cfg.m3_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m3_consistency or m3_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M3 consistency detector is disabled in configuration.",
                ),
                issues,
            )

        pipe = input_data.pipeline_result
        events: List[AnomalyEvent] = []
        evaluated = 0
        excluded = 0
        suppressed = 0
        eff_min_s_kva = max(NEAR_ZERO_APPARENT_POWER_KVA, float(m3_cfg.min_apparent_power_kva))

        # 1. Apparent power consistency: S_meas vs S_calc (hypot(P, Q) from Step 3)
        if m3_cfg.s_abs_tolerance_kva is not None or m3_cfg.s_rel_tolerance_ratio is not None:
            s_obs: List[PointObservation] = []
            for ef in pipe.electrical_features:
                sm = ef.apparent_power_measured_kva
                sc = ef.apparent_power_calculated_kva
                if not (
                    is_usable_for_monitoring(sm, include_suspect=context.include_suspect_in_monitoring)
                    and is_usable_for_monitoring(sc, include_suspect=context.include_suspect_in_monitoring)
                ):
                    excluded += 1
                    continue
                if sm.timestamp != sc.timestamp:
                    suppressed += 1
                    continue
                sm_kva = normalize_power_to_canonical_kva(sm.value, sm.unit)
                sc_kva = normalize_power_to_canonical_kva(sc.value, sc.unit)
                if sm_kva is None or sc_kva is None or not (is_finite_real(sm_kva) and is_finite_real(sc_kva)):
                    excluded += 1
                    continue

                evaluated += 1
                abs_diff = abs(sm_kva - sc_kva)
                rel_diff = (abs_diff / sc_kva) if sc_kva > NEAR_ZERO_APPARENT_POWER_KVA else None
                abs_viol = m3_cfg.s_abs_tolerance_kva is not None and abs_diff > m3_cfg.s_abs_tolerance_kva
                rel_viol = (
                    m3_cfg.s_rel_tolerance_ratio is not None
                    and rel_diff is not None
                    and rel_diff > m3_cfg.s_rel_tolerance_ratio
                )
                violated = abs_viol or rel_viol
                ev_class = derive_event_evidence([sm.evidence, sc.evidence])
                q = worst_quality([sm.quality, sc.quality])

                score_val: Optional[float] = None
                if abs_viol and m3_cfg.s_abs_tolerance_kva and m3_cfg.s_abs_tolerance_kva > 0:
                    score_val = abs_diff / m3_cfg.s_abs_tolerance_kva
                if rel_viol and rel_diff is not None and m3_cfg.s_rel_tolerance_ratio and m3_cfg.s_rel_tolerance_ratio > 0:
                    rv = rel_diff / m3_cfg.s_rel_tolerance_ratio
                    score_val = rv if (score_val is None or rv > score_val) else score_val

                sm_meta = {
                    k: v
                    for k, v in sm.metadata.items()
                    if k in ("source_measurement_ref", "source_ref", "source_id", "derived_from_sensor_ids")
                }
                sc_meta = {
                    k: v
                    for k, v in sc.metadata.items()
                    if k in ("source_measurement_ref", "source_ref", "source_id", "derived_from_sensor_ids")
                }
                obs_m = Measurement(
                    value=sm_kva,
                    unit="kVA",
                    evidence=sm.evidence,
                    quality=sm.quality,
                    timestamp=sm.timestamp,
                    sensor_id=sm.sensor_id,
                    metadata=sm_meta,
                )
                ref_m = Measurement(
                    value=sc_kva,
                    unit="kVA",
                    evidence=sc.evidence,
                    quality=sc.quality,
                    timestamp=sc.timestamp,
                    sensor_id=sc.sensor_id,
                    metadata=sc_meta,
                )
                score_m = (
                    build_ratio_score(
                        score_val,
                        "S_MEAS_VS_CALC_RESIDUAL_RATIO",
                        sm.timestamp,
                        ev_class,
                        q,
                        extra_metadata={"abs_diff_kva": abs_diff, "rel_diff_ratio": rel_diff},
                    )
                    if score_val is not None
                    else None
                )
                s_obs.append(
                    PointObservation(
                        timestamp=sm.timestamp,
                        is_anomalous=violated,
                        quality=q,
                        evidence=ev_class,
                        severity=IssueSeverity.WARNING,
                        observed=obs_m,
                        reference=ref_m,
                        score=score_m,
                        supporting_issue_codes=["CONSISTENCY_S_MISMATCH"] if violated else [],
                    )
                )

            events.extend(
                group_contiguous_observations(
                    observations=s_obs,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.VOLTAGE_ELECTRICAL,
                    attribution=AnomalyAttribution.MEASUREMENT_INCONSISTENCY,
                    channel_name="apparent_power_consistency",
                    threshold_applied={
                        "s_abs_tolerance_kva": m3_cfg.s_abs_tolerance_kva,
                        "s_rel_tolerance_ratio": m3_cfg.s_rel_tolerance_ratio,
                        "provenance": cfg.threshold_provenance,
                    },
                    max_gap_seconds=context.max_gap_seconds,
                    min_consecutive_samples=m3_cfg.min_consecutive_samples,
                    merge_gap_seconds=cfg.merge_gap_seconds,
                    cooldown_seconds=cfg.cooldown_seconds,
                    alternative_explanations=[
                        "Non-sinusoidal load harmonic distortion power (S^2 = P^2 + Q^2 + D^2)",
                        "Differing meter integration windows for P, Q, and S",
                        "CT/PT phase-angle or calibration error",
                    ],
                    limitations=[
                        "Harmonic distortion power is unmetered; mismatch does not prove meter or transformer failure."
                    ],
                    summary_message_prefix="Observed apparent power consistency mismatch",
                )
            )

        # 2. Power factor consistency: PF_meas vs PF_calc (suppressed near zero S)
        if m3_cfg.pf_abs_tolerance is not None:
            pf_obs: List[PointObservation] = []
            for ef in pipe.electrical_features:
                # Enforce near-zero apparent power suppression rule BEFORE checking PF usability
                s_ref = ef.apparent_power_kva or ef.apparent_power_measured_kva or ef.apparent_power_calculated_kva
                if is_usable_for_monitoring(s_ref, include_suspect=context.include_suspect_in_monitoring):
                    s_kva_check = normalize_power_to_canonical_kva(s_ref.value, s_ref.unit)
                    if s_kva_check is not None and is_finite_real(s_kva_check) and s_kva_check <= eff_min_s_kva:
                        suppressed += 1
                        continue
                else:
                    s_kva_check = None

                pfm = ef.power_factor_measured
                pfc = ef.power_factor_calculated
                if not (
                    is_usable_for_monitoring(pfm, include_suspect=context.include_suspect_in_monitoring)
                    and is_usable_for_monitoring(pfc, include_suspect=context.include_suspect_in_monitoring)
                ):
                    excluded += 1
                    continue
                if pfm.timestamp != pfc.timestamp:
                    suppressed += 1
                    continue
                if s_kva_check is None:
                    suppressed += 1
                    continue
                s_kva = s_kva_check

                evaluated += 1
                pf_diff = abs(pfm.value - pfc.value)
                violated = pf_diff > m3_cfg.pf_abs_tolerance
                ev_class = derive_event_evidence([pfm.evidence, pfc.evidence])
                q = worst_quality([pfm.quality, pfc.quality])
                score_val = (
                    pf_diff / m3_cfg.pf_abs_tolerance
                    if (violated and m3_cfg.pf_abs_tolerance > 0)
                    else None
                )
                score_m = (
                    build_ratio_score(
                        score_val,
                        "PF_MEAS_VS_CALC_RESIDUAL_RATIO",
                        pfm.timestamp,
                        ev_class,
                        q,
                        extra_metadata={"abs_pf_diff": pf_diff, "apparent_power_kva": s_kva},
                    )
                    if score_val is not None
                    else None
                )
                pf_obs.append(
                    PointObservation(
                        timestamp=pfm.timestamp,
                        is_anomalous=violated,
                        quality=q,
                        evidence=ev_class,
                        severity=IssueSeverity.WARNING,
                        observed=pfm,
                        reference=pfc,
                        score=score_m,
                        supporting_issue_codes=["CONSISTENCY_PF_MISMATCH"] if violated else [],
                    )
                )

            events.extend(
                group_contiguous_observations(
                    observations=pf_obs,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.VOLTAGE_ELECTRICAL,
                    attribution=AnomalyAttribution.MEASUREMENT_INCONSISTENCY,
                    channel_name="power_factor_consistency",
                    threshold_applied={
                        "pf_abs_tolerance": m3_cfg.pf_abs_tolerance,
                        "min_apparent_power_kva": eff_min_s_kva,
                        "near_zero_floor_kva": NEAR_ZERO_APPARENT_POWER_KVA,
                        "provenance": cfg.threshold_provenance,
                    },
                    max_gap_seconds=context.max_gap_seconds,
                    min_consecutive_samples=m3_cfg.min_consecutive_samples,
                    merge_gap_seconds=cfg.merge_gap_seconds,
                    cooldown_seconds=cfg.cooldown_seconds,
                    alternative_explanations=[
                        "Displacement vs true power factor difference under harmonics",
                        "Sign convention mismatch on bidirectional import/export metering",
                        "Light-load phase measurement noise",
                    ],
                    limitations=[
                        f"PF checks suppressed when S <= {eff_min_s_kva:g} kVA."
                    ],
                    summary_message_prefix="Observed power factor consistency mismatch",
                )
            )

        # 3. Surface Step 5 measured hot-spot < top-oil inversion warnings (deduplicated)
        inv_timestamps = sorted(
            {
                issue.timestamp
                for issue in pipe.issues
                if issue.code == WARN_ANOMALOUS_MEASURED_GRADIENT and issue.timestamp is not None
            }
        )
        if inv_timestamps:
            evaluated += len(inv_timestamps)
            obs_inv = [
                PointObservation(
                    timestamp=ts,
                    is_anomalous=True,
                    quality=MeasurementQuality.GOOD,
                    evidence=EvidenceClassification.CALCULATED,
                    severity=IssueSeverity.WARNING,
                    supporting_issue_codes=[WARN_ANOMALOUS_MEASURED_GRADIENT],
                )
                for ts in inv_timestamps
            ]
            events.extend(
                group_contiguous_observations(
                    observations=obs_inv,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.THERMAL,
                    attribution=AnomalyAttribution.MEASUREMENT_INCONSISTENCY,
                    channel_name="measured_thermal_gradient",
                    threshold_applied={"rule": "hot_spot_temp_c >= top_oil_temp_c"},
                    max_gap_seconds=context.max_gap_seconds,
                    alternative_explanations=[
                        "Thermal sensor offset or mis-calibration",
                        "Rapid cooling transient with differing sensor thermal lag",
                    ],
                    limitations=["Reused directly from Step 5 WARN_ANOMALOUS_MEASURED_GRADIENT."],
                    summary_message_prefix="Observed inverted measured thermal gradient",
                )
            )

        events = sort_events_deterministically(events)
        status = EvaluationStatus.EVALUATED if evaluated > 0 else EvaluationStatus.INSUFFICIENT_EVIDENCE
        reason = None if evaluated > 0 else "No eligible aligned channel pairs available for M3 consistency checks."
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
