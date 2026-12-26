"""
GridPulse — Distribution Transformer Decision Rule Adapter (Stage 5.3)
Maps validated scientific outputs and AnomalyEvent records for distribution
transformers into structured, human-review-required operational recommendations.

Enforces:
- Zero duplicated electrical/thermal math (consumes completed upstream results).
- Telemetry-only findings never emit MAINTENANCE_REVIEW (Decision J4).
- MAINTENANCE_REVIEW requires corroborated GOOD-quality physical signals AND
  explicit policy opt-in AND explicit customer operational context.
- Conservative evidence/quality monotonicity (never upgrades evidence).
- Explicit measured-vs-modeled distinction for M4 thermal residual findings.
- Unmetered harmonic caveat on M3 consistency findings.
"""

from typing import Dict, List, Optional, Sequence, Set, Tuple

from scientific.anomaly.contracts import AnomalyEvent
from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    AnomalyAttribution,
    AnomalyCategory,
    EvaluationStatus,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import ERR_ASSET_ID_MISMATCH, ProcessingIssue
from scientific.decisions.adapters.base import (
    DecisionContext,
    DecisionRuleAdapter,
    UNUSABLE_FOR_PHYSICAL_ACTION,
    escalate_priority_for_criticality,
    evidence_ref_from_event,
    evidence_ref_from_issue,
    resolve_priority,
    weakest_evidence,
    worst_quality,
)
from scientific.decisions.contracts import (
    DecisionAssessmentInput,
    DecisionRecommendation,
    DecisionRuleStatus,
    RecommendationActionType,
    RecommendationEvidenceRef,
    RecommendationPriorityBand,
    RecommendationSourceKind,
)

RULE_VERSION = "5.3.0"


def _dedupe_events(events: Sequence[AnomalyEvent]) -> List[AnomalyEvent]:
    seen: Set[str] = set()
    out: List[AnomalyEvent] = []
    for ev in events:
        if ev.event_id not in seen:
            seen.add(ev.event_id)
            out.append(ev)
    return out


def _collect_earliest_latest(refs: Sequence[RecommendationEvidenceRef]) -> Tuple[Optional[object], Optional[object]]:
    starts = [r.start_time for r in refs if r.start_time is not None]
    ends = [r.end_time for r in refs if r.end_time is not None]
    return (min(starts) if starts else None, max(ends) if ends else None)


def _measurement_refs(events: Sequence[AnomalyEvent]) -> Tuple[str, ...]:
    refs: Set[str] = set()
    for ev in events:
        if ev.observed_peak is not None:
            refs.add(f"{ev.channel_name}@{ev.observed_peak.timestamp.isoformat()}")
        elif ev.peak_score is not None:
            refs.add(f"{ev.channel_name}:score@{ev.peak_score.timestamp.isoformat()}")
    return tuple(sorted(refs))


