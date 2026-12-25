"""
GridPulse — M4: Thermal Model Residual Detector
Compares directly MEASURED top-oil / hot-spot temperatures against the
Stage 4.4 modeled-only reference fields (ONE_STEP_AHEAD_PRIOR_STATE).

Safety rules & limitations:
- Uses strict UTC matching timestamps only.
- Excludes quarantined, continuity-break, and missing-reference states.
- Preserves measured and modeled values separately.
- Never upgrades modeled evidence or claims independent model validation.
- Explicitly documents the teacher-forced one-step-ahead damping limitation.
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
    is_usable_for_monitoring,
    worst_quality,
)
from scientific.contracts.enums import (
    AnomalyAttribution,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    IssueSeverity,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import Measurement, is_finite_real

DETECTOR_ID = "M4_THERMAL_RESIDUAL"
_TEACHER_FORCED_LIMITATION = (
    "Modeled reference is teacher-forced one-step-ahead using prior thermal state "
    "(ONE_STEP_AHEAD_PRIOR_STATE). Slow cumulative sensor-offset drift may therefore "
    "be damped; this residual is not independent model validation."
)


class ThermalResidualDetector(AnomalyDetector):
    """M4 measured-vs-modeled thermal residual detector."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.HYBRID_PHYSICS_STATISTICAL

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m4_cfg = cfg.m4_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m4_thermal_residual or m4_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M4 thermal residual detector is disabled in configuration.",
                ),
                issues,
            )

        thermal_states = input_data.pipeline_result.thermal_states
        if not thermal_states:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_MISSING_THERMAL,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="No thermal_states available in ScientificPipelineResult for M4 residual checks.",
                ),
                issues,
            )

        events: List[AnomalyEvent] = []
        evaluated = 0
        excluded = 0
        suppressed = 0

        checks: List[Tuple[str, str, str, Optional[float]]] = [
            ("top_oil_residual_k", "top_oil_temp_c", "modeled_top_oil_temp_c", m4_cfg.top_oil_abs_tolerance_k),
            ("hot_spot_residual_k", "hot_spot_temp_c", "modeled_hot_spot_temp_c", m4_cfg.hot_spot_abs_tolerance_k),
        ]

        for ch_name, meas_attr, mod_attr, tol_k in checks:
            if tol_k is None:
                continue
            obs_list: List[PointObservation] = []

            for th in thermal_states:
                if th.is_thermal_quarantined or th.is_continuity_break:
                    excluded += 1
                    continue
                if th.modeled_reference_basis != "ONE_STEP_AHEAD_PRIOR_STATE":
                    suppressed += 1
                    continue

                m_meas: Optional[Measurement[float]] = getattr(th, meas_attr, None)
                m_mod: Optional[Measurement[float]] = getattr(th, mod_attr, None)
                if not (
                    is_usable_for_monitoring(m_meas, include_suspect=context.include_suspect_in_monitoring)
                    and is_usable_for_monitoring(m_mod, include_suspect=context.include_suspect_in_monitoring)
                ):
                    excluded += 1
                    continue
                # Compare strictly MEASURED sensor values against separate modeled reference
                if m_meas.evidence != EvidenceClassification.MEASURED:
                    suppressed += 1
                    continue
                if m_meas.timestamp != m_mod.timestamp:
                    suppressed += 1
                    continue
                if m_meas.unit != "degC" or m_mod.unit != "degC":
                    excluded += 1
                    continue

                residual_k = m_meas.value - m_mod.value
                if not is_finite_real(residual_k):
                    excluded += 1
                    continue

                evaluated += 1
                abs_res = abs(residual_k)
                violated = abs_res > tol_k
                direction = "MEASURED_ABOVE_MODELED" if residual_k > 0 else ("MEASURED_BELOW_MODELED" if residual_k < 0 else "ZERO")
                ev_class = derive_event_evidence([m_meas.evidence, m_mod.evidence])
                q = worst_quality([m_meas.quality, m_mod.quality])
                score_val = (abs_res / tol_k) if (violated and tol_k > 0) else None
                score_m = (
                    build_ratio_score(
                        score_val,
                        "THERMAL_RESIDUAL_TO_TOLERANCE_RATIO",
                        m_meas.timestamp,
                        ev_class,
                        q,
                        extra_metadata={
                            "residual_k": residual_k,
                            "direction": direction,
                            "measured_temp_c": m_meas.value,
                            "modeled_temp_c": m_mod.value,
                            "modeled_reference_basis": th.modeled_reference_basis,
                        },
                    )
                    if score_val is not None
                    else None
                )
                obs_list.append(
                    PointObservation(
                        timestamp=m_meas.timestamp,
                        is_anomalous=violated,
                        quality=q,
                        evidence=ev_class,
                        severity=IssueSeverity.WARNING,
                        observed=m_meas,
                        reference=m_mod,
                        score=score_m,
                        supporting_issue_codes=["THERMAL_RESIDUAL_EXCEEDED"] if violated else [],
                    )
                )

            events.extend(
                group_contiguous_observations(
                    observations=obs_list,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.THERMAL,
                    attribution=AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION,
                    channel_name=ch_name,
                    threshold_applied={
                        "abs_tolerance_k": tol_k,
                        "modeled_reference_basis": "ONE_STEP_AHEAD_PRIOR_STATE",
                        "provenance": cfg.threshold_provenance,
                    },
                    max_gap_seconds=context.max_gap_seconds,
                    min_consecutive_samples=m4_cfg.min_consecutive_samples,
                    min_persistence_duration_seconds=m4_cfg.min_duration_seconds,
                    merge_gap_seconds=cfg.merge_gap_seconds,
                    cooldown_seconds=cfg.cooldown_seconds,
                    alternative_explanations=[
                        "Cooling fan/pump staging not captured in static thermal parameters",
                        "Ambient temperature sensor bias, solar heating, or wind cooling effects",
                        "Thermal parameter or oil/winding sensor calibration uncertainty",
                    ],
                    limitations=[_TEACHER_FORCED_LIMITATION],
                    summary_message_prefix="Observed thermal model residual",
                )
            )

        events = sort_events_deterministically(events)
        status = EvaluationStatus.EVALUATED if evaluated > 0 else EvaluationStatus.INSUFFICIENT_EVIDENCE
        reason = (
            None
            if evaluated > 0
            else "No matched non-quarantined MEASURED vs ONE_STEP_AHEAD_PRIOR_STATE thermal pairs available."
        )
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
