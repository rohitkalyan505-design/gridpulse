"""
GridPulse — M1: Operational Excursion and Persistence Detector
Deterministic screening of configured operational excursions:
- Reuses existing batch_loading.overload_cycles directly (zero duplicate overload logic).
- Supports voltage (v_a_rms, v_b_rms, v_c_rms) and phase imbalance (vuf, pvur, cuf, cmur)
  using explicit caller-configured thresholds or OperationalLimits (only when
  use_asset_operational_limits=True).
- Normal terminating records are never counted as contributing overloaded samples.
- Emits OPERATIONAL_EXCURSION events only (never asserts equipment failure).
"""

from bisect import bisect_left, bisect_right
import math
from typing import Dict, List, Optional, Tuple

from scientific.anomaly.contracts import (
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
    derive_event_evidence,
    extract_channel_series,
    is_usable_for_monitoring,
    worst_quality,
)
from scientific.contracts.enums import (
    AnomalyAttribution,
    AnomalyCategory,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
    OverloadSeverity,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import Measurement

DETECTOR_ID = "M1_EXCURSION"


class ExcursionPersistenceDetector(AnomalyDetector):
    """M1 deterministic excursion and persistence detector reusing OverloadCycle."""

    detector_id = DETECTOR_ID
    method_type = DetectorMethodType.DETERMINISTIC

    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        cfg = input_data.config
        m1_cfg = cfg.m1_config
        issues: List[ProcessingIssue] = []

        if not cfg.enable_m1_excursions or m1_cfg is None:
            return (
                [],
                AnomalyDetectorStatus(
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    status=EvaluationStatus.SKIPPED_DISABLED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    reason="M1 excursion detector is disabled in configuration.",
                ),
                issues,
            )

        events: List[AnomalyEvent] = []
        evaluated = 0
        excluded = 0
        pipe = input_data.pipeline_result
        spec = input_data.asset_spec
        limits = spec.operational_limits if (spec is not None and m1_cfg.use_asset_operational_limits) else None
        prov_tag = cfg.threshold_provenance

        # 1. Transformer loading excursions — reuse batch_loading.overload_cycles directly
        # F-A6: Only emit asset-operational-limit overload cycles when use_asset_operational_limits=True.
        # F-A5: Pre-build sorted eligible overloaded timestamps once -> O(N log N + C log N), no O(C*N) scan.
        bl = pipe.batch_loading
        if m1_cfg.use_asset_operational_limits and bl is not None and bl.overload_cycles:
            cont_thresh = limits.max_continuous_loading_pu if limits is not None else None
            emerg_thresh = limits.emergency_loading_pu if limits is not None else None
            overloaded_timestamps = []
            if cont_thresh is not None and pipe.record_loadings:
                for rl in pipe.record_loadings:
                    lr = rl.loading_ratio_pu
                    if (
                        is_usable_for_monitoring(
                            lr, include_suspect=context.include_suspect_in_monitoring
                        )
                        and lr.value > cont_thresh
                    ):
                        overloaded_timestamps.append(lr.timestamp)
                overloaded_timestamps.sort()

            for cyc in bl.overload_cycles:
                cyc_quality = cyc.quality if cyc.quality is not None else MeasurementQuality.GOOD
                if cyc_quality == MeasurementQuality.SUSPECT and not context.include_suspect_in_monitoring:
                    excluded += 1
                    continue
                if cyc_quality in (
                    MeasurementQuality.BAD,
                    MeasurementQuality.OUT_OF_RANGE,
                    MeasurementQuality.MISSING,
                    MeasurementQuality.CALIBRATION_EXPIRED,
                ):
                    excluded += 1
                    continue
                if cyc.duration_seconds < m1_cfg.min_persistence_duration_seconds:
                    continue

                # Count strictly contributing overloaded records within [start_time, end_time]
                # excluding normal terminating records where L_k <= cont_thresh.
                if overloaded_timestamps:
                    lo = bisect_left(overloaded_timestamps, cyc.start_time)
                    hi = bisect_right(overloaded_timestamps, cyc.end_time)
                    contributing = hi - lo
                else:
                    contributing = 0
                if contributing == 0:
                    # Fallback when per-record list unavailable: cycle itself represents >= 1 observation
                    contributing = 1
                if contributing < m1_cfg.min_consecutive_samples:
                    continue

                evaluated += contributing
                cyc_ev_in = cyc.evidence if cyc.evidence is not None else EvidenceClassification.CALCULATED
                ev_class = derive_event_evidence([cyc_ev_in])
                is_emerg = cyc.severity == OverloadSeverity.EMERGENCY_OVERLOAD
                sev = IssueSeverity.CRITICAL if is_emerg else IssueSeverity.WARNING
                ref_limit = emerg_thresh if (is_emerg and emerg_thresh is not None) else cont_thresh
                ref_meas = (
                    Measurement(
                        value=float(ref_limit),
                        unit="pu",
                        evidence=EvidenceClassification.CALCULATED,
                        quality=MeasurementQuality.GOOD,
                        timestamp=cyc.start_time,
                        metadata={"limit_source": "OperationalLimits"},
                    )
                    if ref_limit is not None
                    else None
                )
                peak_meas = Measurement(
                    value=float(cyc.peak_loading_ratio_pu),
                    unit="pu",
                    evidence=ev_class,
                    quality=cyc_quality,
                    timestamp=cyc.start_time,
                )
                ev_id = compute_anomaly_event_id(
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    category=AnomalyCategory.LOADING,
                    channel_name="loading_ratio_pu",
                    start_time=cyc.start_time,
                )
                events.append(
                    AnomalyEvent(
                        event_id=ev_id,
                        asset_id=context.asset_id,
                        detector_id=self.detector_id,
                        method_type=self.method_type,
                        category=AnomalyCategory.LOADING,
                        attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                        channel_name="loading_ratio_pu",
                        severity=sev,
                        start_time=cyc.start_time,
                        end_time=cyc.end_time,
                        duration_seconds=float(cyc.duration_seconds),
                        sample_count=contributing,
                        continuity_break_detected=bool(cyc.continuity_break_detected),
                        observed_peak=peak_meas,
                        reference_value=ref_meas,
                        threshold_applied={
                            "continuous_loading_pu": cont_thresh,
                            "emergency_loading_pu": emerg_thresh,
                            "min_persistence_duration_seconds": m1_cfg.min_persistence_duration_seconds,
                            "provenance": prov_tag,
                            "source_cycle_id": cyc.cycle_id,
                        },
                        quality=cyc_quality,
                        evidence=ev_class,
                        supporting_issue_codes=["OVERLOAD_CYCLE_ACTIVE"],
                        alternative_explanations=[
                            "Temporary load transfer or peak demand event",
                            "Verify nameplate rating and ambient/cooling conditions",
                        ],
                        limitations=[
                            "Threshold reflects configured OperationalLimits screening convention, not guaranteed thermal failure limit.",
                            "Reused directly from Step 4 OverloadCycle without recomputing loading formulas.",
                        ],
                        message=(
                            f"Observed {cyc.severity.value} excursion ({cyc.cycle_id}) on 'loading_ratio_pu' "
                            f"for asset '{context.asset_id}' from {cyc.start_time.isoformat()} to "
                            f"{cyc.end_time.isoformat()} (peak={cyc.peak_loading_ratio_pu:.3f} pu, "
                            f"duration={cyc.duration_seconds:.1f}s)."
                        ),
                    )
                )

        # 2. Voltage excursions against explicit limits or asset OperationalLimits
        v_lo_pu = m1_cfg.voltage_lower_pu if m1_cfg.voltage_lower_pu is not None else (
            limits.voltage_tolerance_lower_pu if limits is not None else None
        )
        v_hi_pu = m1_cfg.voltage_upper_pu if m1_cfg.voltage_upper_pu is not None else (
            limits.voltage_tolerance_upper_pu if limits is not None else None
        )
        if spec is not None and (v_lo_pu is not None or v_hi_pu is not None):
            v_base = spec.secondary_voltage_v / math.sqrt(3.0) if spec.phases == 3 else spec.secondary_voltage_v
            v_lo_v = v_base * v_lo_pu if v_lo_pu is not None else None
            v_hi_v = v_base * v_hi_pu if v_hi_pu is not None else None
            for ch in ("v_a_rms", "v_b_rms", "v_c_rms"):
                series = extract_channel_series(pipe, ch, input_data.record_timestamps)
                obs_list: List[PointObservation] = []
                for ts, meas in series:
                    if not is_usable_for_monitoring(
                        meas, include_suspect=context.include_suspect_in_monitoring
                    ):
                        excluded += 1
                        continue
                    evaluated += 1
                    val_v = meas.value * 1000.0 if meas.unit == "kV" else meas.value
                    low_viol = v_lo_v is not None and val_v < v_lo_v
                    high_viol = v_hi_v is not None and val_v > v_hi_v
                    violated = low_viol or high_viol
                    ref_v = v_lo_v if low_viol else (v_hi_v if high_viol else None)
                    ref_m = (
                        Measurement(
                            value=float(ref_v),
                            unit="V",
                            evidence=EvidenceClassification.CALCULATED,
                            quality=MeasurementQuality.GOOD,
                            timestamp=meas.timestamp,
                        )
                        if ref_v is not None
                        else None
                    )
                    # Stage 5.11: Preserve genuine upstream sensor_id / provenance metadata only
                    # (never fabricate synthetic identifiers).
                    prov_meta = {
                        k: v
                        for k, v in meas.metadata.items()
                        if k in ("source_measurement_ref", "source_ref", "source_id", "derived_from_sensor_ids")
                    }
                    obs_m = Measurement(
                        value=float(val_v),
                        unit="V",
                        evidence=meas.evidence,
                        quality=meas.quality,
                        timestamp=meas.timestamp,
                        sensor_id=meas.sensor_id,
                        metadata=prov_meta,
                    )
                    obs_list.append(
                        PointObservation(
                            timestamp=meas.timestamp,
                            is_anomalous=violated,
                            quality=meas.quality,
                            evidence=meas.evidence,
                            severity=IssueSeverity.WARNING,
                            observed=obs_m,
                            reference=ref_m,
                            supporting_issue_codes=["OPERATIONAL_LIMIT_VOLTAGE_EXCURSION"] if violated else [],
                        )
                    )
                events.extend(
                    group_contiguous_observations(
                        observations=obs_list,
                        asset_id=context.asset_id,
                        detector_id=self.detector_id,
                        method_type=self.method_type,
                        category=AnomalyCategory.VOLTAGE_ELECTRICAL,
                        attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                        channel_name=ch,
                        threshold_applied={
                            "voltage_lower_pu": v_lo_pu,
                            "voltage_upper_pu": v_hi_pu,
                            "nominal_phase_voltage_v": v_base,
                            "provenance": prov_tag,
                        },
                        max_gap_seconds=context.max_gap_seconds,
                        min_consecutive_samples=m1_cfg.min_consecutive_samples,
                        min_persistence_duration_seconds=m1_cfg.min_persistence_duration_seconds,
                        merge_gap_seconds=cfg.merge_gap_seconds,
                        cooldown_seconds=cfg.cooldown_seconds,
                        alternative_explanations=[
                            "Upstream feeder regulation or tap-changer action",
                            "Verify PT scaling and secondary winding nominal voltage",
                        ],
                        limitations=[
                            "Threshold reflects configured voltage envelope, not universal utility regulation standard."
                        ],
                        summary_message_prefix="Observed voltage excursion",
                    )
                )

        # 3. Phase imbalance excursions (VUF, PVUR, CUF, CMUR)
        imb_checks: List[Tuple[str, Optional[float]]] = [
            ("vuf", m1_cfg.max_vuf_percent if m1_cfg.max_vuf_percent is not None else (
                limits.max_voltage_unbalance_percent if limits is not None else None
            )),
            ("pvur", m1_cfg.max_pvur_percent if m1_cfg.max_pvur_percent is not None else (
                limits.max_voltage_unbalance_percent if limits is not None else None
            )),
            ("cuf", m1_cfg.max_cuf_percent if m1_cfg.max_cuf_percent is not None else (
                limits.max_current_unbalance_percent if limits is not None else None
            )),
            ("cmur", m1_cfg.max_cmur_percent if m1_cfg.max_cmur_percent is not None else (
                limits.max_current_unbalance_percent if limits is not None else None
            )),
        ]
        for ch, max_pct in imb_checks:
            if max_pct is None:
                continue
            series = extract_channel_series(pipe, ch, input_data.record_timestamps)
            obs_list = []
            for ts, meas in series:
                if not is_usable_for_monitoring(
                    meas, include_suspect=context.include_suspect_in_monitoring
                ):
                    excluded += 1
                    continue
                evaluated += 1
                violated = meas.value > max_pct
                ref_m = Measurement(
                    value=float(max_pct),
                    unit=meas.unit,
                    evidence=EvidenceClassification.CALCULATED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=meas.timestamp,
                )
                code = (
                    "WARN_VOLTAGE_UNBALANCE_EXCEEDS_LIMIT"
                    if ch in ("vuf", "pvur")
                    else "WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT"
                )
                obs_list.append(
                    PointObservation(
                        timestamp=meas.timestamp,
                        is_anomalous=violated,
                        quality=meas.quality,
                        evidence=meas.evidence,
                        severity=IssueSeverity.WARNING,
                        observed=meas,
                        reference=ref_m,
                        supporting_issue_codes=[code] if violated else [],
                    )
                )
            events.extend(
                group_contiguous_observations(
                    observations=obs_list,
                    asset_id=context.asset_id,
                    detector_id=self.detector_id,
                    method_type=self.method_type,
                    category=AnomalyCategory.PHASE_IMBALANCE,
                    attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                    channel_name=ch,
                    threshold_applied={"max_percent": max_pct, "provenance": prov_tag},
                    max_gap_seconds=context.max_gap_seconds,
                    min_consecutive_samples=m1_cfg.min_consecutive_samples,
                    min_persistence_duration_seconds=m1_cfg.min_persistence_duration_seconds,
                    merge_gap_seconds=cfg.merge_gap_seconds,
                    cooldown_seconds=cfg.cooldown_seconds,
                    alternative_explanations=[
                        "Asymmetric single-phase customer load distribution",
                        "Verify CT/PT phase integrity and scaling ratios",
                    ],
                    limitations=[
                        "Configured imbalance limit is a screening threshold, not proof of internal winding fault."
                    ],
                    summary_message_prefix="Observed phase imbalance excursion",
                )
            )

        # Optional repeated-episode check summary (counts only, never duplicates base events)
        if m1_cfg.min_episode_count_for_repeat is not None and events:
            by_channel: Dict[str, List[AnomalyEvent]] = {}
            for ev in events:
                by_channel.setdefault(ev.channel_name, []).append(ev)
            for ch, ch_events in sorted(by_channel.items()):
                if len(ch_events) >= m1_cfg.min_episode_count_for_repeat:
                    first_ev = min(ch_events, key=lambda e: e.start_time)
                    last_ev = max(ch_events, key=lambda e: e.end_time)
                    # F-A9: Preserve underlying excursion category (avoid misleading TEMPORAL_DRIFT).
                    rep_category = first_ev.category
                    rep_id = compute_anomaly_event_id(
                        asset_id=context.asset_id,
                        detector_id=self.detector_id,
                        category=rep_category,
                        channel_name=f"{ch}:repeated",
                        start_time=first_ev.start_time,
                    )
                    events.append(
                        AnomalyEvent(
                            event_id=rep_id,
                            asset_id=context.asset_id,
                            detector_id=self.detector_id,
                            method_type=self.method_type,
                            category=rep_category,
                            attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                            channel_name=f"{ch}:repeated",
                            severity=IssueSeverity.WARNING,
                            start_time=first_ev.start_time,
                            end_time=last_ev.end_time,
                            duration_seconds=(last_ev.end_time - first_ev.start_time).total_seconds(),
                            sample_count=len(ch_events),
                            continuity_break_detected=any(e.continuity_break_detected for e in ch_events),
                            quality=worst_quality([e.quality for e in ch_events]),
                            evidence=derive_event_evidence([e.evidence for e in ch_events]),
                            threshold_applied={
                                "min_episode_count_for_repeat": m1_cfg.min_episode_count_for_repeat,
                                "provenance": prov_tag,
                            },
                            supporting_issue_codes=sorted(
                                {c for e in ch_events for c in e.supporting_issue_codes}
                            ),
                            alternative_explanations=["Recurring diurnal or feeder-switching load pattern"],
                            limitations=["Episode repetition reflects configured threshold counts only."],
                            message=(
                                f"Observed {len(ch_events)} repeated excursion episode(s) on '{ch}' "
                                f"for asset '{context.asset_id}' (threshold={m1_cfg.min_episode_count_for_repeat})."
                            ),
                        )
                    )

        events = sort_events_deterministically(events)
        # F-A7: When asset_spec is absent and no independent evaluation succeeded,
        # report SKIPPED_MISSING_ASSET_SPEC (even when voltage thresholds are configured,
        # because nominal voltage base requires TransformerAssetSpec).
        if spec is None:
            if evaluated > 0:
                status = EvaluationStatus.PARTIAL
                reason = "TransformerAssetSpec not provided; loading and nominal voltage excursions skipped."
            else:
                status = EvaluationStatus.SKIPPED_MISSING_ASSET_SPEC
                reason = "TransformerAssetSpec not provided; required nominal rating/voltage base unavailable."
        elif evaluated == 0:
            status = EvaluationStatus.INSUFFICIENT_EVIDENCE
            reason = "No usable observations available for configured M1 excursion checks."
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
                event_count=len(events),
                reason=reason,
            ),
            issues,
        )