class TransformerRuleAdapter(DecisionRuleAdapter):
    """Deterministic rule adapter scoped strictly to distribution transformers."""

    asset_class = "distribution_transformer"
    adapter_version = RULE_VERSION

    def validate_asset_spec(
        self,
        asset_spec: Optional[object],
        asset_id: str,
    ) -> Optional[ProcessingIssue]:
        if asset_spec is None:
            return None
        if not isinstance(asset_spec, TransformerAssetSpec):
            return ProcessingIssue(
                stage="decision_support",
                severity=IssueSeverity.CRITICAL,
                code="ERR_UNSUPPORTED_ASSET_SPEC",
                message=(
                    f"TransformerRuleAdapter requires TransformerAssetSpec or None, "
                    f"got {type(asset_spec).__name__}."
                ),
                field_name="asset_spec",
                timestamp=None,
            )
        if asset_spec.asset_id != asset_id:
            return ProcessingIssue(
                stage="decision_support",
                severity=IssueSeverity.CRITICAL,
                code=ERR_ASSET_ID_MISMATCH,
                message=(
                    f"TransformerAssetSpec.asset_id ({asset_spec.asset_id!r}) does not match "
                    f"pipeline asset_id ({asset_id!r})."
                ),
                field_name="asset_spec.asset_id",
                timestamp=None,
            )
        return None

    def evaluate(
        self,
        input_data: DecisionAssessmentInput,
        context: DecisionContext,
    ) -> Tuple[
        List[DecisionRecommendation],
        Dict[str, DecisionRuleStatus],
        List[str],
        List[ProcessingIssue],
    ]:
        pipe = input_data.pipeline_result
        policy = input_data.policy
        op_ctx = input_data.operational_context
        enabled = set(policy.enabled_actions)
        crit = op_ctx.asset_criticality if op_ctx is not None else None
        is_synth = context.is_synthetic or policy.is_synthetic_preset

        recs: List[DecisionRecommendation] = []
        rule_statuses: Dict[str, DecisionRuleStatus] = {}
        insuff_reasons: List[str] = []
        issues: List[ProcessingIssue] = []

        aa = pipe.anomaly_assessment
        events: List[AnomalyEvent] = []
        if aa is not None:
            raw_events = [e for e in aa.events if isinstance(e, AnomalyEvent)]
            # Guard against mixed-asset events inside AnomalyAssessmentResult
            for ev in raw_events:
                if ev.asset_id != context.asset_id:
                    issues.append(
                        ProcessingIssue(
                            stage="decision_support",
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_ASSET_ID_MISMATCH,
                            message=(
                                f"AnomalyEvent {ev.event_id!r} belongs to asset {ev.asset_id!r}, "
                                f"expected {context.asset_id!r}."
                            ),
                            field_name="anomaly_assessment.events",
                            timestamp=ev.start_time,
                        )
                    )
                    return [], {
                        "TX_ASSET_GUARD": DecisionRuleStatus(
                            rule_id="TX_ASSET_GUARD",
                            rule_version=RULE_VERSION,
                            status=EvaluationStatus.FAILED_CLOSED,
                            evaluated_items=len(raw_events),
                            emitted_recommendations=0,
                            reason="Mixed asset identities detected in anomaly_assessment.events.",
                        )
                    }, ["Mixed asset identities in anomaly events."], issues
            events = _dedupe_events(raw_events)

        def _base_missing_info() -> List[str]:
            missing: List[str] = []
            if op_ctx is None or op_ctx.asset_criticality is None:
                missing.append("Asset criticality tier not supplied.")
            if op_ctx is None or not op_ctx.has_maintenance_history:
                missing.append("Maintenance and inspection history not supplied.")
            if input_data.asset_spec is None:
                missing.append("TransformerAssetSpec nameplate metadata not attached.")
            return missing

        # ------------------------------------------------------------------
        # Rule TX_DQ_01 — DATA_QUALITY_INVESTIGATION
        # ------------------------------------------------------------------
        dq_events = [e for e in events if e.attribution == AnomalyAttribution.DATA_QUALITY_OBSERVATION]
        upstream_dq_issues = [
            iss for iss in pipe.issues
            if iss.stage in ("ingestion", "validation") and iss.severity in (IssueSeverity.CRITICAL, IssueSeverity.WARNING)
        ]
        if RecommendationActionType.DATA_QUALITY_INVESTIGATION not in enabled:
            rule_statuses["TX_DQ_01"] = DecisionRuleStatus(
                rule_id="TX_DQ_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=len(dq_events) + len(upstream_dq_issues),
                emitted_recommendations=0,
                reason="DATA_QUALITY_INVESTIGATION disabled by policy.",
            )
        else:
            emitted = 0
            dq_by_ch: Dict[str, List[AnomalyEvent]] = {}
            for ev in dq_events:
                dq_by_ch.setdefault(ev.channel_name, []).append(ev)
            for ch, ch_events in sorted(dq_by_ch.items()):
                refs = tuple(evidence_ref_from_event(e) for e in ch_events)
                start_t, end_t = _collect_earliest_latest(refs)
                q = worst_quality(r.quality for r in refs)
                evi = weakest_evidence(r.evidence for r in refs)
                base_prio = (
                    RecommendationPriorityBand.MEDIUM
                    if any(e.severity == IssueSeverity.CRITICAL for e in ch_events) or q in UNUSABLE_FOR_PHYSICAL_ACTION
                    else RecommendationPriorityBand.LOW
                )
                prio = resolve_priority("TX_DQ_01", base_prio, policy)
                recs.append(
                    DecisionRecommendation(
                        asset_id=context.asset_id,
                        asset_class=self.asset_class,
                        action_type=RecommendationActionType.DATA_QUALITY_INVESTIGATION,
                        priority=prio,
                        title=f"Investigate telemetry data quality on {ch}",
                        explanation=(
                            f"Observed {len(ch_events)} data-quality observation(s) on channel '{ch}' "
                            f"(worst quality: {q.value}). Verify meter communications, timestamp "
                            f"alignment, or sensor calibration. This does not indicate an equipment defect."
                        ),
                        rule_id="TX_DQ_01",
                        rule_version=RULE_VERSION,
                        policy_id=policy.policy_id,
                        policy_digest=context.policy_digest,
                        run_id=context.run_id,
                        quality=q,
                        evidence=evi,
                        execution_timestamp=context.execution_timestamp,
                        anchor_start_time=start_t,  # type: ignore[arg-type]
                        end_time=end_t,  # type: ignore[arg-type]
                        primary_channels=(ch,),
                        evidence_refs=refs,
                        source_event_ids=tuple(e.event_id for e in ch_events),
                        source_measurement_refs=_measurement_refs(ch_events),
                        limitations=(
                            "Data-quality diagnostics reflect telemetry integrity only, not physical transformer condition.",
                        ),
                        missing_information=tuple(_base_missing_info()),
                        alternative_explanations=(
                            "Communication outage, AMI head-end retry delay, or meter configuration change.",
                        ),
                        suggested_review_role="instrumentation_tech",
                        is_synthetic=is_synth,
                    )
                )
                emitted += 1
            if not dq_events and upstream_dq_issues:
                refs = tuple(evidence_ref_from_issue(i) for i in upstream_dq_issues[:20])
                start_t, end_t = _collect_earliest_latest(refs)
                q = worst_quality(r.quality for r in refs)
                evi = weakest_evidence(r.evidence for r in refs)
                base_prio = (
                    RecommendationPriorityBand.MEDIUM
                    if any(i.severity == IssueSeverity.CRITICAL for i in upstream_dq_issues)
                    else RecommendationPriorityBand.LOW
                )
                recs.append(
                    DecisionRecommendation(
                        asset_id=context.asset_id,
                        asset_class=self.asset_class,
                        action_type=RecommendationActionType.DATA_QUALITY_INVESTIGATION,
                        priority=resolve_priority("TX_DQ_01", base_prio, policy),
                        title="Investigate upstream telemetry ingestion/validation issues",
                        explanation=(
                            f"Upstream ingestion/validation reported {len(upstream_dq_issues)} issue(s) "
                            f"affecting asset '{context.asset_id}'. Review raw meter payloads and data hygiene."
                        ),
                        rule_id="TX_DQ_01",
                        rule_version=RULE_VERSION,
                        policy_id=policy.policy_id,
                        policy_digest=context.policy_digest,
                        run_id=context.run_id,
                        quality=q,
                        evidence=evi,
                        execution_timestamp=context.execution_timestamp,
                        anchor_start_time=start_t,  # type: ignore[arg-type]
                        end_time=end_t,  # type: ignore[arg-type]
                        primary_channels=tuple(sorted({i.field_name for i in upstream_dq_issues if i.field_name})),
                        evidence_refs=refs,
                        limitations=("Upstream telemetry issues may suppress downstream physical screening.",),
                        missing_information=tuple(_base_missing_info()),
                        alternative_explanations=("Malformed export schema or missing sensor channels.",),
                        suggested_review_role="instrumentation_tech",
                        is_synthetic=is_synth,
                    )
                )
                emitted += 1
            rule_statuses["TX_DQ_01"] = DecisionRuleStatus(
                rule_id="TX_DQ_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(dq_events) + len(upstream_dq_issues),
                emitted_recommendations=emitted,
            )

        # ------------------------------------------------------------------
        # Rule TX_MV_01 — MEASUREMENT_VERIFICATION (M3 consistency)
        # ------------------------------------------------------------------
        mv_events = [e for e in events if e.attribution == AnomalyAttribution.MEASUREMENT_INCONSISTENCY]
        if RecommendationActionType.MEASUREMENT_VERIFICATION not in enabled:
            rule_statuses["TX_MV_01"] = DecisionRuleStatus(
                rule_id="TX_MV_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=len(mv_events),
                emitted_recommendations=0,
                reason="MEASUREMENT_VERIFICATION disabled by policy.",
            )
        else:
            emitted = 0
            mv_by_ch: Dict[str, List[AnomalyEvent]] = {}
            for ev in mv_events:
                mv_by_ch.setdefault(ev.channel_name, []).append(ev)
            for ch, ch_events in sorted(mv_by_ch.items()):
                refs = tuple(evidence_ref_from_event(e) for e in ch_events)
                start_t, end_t = _collect_earliest_latest(refs)
                q = worst_quality(r.quality for r in refs)
                evi = weakest_evidence(r.evidence for r in refs)
                base_prio = (
                    RecommendationPriorityBand.MEDIUM
                    if any(e.severity == IssueSeverity.CRITICAL for e in ch_events)
                    else RecommendationPriorityBand.LOW
                )
                recs.append(
                    DecisionRecommendation(
                        asset_id=context.asset_id,
                        asset_class=self.asset_class,
                        action_type=RecommendationActionType.MEASUREMENT_VERIFICATION,
                        priority=resolve_priority("TX_MV_01", base_prio, policy),
                        title=f"Verify electrical metering consistency on {ch}",
                        explanation=(
                            f"Cross-channel electrical consistency deviation detected on '{ch}' across "
                            f"{len(ch_events)} event(s). Verify CT/PT wiring, metering ratios, and "
                            f"power-factor sign conventions before drawing equipment conclusions."
                        ),
                        rule_id="TX_MV_01",
                        rule_version=RULE_VERSION,
                        policy_id=policy.policy_id,
                        policy_digest=context.policy_digest,
                        run_id=context.run_id,
                        quality=q,
                        evidence=evi,
                        execution_timestamp=context.execution_timestamp,
                        anchor_start_time=start_t,  # type: ignore[arg-type]
                        end_time=end_t,  # type: ignore[arg-type]
                        primary_channels=(ch,),
                        evidence_refs=refs,
                        source_event_ids=tuple(e.event_id for e in ch_events),
                        source_measurement_refs=_measurement_refs(ch_events),
                        limitations=(
                            "Harmonic distortion power is unmetered; S_meas != S_calc does not unambiguously indicate meter or transformer failure.",
                        ),
                        missing_information=tuple(_base_missing_info() + ["Harmonic distortion (THD/D) metering not supplied."]),
                        alternative_explanations=(
                            "Unmetered harmonic distortion power.",
                            "Asymmetric interval averaging between kW, kVAR, and kVA registers.",
                            "CT/PT ratio mismatch or phase swap.",
                        ),
                        suggested_review_role="instrumentation_tech",
                        is_synthetic=is_synth,
                    )
                )
                emitted += 1
            rule_statuses["TX_MV_01"] = DecisionRuleStatus(
                rule_id="TX_MV_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(mv_events),
                emitted_recommendations=emitted,
            )

        # Qualifying non-DQ, non-inconsistency events grouped by (category, channel)
        qualifying = [
            e for e in events
            if e.attribution not in (
                AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                AnomalyAttribution.MEASUREMENT_INCONSISTENCY,
            )
        ]

        # ------------------------------------------------------------------
        # Rule TX_MON_01 — INCREASED_MONITORING (isolated / suspect / transient)
        # Rule TX_ENG_01 — ENGINEERING_REVIEW (persistent / residual / drift / imbalance)
        # ------------------------------------------------------------------
        eng_candidates: Dict[Tuple[str, str], List[AnomalyEvent]] = {}
        mon_candidates: Dict[Tuple[str, str], List[AnomalyEvent]] = {}
        corroborable_events: List[AnomalyEvent] = []
        excluded_by_quality: List[Tuple[AnomalyEvent, str]] = []

        for ev in qualifying:
            if ev.quality in UNUSABLE_FOR_PHYSICAL_ACTION:
                excluded_by_quality.append(
                    (ev, f"quality={ev.quality.value} is unusable for physical action eligibility")
                )
                continue
            if ev.quality == MeasurementQuality.SUSPECT and not policy.include_suspect_in_monitoring:
                excluded_by_quality.append(
                    (ev, "quality=SUSPECT excluded because policy.include_suspect_in_monitoring=False")
                )
                continue
            key = (ev.category.value, ev.channel_name)
            is_suspect_only = ev.quality == MeasurementQuality.SUSPECT
            is_persistent = ev.duration_seconds >= policy.min_persistence_seconds_for_engineering_review
            is_model_residual = ev.attribution == AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION
            is_drift = ev.attribution == AnomalyAttribution.DRIFT_OBSERVATION
            is_imbalance = ev.category == AnomalyCategory.PHASE_IMBALANCE

            if is_suspect_only:
                mon_candidates.setdefault(key, []).append(ev)
            elif is_persistent or is_model_residual or is_drift or is_imbalance:
                eng_candidates.setdefault(key, []).append(ev)
                if not is_drift and ev.quality == MeasurementQuality.GOOD:
                    corroborable_events.append(ev)
            else:
                mon_candidates.setdefault(key, []).append(ev)
                if ev.quality == MeasurementQuality.GOOD:
                    corroborable_events.append(ev)

        # H-01A: Excluded qualifying events must never disappear silently.
        for ev, excl_reason in excluded_by_quality:
            insuff_reasons.append(
                f"Observed {ev.severity.value} event {ev.event_id} ({ev.detector_id} on '{ev.channel_name}', "
                f"evidence={ev.evidence.value}, quality={ev.quality.value}) was excluded from "
                f"recommendation eligibility: {excl_reason}."
            )
            issues.append(
                ProcessingIssue(
                    stage="decision_support",
                    severity=IssueSeverity.WARNING if ev.severity == IssueSeverity.CRITICAL else IssueSeverity.INFO,
                    code="WARN_EVENT_EXCLUDED_BY_QUALITY_GATE",
                    message=(
                        f"Event {ev.event_id} ({ev.detector_id} / {ev.channel_name}, "
                        f"severity={ev.severity.value}, quality={ev.quality.value}, evidence={ev.evidence.value}) "
                        f"excluded: {excl_reason}."
                    ),
                    field_name=ev.channel_name,
                    timestamp=ev.start_time,
                )
            )

        # Promote repeated isolated events on the same (category, channel) into engineering review
        for key in list(mon_candidates.keys()):
            group = mon_candidates[key]
            total_dur = sum(e.duration_seconds for e in group)
            all_good = all(e.quality == MeasurementQuality.GOOD for e in group)
            if all_good and (len(group) >= 2 and total_dur >= policy.min_persistence_seconds_for_engineering_review):
                eng_candidates.setdefault(key, []).extend(mon_candidates.pop(key))

        # Emit TX_MON_01
        if RecommendationActionType.INCREASED_MONITORING not in enabled:
            rule_statuses["TX_MON_01"] = DecisionRuleStatus(
                rule_id="TX_MON_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=sum(len(v) for v in mon_candidates.values()),
                emitted_recommendations=0,
                reason="INCREASED_MONITORING disabled by policy.",
            )
        else:
            emitted = 0
            for (cat, ch), group in sorted(mon_candidates.items()):
                refs = tuple(evidence_ref_from_event(e) for e in group)
                start_t, end_t = _collect_earliest_latest(refs)
                q = worst_quality(r.quality for r in refs)
                evi = weakest_evidence(r.evidence for r in refs)
                base_prio = (
                    RecommendationPriorityBand.MEDIUM
                    if any(e.severity == IssueSeverity.CRITICAL for e in group)
                    else RecommendationPriorityBand.LOW
                )
                prio = escalate_priority_for_criticality(
                    resolve_priority("TX_MON_01", base_prio, policy), crit
                )
                alt = sorted({a for e in group for a in e.alternative_explanations})
                lims = sorted({l for e in group for l in e.limitations})
                if not lims:
                    lims = ["Transient or suspect screening observation only; insufficient to warrant maintenance action."]
                recs.append(
                    DecisionRecommendation(
                        asset_id=context.asset_id,
                        asset_class=self.asset_class,
                        action_type=RecommendationActionType.INCREASED_MONITORING,
                        priority=prio,
                        title=f"Increase monitoring for {cat.lower().replace('_', ' ')} on {ch}",
                        explanation=(
                            f"Observed {len(group)} isolated or suspect {cat} observation(s) on '{ch}' "
                            f"(evidence={evi.value}, quality={q.value}). Continue monitoring for "
                            f"persistence or corroborating signals before scheduling engineering action."
                        ),
                        rule_id="TX_MON_01",
                        rule_version=RULE_VERSION,
                        policy_id=policy.policy_id,
                        policy_digest=context.policy_digest,
                        run_id=context.run_id,
                        quality=q,
                        evidence=evi,
                        execution_timestamp=context.execution_timestamp,
                        anchor_start_time=start_t,  # type: ignore[arg-type]
                        end_time=end_t,  # type: ignore[arg-type]
                        primary_channels=(ch,),
                        evidence_refs=refs,
                        source_event_ids=tuple(e.event_id for e in group),
                        source_measurement_refs=_measurement_refs(group),
                        limitations=tuple(lims),
                        missing_information=tuple(_base_missing_info()),
                        alternative_explanations=tuple(alt),
                        suggested_review_role="electrical_engineer",
                        is_synthetic=is_synth,
                    )
                )
                emitted += 1
            rule_statuses["TX_MON_01"] = DecisionRuleStatus(
                rule_id="TX_MON_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=sum(len(v) for v in mon_candidates.values()),
                emitted_recommendations=emitted,
            )

        # Emit TX_ENG_01
        if RecommendationActionType.ENGINEERING_REVIEW not in enabled:
            rule_statuses["TX_ENG_01"] = DecisionRuleStatus(
                rule_id="TX_ENG_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=sum(len(v) for v in eng_candidates.values()),
                emitted_recommendations=0,
                reason="ENGINEERING_REVIEW disabled by policy.",
            )
        else:
            emitted = 0
            for (cat, ch), group in sorted(eng_candidates.items()):
                refs = tuple(evidence_ref_from_event(e) for e in group)
                start_t, end_t = _collect_earliest_latest(refs)
                q = worst_quality(r.quality for r in refs)
                evi = weakest_evidence(r.evidence for r in refs)
                has_crit = any(e.severity == IssueSeverity.CRITICAL for e in group)
                is_pure_inferred = evi == EvidenceClassification.INFERRED
                if has_crit and not is_pure_inferred and q == MeasurementQuality.GOOD:
                    base_prio = RecommendationPriorityBand.HIGH
                else:
                    base_prio = RecommendationPriorityBand.MEDIUM
                prio = escalate_priority_for_criticality(
                    resolve_priority("TX_ENG_01", base_prio, policy), crit
                )
                alt = sorted({a for e in group for a in e.alternative_explanations})
                lims = sorted({l for e in group for l in e.limitations})
                extra_note = ""
                if any(e.attribution == AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION for e in group):
                    extra_note = (
                        " Note: compares MEASURED temperature against teacher-forced "
                        "ONE_STEP_AHEAD_PRIOR_STATE MODELED reference (slow cumulative offset drift may be damped)."
                    )
                    if not any("one-step-ahead" in l.lower() for l in lims):
                        lims.append(
                            "Teacher-forced ONE_STEP_AHEAD_PRIOR_STATE modeled reference may damp slow cumulative sensor-offset drift and is not independent thermal model validation."
                        )
                elif cat == AnomalyCategory.PHASE_IMBALANCE.value:
                    lims.append(
                        "Phase imbalance metrics reflect measured/calculated electrical asymmetry and do not independently diagnose winding faults."
                    )
                elif any(e.attribution == AnomalyAttribution.DRIFT_OBSERVATION for e in group):
                    lims.append(
                        "Temporal drift is an INFERRED statistical trend only; verify load growth and sensor calibration before intervention."
                    )
                recs.append(
                    DecisionRecommendation(
                        asset_id=context.asset_id,
                        asset_class=self.asset_class,
                        action_type=RecommendationActionType.ENGINEERING_REVIEW,
                        priority=prio,
                        title=f"Engineering review for {cat.lower().replace('_', ' ')} on {ch}",
                        explanation=(
                            f"Persistent or high-interest {cat} observation(s) ({len(group)} event(s)) "
                            f"on '{ch}' (evidence={evi.value}, quality={q.value}) meet policy review "
                            f"criteria.{extra_note} Qualified electrical engineer review is required."
                        ),
                        rule_id="TX_ENG_01",
                        rule_version=RULE_VERSION,
                        policy_id=policy.policy_id,
                        policy_digest=context.policy_digest,
                        run_id=context.run_id,
                        quality=q,
                        evidence=evi,
                        execution_timestamp=context.execution_timestamp,
                        anchor_start_time=start_t,  # type: ignore[arg-type]
                        end_time=end_t,  # type: ignore[arg-type]
                        primary_channels=(ch,),
                        evidence_refs=refs,
                        source_event_ids=tuple(e.event_id for e in group),
                        source_measurement_refs=_measurement_refs(group),
                        limitations=tuple(lims),
                        missing_information=tuple(_base_missing_info()),
                        alternative_explanations=tuple(alt),
                        suggested_review_role="electrical_engineer",
                        is_synthetic=is_synth,
                    )
                )
                emitted += 1
            rule_statuses["TX_ENG_01"] = DecisionRuleStatus(
                rule_id="TX_ENG_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=sum(len(v) for v in eng_candidates.values()),
                emitted_recommendations=emitted,
            )

        # ------------------------------------------------------------------
        # Rule TX_INSP_01 — SITE_INSPECTION_RECOMMENDED (independent corroboration)
        # Stage 5.11 Strict Provenance Rule (conservative, fail-closed):
        # Distinct detector_id or channel_name strings alone NEVER establish
        # independence, and non-null observed_peak/reference_value WITHOUT genuine
        # identifiers does NOT establish measurement provenance.
        # Two events corroborate only if ALL hold:
        #   1. Both have quality=GOOD and evidence not in (INFERRED, UNKNOWN).
        #   2. Both carry at least one genuine non-empty identifier:
        #      sensor_id, source_measurement_ref, source_ref, source_id,
        #      or derived_from_sensor_ids (never synthesized).
        #   3. Distinct detector_id.
        #   4. Distinct physical channel_name.
        #   5. Zero shared explicit source refs and zero shared sensor_id
        #      (including derived_from_sensor_ids) over overlapping windows.
        # Missing or ambiguous provenance fails closed for corroboration without
        # suppressing original anomaly / ENGINEERING_REVIEW recommendations.
        # ------------------------------------------------------------------
        def _windows_overlap(a: AnomalyEvent, b: AnomalyEvent) -> bool:
            return a.start_time <= b.end_time and b.start_time <= a.end_time

        def _extract_source_tokens(ev: AnomalyEvent) -> Tuple[Set[str], Set[str]]:
            sensor_ids: Set[str] = set()
            explicit_refs: Set[str] = set()
            for meas in (ev.observed_peak, ev.reference_value):
                if meas is None:
                    continue
                if isinstance(meas.sensor_id, str) and meas.sensor_id.strip():
                    sensor_ids.add(meas.sensor_id.strip())
                derived = meas.metadata.get("derived_from_sensor_ids")
                if isinstance(derived, (list, tuple)):
                    for item in derived:
                        if isinstance(item, str) and item.strip():
                            sensor_ids.add(item.strip())
                for meta_key in ("source_measurement_ref", "source_ref", "source_id"):
                    val = meas.metadata.get(meta_key)
                    if isinstance(val, str) and val.strip():
                        explicit_refs.add(val.strip())
            return sensor_ids, explicit_refs

        def _has_source_provenance(ev: AnomalyEvent) -> bool:
            sensor_ids, explicit_refs = _extract_source_tokens(ev)
            return bool(sensor_ids or explicit_refs)

        def _is_independent_from(candidate: AnomalyEvent, accepted: Sequence[AnomalyEvent]) -> Tuple[bool, Optional[str]]:
            cand_sensors, cand_refs = _extract_source_tokens(candidate)
            for acc in accepted:
                if candidate.detector_id == acc.detector_id:
                    return False, f"same detector_id ({candidate.detector_id})"
                if candidate.channel_name == acc.channel_name:
                    return False, f"same channel_name ({candidate.channel_name})"
                acc_sensors, acc_refs = _extract_source_tokens(acc)
                shared_refs = cand_refs & acc_refs
                if shared_refs:
                    return False, f"shared source_measurement_ref ({sorted(shared_refs)[0]})"
                shared_sensors = cand_sensors & acc_sensors
                if shared_sensors and _windows_overlap(candidate, acc):
                    return False, f"shared sensor_id ({sorted(shared_sensors)[0]}) over overlapping window"
            return True, None

        physical_non_inferred: List[AnomalyEvent] = []
        missing_prov_events: List[AnomalyEvent] = []
        non_independent_events: List[Tuple[AnomalyEvent, str]] = []

        for ev in sorted(
            corroborable_events,
            key=lambda e: (e.detector_id, e.category.value, e.channel_name, e.start_time, e.event_id),
        ):
            if ev.evidence in (EvidenceClassification.INFERRED, EvidenceClassification.UNKNOWN):
                continue
            if ev.quality != MeasurementQuality.GOOD:
                continue
            if not _has_source_provenance(ev):
                missing_prov_events.append(ev)
                continue
            is_indep, dep_reason = _is_independent_from(ev, physical_non_inferred)
            if not is_indep:
                non_independent_events.append((ev, dep_reason or "shared provenance"))
                continue
            physical_non_inferred.append(ev)

        corrob_detail_notes: List[str] = []
        if missing_prov_events:
            corrob_detail_notes.append(
                f"{len(missing_prov_events)} GOOD event(s) lacked explicit measurement provenance (failed closed for corroboration)"
            )
        if non_independent_events:
            corrob_detail_notes.append(
                f"{len(non_independent_events)} GOOD event(s) were not independently corroborated "
                f"(e.g., {non_independent_events[0][1]})"
            )
        if excluded_by_quality:
            corrob_detail_notes.append(
                f"{len(excluded_by_quality)} qualifying event(s) excluded by quality policy"
            )

        distinct_detectors = {ev.detector_id: ev for ev in physical_non_inferred}

        if RecommendationActionType.SITE_INSPECTION_RECOMMENDED not in enabled:
            rule_statuses["TX_INSP_01"] = DecisionRuleStatus(
                rule_id="TX_INSP_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=0,
                reason="SITE_INSPECTION_RECOMMENDED disabled by policy.",
            )
        elif len(physical_non_inferred) >= policy.min_corroborating_signals_for_inspection:
            refs = tuple(evidence_ref_from_event(e) for e in physical_non_inferred)
            start_t, end_t = _collect_earliest_latest(refs)
            q = worst_quality(r.quality for r in refs)
            evi = weakest_evidence(r.evidence for r in refs)
            channels = tuple(sorted({e.channel_name for e in physical_non_inferred}))
            det_names = ", ".join(sorted(distinct_detectors))
            base_prio = (
                RecommendationPriorityBand.HIGH
                if any(e.severity == IssueSeverity.CRITICAL for e in physical_non_inferred)
                else RecommendationPriorityBand.MEDIUM
            )
            prio = escalate_priority_for_criticality(
                resolve_priority("TX_INSP_01", base_prio, policy), crit
            )
            recs.append(
                DecisionRecommendation(
                    asset_id=context.asset_id,
                    asset_class=self.asset_class,
                    action_type=RecommendationActionType.SITE_INSPECTION_RECOMMENDED,
                    priority=prio,
                    title="Schedule targeted transformer site inspection",
                    explanation=(
                        f"{len(physical_non_inferred)} independent GOOD-quality detector families "
                        f"({det_names}) with distinct channels and measurement provenance observed "
                        f"corroborating signals across {', '.join(channels)}. Recommend targeted "
                        f"visual and diagnostic inspection (e.g., cooling, connections, tap position, "
                        f"loading conditions) by qualified personnel. An anomaly does not establish a physical fault."
                    ),
                    rule_id="TX_INSP_01",
                    rule_version=RULE_VERSION,
                    policy_id=policy.policy_id,
                    policy_digest=context.policy_digest,
                    run_id=context.run_id,
                    quality=q,
                    evidence=evi,
                    execution_timestamp=context.execution_timestamp,
                    anchor_start_time=start_t,  # type: ignore[arg-type]
                    end_time=end_t,  # type: ignore[arg-type]
                    primary_channels=channels,
                    evidence_refs=refs,
                    source_event_ids=tuple(e.event_id for e in physical_non_inferred),
                    source_measurement_refs=_measurement_refs(physical_non_inferred),
                    limitations=(
                        "Corroborated electrical/thermal signals warrant inspection; no physical defect is established from telemetry alone.",
                    ),
                    missing_information=tuple(_base_missing_info() + ["DGA/oil-quality and visual inspection records unavailable."]),
                    alternative_explanations=tuple(
                        sorted({a for e in physical_non_inferred for a in e.alternative_explanations})
                        or ("Temporary operational peak or ambient cooling obstruction.",)
                    ),
                    suggested_review_role="electrical_engineer",
                    is_synthetic=is_synth,
                )
            )
            rule_statuses["TX_INSP_01"] = DecisionRuleStatus(
                rule_id="TX_INSP_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=1,
            )
        else:
            extra_reason = f" ({'; '.join(corrob_detail_notes)})" if corrob_detail_notes else ""
            rule_statuses["TX_INSP_01"] = DecisionRuleStatus(
                rule_id="TX_INSP_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=0,
                reason=(
                    f"Independently corroborated GOOD physical signals ({len(physical_non_inferred)}) "
                    f"below threshold ({policy.min_corroborating_signals_for_inspection}){extra_reason}."
                ),
            )

        # ------------------------------------------------------------------
        # Rule TX_MNT_01 — MAINTENANCE_REVIEW (strictly gated — Decision J4)
        # ------------------------------------------------------------------
        has_customer_ctx = (
            op_ctx is not None
            and (op_ctx.has_maintenance_history or op_ctx.customer_policy_reference is not None)
        )
        if not policy.allow_maintenance_review or RecommendationActionType.MAINTENANCE_REVIEW not in enabled:
            rule_statuses["TX_MNT_01"] = DecisionRuleStatus(
                rule_id="TX_MNT_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=0,
                reason="MAINTENANCE_REVIEW not authorized by DecisionPolicyConfig (J4).",
            )
        elif policy.require_operational_context_for_maintenance_review and not has_customer_ctx:
            rule_statuses["TX_MNT_01"] = DecisionRuleStatus(
                rule_id="TX_MNT_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.INSUFFICIENT_EVIDENCE,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=0,
                reason="Customer operational/maintenance context required before emitting MAINTENANCE_REVIEW.",
            )
            insuff_reasons.append(
                "MAINTENANCE_REVIEW suppressed: explicit operational/maintenance context not supplied."
            )
        elif len(physical_non_inferred) < policy.min_corroborating_signals_for_maintenance_review:
            rule_statuses["TX_MNT_01"] = DecisionRuleStatus(
                rule_id="TX_MNT_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=0,
                reason=(
                    f"Corroborating signals ({len(physical_non_inferred)}) below maintenance-review "
                    f"threshold ({policy.min_corroborating_signals_for_maintenance_review})."
                ),
            )
        else:
            refs = tuple(evidence_ref_from_event(e) for e in physical_non_inferred)
            start_t, end_t = _collect_earliest_latest(refs)
            q = worst_quality(r.quality for r in refs)
            evi = weakest_evidence(r.evidence for r in refs)
            channels = tuple(sorted({e.channel_name for e in physical_non_inferred}))
            prio = escalate_priority_for_criticality(
                resolve_priority("TX_MNT_01", RecommendationPriorityBand.HIGH, policy), crit
            )
            recs.append(
                DecisionRecommendation(
                    asset_id=context.asset_id,
                    asset_class=self.asset_class,
                    action_type=RecommendationActionType.MAINTENANCE_REVIEW,
                    priority=prio,
                    title="Conduct policy-gated maintenance planning review",
                    explanation=(
                        f"Corroborated findings across {len(physical_non_inferred)} GOOD-quality signals "
                        f"({', '.join(channels)}) combined with explicit customer policy/context qualify "
                        f"this asset for maintenance planning review. Human engineering authorization is "
                        f"required before scheduling any outage, repair, or intervention."
                    ),
                    rule_id="TX_MNT_01",
                    rule_version=RULE_VERSION,
                    policy_id=policy.policy_id,
                    policy_digest=context.policy_digest,
                    run_id=context.run_id,
                    quality=q,
                    evidence=evi,
                    execution_timestamp=context.execution_timestamp,
                    anchor_start_time=start_t,  # type: ignore[arg-type]
                    end_time=end_t,  # type: ignore[arg-type]
                    primary_channels=channels,
                    evidence_refs=refs,
                    source_event_ids=tuple(e.event_id for e in physical_non_inferred),
                    source_measurement_refs=_measurement_refs(physical_non_inferred),
                    limitations=(
                        "Decision support for maintenance planning review only; never authorizes switching, shutdown, or uninspected replacement.",
                    ),
                    missing_information=tuple(_base_missing_info()),
                    alternative_explanations=(
                        "Elevated load regime or external thermal/ambient factors requiring engineering verification.",
                    ),
                    suggested_review_role="electrical_engineer",
                    is_synthetic=is_synth,
                )
            )
            rule_statuses["TX_MNT_01"] = DecisionRuleStatus(
                rule_id="TX_MNT_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(physical_non_inferred),
                emitted_recommendations=1,
            )

        # ------------------------------------------------------------------
        # Rule TX_INSUFF_01 — INSUFFICIENT_EVIDENCE (never silently "healthy")
        # ------------------------------------------------------------------
        if aa is None:
            insuff_reasons.append("Anomaly assessment was not executed (anomaly_assessment is None).")
        elif aa.evaluation_status in (
            EvaluationStatus.INSUFFICIENT_EVIDENCE.value,
            EvaluationStatus.FAILED_CLOSED.value,
            EvaluationStatus.SKIPPED_DISABLED.value,
            EvaluationStatus.SKIPPED_MISSING_ASSET_SPEC.value,
            EvaluationStatus.SKIPPED_MISSING_BASELINE.value,
            EvaluationStatus.SKIPPED_MISSING_THERMAL.value,
        ):
            insuff_reasons.append(f"Upstream anomaly assessment status is {aa.evaluation_status}.")
        for stage, st in sorted(pipe.stage_status.items()):
            if st in ("FAILED_CLOSED", "SKIPPED_UPSTREAM_FAILED", "SKIPPED_EMPTY_BATCH"):
                insuff_reasons.append(f"Pipeline stage '{stage}' reported status {st}.")

        if RecommendationActionType.INSUFFICIENT_EVIDENCE not in enabled:
            rule_statuses["TX_INSUFF_01"] = DecisionRuleStatus(
                rule_id="TX_INSUFF_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.SKIPPED_DISABLED,
                evaluated_items=len(insuff_reasons),
                emitted_recommendations=0,
                reason="INSUFFICIENT_EVIDENCE disabled by policy.",
            )
        elif insuff_reasons:
            stage_refs = tuple(
                RecommendationEvidenceRef(
                    source_kind=RecommendationSourceKind.STAGE_STATUS,
                    source_id=f"stage:{stage}",
                    channel_name=stage,
                    quality=MeasurementQuality.MISSING,
                    evidence=EvidenceClassification.UNKNOWN,
                    threshold_applied={"status": st},
                )
                for stage, st in sorted(pipe.stage_status.items())
                if st in ("FAILED_CLOSED", "SKIPPED_UPSTREAM_FAILED", "SKIPPED_EMPTY_BATCH", "SKIPPED_MISSING_CONFIG", "SKIPPED_MISSING_ASSET_SPEC", "INSUFFICIENT_EVIDENCE")
            )
            excl_refs = tuple(evidence_ref_from_event(ev) for ev, _ in excluded_by_quality)
            combined_refs = stage_refs + excl_refs
            q_insuff = worst_quality(r.quality for r in combined_refs) if combined_refs else MeasurementQuality.MISSING
            e_insuff = weakest_evidence(r.evidence for r in combined_refs) if combined_refs else EvidenceClassification.UNKNOWN
            recs.append(
                DecisionRecommendation(
                    asset_id=context.asset_id,
                    asset_class=self.asset_class,
                    action_type=RecommendationActionType.INSUFFICIENT_EVIDENCE,
                    priority=resolve_priority("TX_INSUFF_01", RecommendationPriorityBand.INFO, policy),
                    title="Insufficient evidence for complete transformer screening",
                    explanation=(
                        "Decision assessment cannot establish complete operational screening because: "
                        + " ".join(insuff_reasons)
                        + " Absence of escalation does not indicate normal equipment condition."
                    ),
                    rule_id="TX_INSUFF_01",
                    rule_version=RULE_VERSION,
                    policy_id=policy.policy_id,
                    policy_digest=context.policy_digest,
                    run_id=context.run_id,
                    quality=q_insuff,
                    evidence=e_insuff,
                    execution_timestamp=context.execution_timestamp,
                    anchor_start_time=pipe.time_window_start,
                    end_time=pipe.time_window_end,
                    evidence_refs=combined_refs,
                    source_event_ids=tuple(ev.event_id for ev, _ in excluded_by_quality),
                    limitations=("Missing, skipped, or quality-excluded evidence prevents complete assessment.",),
                    missing_information=tuple(insuff_reasons),
                    suggested_review_role="operations_lead",
                    is_synthetic=is_synth,
                )
            )
            rule_statuses["TX_INSUFF_01"] = DecisionRuleStatus(
                rule_id="TX_INSUFF_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=len(insuff_reasons),
                emitted_recommendations=1,
            )
        else:
            rule_statuses["TX_INSUFF_01"] = DecisionRuleStatus(
                rule_id="TX_INSUFF_01",
                rule_version=RULE_VERSION,
                status=EvaluationStatus.EVALUATED,
                evaluated_items=0,
                emitted_recommendations=0,
            )

        return recs, rule_statuses, insuff_reasons, issues
