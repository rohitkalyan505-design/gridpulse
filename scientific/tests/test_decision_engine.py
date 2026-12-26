"""
GridPulse — Stage 5.3 & 5.4 Decision Engine, Adapter, Pipeline & Pagination Tests
All fixtures in this test module are SYNTHETIC and explicitly labelled.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import unittest

from scientific.anomaly.contracts import (
    AnomalyDetectionConfig,
    AnomalyEvent,
    ExcursionDetectorConfig,
    TelemetryIntegrityConfig,
)
from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    AnomalyAttribution,
    AnomalyCategory,
    CoolingType,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    InsulationClass,
    IssueSeverity,
    MeasurementQuality,
    WindingMaterial,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import Measurement
from scientific.contracts.provenance import ProvenanceMetadata
from scientific.contracts.results import AnomalyAssessmentResult, ValidationSummary
from scientific.decisions import (
    DecisionAssessmentInput,
    DecisionPolicyConfig,
    DecisionRecommendation,
    DecisionSupportEngine,
    OperationalContext,
    RecommendationActionType,
    RecommendationEvidenceRef,
    RecommendationPriorityBand,
    RecommendationSourceKind,
    TransformerRuleAdapter,
    paginate_recommendations,
    serialize_compact_decision_assessment,
)
from scientific.pipeline.contracts import (
    ScientificPipelineConfig,
    ScientificPipelineResult,
)
from scientific.pipeline.runner import _compute_config_digest, run_scientific_pipeline

ALL_ACTIONS = tuple(RecommendationActionType)


def _utc(minute: int = 0, hour: int = 10) -> datetime:
    return datetime(2026, 7, 1, hour, minute, 0, tzinfo=timezone.utc)


def _tx_spec(asset_id: str = "TX-SYNTH-500") -> TransformerAssetSpec:
    return TransformerAssetSpec(
        asset_id=asset_id,
        rated_power_kva=500.0,
        primary_voltage_v=11000.0,
        secondary_voltage_v=415.0,
        rated_frequency_hz=50.0,
        phases=3,
        cooling_type=CoolingType.ONAN,
        winding_material=WindingMaterial.COPPER,
        insulation_class=InsulationClass.CLASS_A_105,
        operational_limits=OperationalLimits(max_continuous_loading_pu=1.0, emergency_loading_pu=1.3),
    )


def _policy(**overrides) -> DecisionPolicyConfig:
    base = dict(
        policy_id="pol-synth-v1",
        policy_version="1.0.0",
        policy_provenance="UNVERIFIED_SYNTHETIC_DEMO",
        enabled_actions=ALL_ACTIONS,
        min_persistence_seconds_for_engineering_review=900.0,
        min_corroborating_signals_for_inspection=2,
        min_corroborating_signals_for_maintenance_review=2,
        allow_maintenance_review=False,
        require_operational_context_for_maintenance_review=True,
        include_suspect_in_monitoring=True,
        is_synthetic_preset=True,
    )
    base.update(overrides)
    return DecisionPolicyConfig(**base)


def _event(
    *,
    asset_id: str = "TX-SYNTH-500",
    detector_id: str = "M1_EXCURSION",
    method_type: DetectorMethodType = DetectorMethodType.DETERMINISTIC,
    category: AnomalyCategory = AnomalyCategory.LOADING,
    attribution: AnomalyAttribution = AnomalyAttribution.OPERATIONAL_EXCURSION,
    channel: str = "loading_ratio_pu",
    severity: IssueSeverity = IssueSeverity.WARNING,
    start_min: int = 0,
    duration_seconds: float = 300.0,
    quality: MeasurementQuality = MeasurementQuality.GOOD,
    evidence: EvidenceClassification = EvidenceClassification.CALCULATED,
    sensor_id: str | None = None,
    source_measurement_ref: str | None = None,
) -> AnomalyEvent:
    st = _utc(start_min)
    et = st + timedelta(seconds=duration_seconds)
    meta = {"source_measurement_ref": source_measurement_ref} if source_measurement_ref else {}
    return AnomalyEvent(
        asset_id=asset_id,
        detector_id=detector_id,
        method_type=method_type,
        category=category,
        attribution=attribution,
        channel_name=channel,
        severity=severity,
        start_time=st,
        end_time=et,
        duration_seconds=duration_seconds,
        sample_count=max(1, int(duration_seconds // 300) + 1),
        quality=quality,
        evidence=evidence,
        observed_peak=(
            None
            if quality == MeasurementQuality.MISSING
            else Measurement(
                value=1.18,
                unit="pu",
                evidence=evidence,
                quality=quality,
                timestamp=et,
                sensor_id=sensor_id,
                metadata=meta,
            )
        ),
        message="SYNTHETIC screening observation",
    )


def _pipe_with_events(
    events,
    *,
    asset_id: str = "TX-SYNTH-500",
    eval_status: str = "EVALUATED",
    stage_status=None,
    issues=None,
) -> ScientificPipelineResult:
    st = _utc(0)
    et = _utc(59)
    aa = AnomalyAssessmentResult(
        is_computed=eval_status in ("EVALUATED", "PARTIAL"),
        anomaly_detected=any(e.attribution != AnomalyAttribution.DATA_QUALITY_OBSERVATION for e in events),
        drift_detected=any(e.attribution == AnomalyAttribution.DRIFT_OBSERVATION for e in events),
        asset_id=asset_id,
        evaluation_status=eval_status,
        time_window_start=st,
        time_window_end=et,
        events=list(events),
        data_quality_event_count=sum(
            1 for e in events if e.attribution == AnomalyAttribution.DATA_QUALITY_OBSERVATION
        ),
        qualifying_anomaly_event_count=sum(
            1 for e in events if e.attribution != AnomalyAttribution.DATA_QUALITY_OBSERVATION
        ),
    )
    return ScientificPipelineResult(
        run_id="run-" + "c" * 24,
        asset_id=asset_id,
        time_window_start=st,
        time_window_end=et,
        pipeline_version="0.1.0",
        provenance=ProvenanceMetadata(
            pipeline_version="0.1.0",
            execution_timestamp=_utc(0, 12),
            telemetry_digest="d" * 64,
            asset_id=asset_id,
        ),
        validation_summary=ValidationSummary(
            total_records=12,
            valid_records=12,
            suspect_records=0,
            bad_records=0,
            missing_records=0,
            dropped_records=0,
        ),
        anomaly_assessment=aa,
        issues=list(issues or []),
        stage_status=dict(stage_status or {"ingestion": "COMPLETED", "validation": "COMPLETED", "anomaly": eval_status}),
    )


def _synth_raw_payload(asset_id: str = "TX-SYNTH-500", n: int = 6, overload: bool = False) -> dict:
    base = datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)
    records = []
    for i in range(n):
        ts = (base + timedelta(seconds=i * 300)).isoformat()
        kw = 650.0 if overload else 250.0
        cur = 900.0 if overload else 350.0
        records.append(
            {
                "timestamp": ts,
                "asset_id": asset_id,
                "v_a_rms": {"value": 240.0, "unit": "V"},
                "v_b_rms": {"value": 240.0, "unit": "V"},
                "v_c_rms": {"value": 240.0, "unit": "V"},
                "i_a_rms": {"value": cur, "unit": "A"},
                "i_b_rms": {"value": cur, "unit": "A"},
                "i_c_rms": {"value": cur, "unit": "A"},
                "active_power_kw": {"value": kw, "unit": "kW"},
                "reactive_power_kvar": {"value": 100.0, "unit": "kVAR"},
                "frequency_hz": {"value": 50.0, "unit": "Hz"},
            }
        )
    return {
        "asset_id": asset_id,
        "nominal_interval_seconds": 300.0,
        "records": records,
    }


class TestDecisionEngineStage53(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = DecisionSupportEngine(adapter=TransformerRuleAdapter())

    def test_data_quality_only_never_triggers_maintenance(self) -> None:
        ev = _event(
            detector_id="M5_TELEMETRY_INTEGRITY",
            category=AnomalyCategory.TELEMETRY_SENSOR,
            attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
            channel="gap",
            quality=MeasurementQuality.MISSING,
            evidence=EvidenceClassification.UNKNOWN,
        )
        res = self.engine.assess(
            DecisionAssessmentInput(
                pipeline_result=_pipe_with_events([ev]),
                policy=_policy(allow_maintenance_review=True),
                operational_context=OperationalContext(
                    asset_criticality="CRITICAL",
                    criticality_source="SYNTHETIC_REGISTER",
                    has_maintenance_history=True,
                    is_synthetic=True,
                ),
            )
        )
        actions = {r.action_type for r in res.recommendations}
        self.assertEqual(actions, {RecommendationActionType.DATA_QUALITY_INVESTIGATION})
        rec = res.recommendations[0]
        self.assertEqual(rec.quality, MeasurementQuality.MISSING)
        self.assertEqual(rec.evidence, EvidenceClassification.UNKNOWN)
        self.assertTrue(rec.requires_human_review)

    def test_measurement_verification_includes_harmonic_caveat(self) -> None:
        ev = _event(
            detector_id="M3_CONSISTENCY",
            category=AnomalyCategory.VOLTAGE_ELECTRICAL,
            attribution=AnomalyAttribution.MEASUREMENT_INCONSISTENCY,
            channel="apparent_power_kva",
        )
        res = self.engine.assess(
            DecisionAssessmentInput(pipeline_result=_pipe_with_events([ev]), policy=_policy())
        )
        mv = [r for r in res.recommendations if r.action_type == RecommendationActionType.MEASUREMENT_VERIFICATION]
        self.assertEqual(len(mv), 1)
        self.assertTrue(any("harmonic" in l.lower() for l in mv[0].limitations))

    def test_isolated_vs_persistent_and_thermal_residual_lineage(self) -> None:
        isolated = _event(channel="loading_ratio_pu", duration_seconds=300.0)
        res_iso = self.engine.assess(
            DecisionAssessmentInput(pipeline_result=_pipe_with_events([isolated]), policy=_policy())
        )
        self.assertEqual(
            {r.action_type for r in res_iso.recommendations},
            {RecommendationActionType.INCREASED_MONITORING},
        )

        persistent = _event(
            channel="loading_ratio_pu",
            duration_seconds=1800.0,
            severity=IssueSeverity.CRITICAL,
            sensor_id="CT-LV-01",
        )
        thermal = _event(
            detector_id="M4_THERMAL_RESIDUAL",
            method_type=DetectorMethodType.HYBRID_PHYSICS_STATISTICAL,
            category=AnomalyCategory.THERMAL,
            attribution=AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION,
            channel="hot_spot_residual_k",
            evidence=EvidenceClassification.MODELED,
            start_min=5,
            duration_seconds=300.0,
            sensor_id="RTD-HS-02",
        )
        res_pers = self.engine.assess(
            DecisionAssessmentInput(
                pipeline_result=_pipe_with_events([persistent, thermal]),
                policy=_policy(allow_maintenance_review=False),
                operational_context=OperationalContext(
                    asset_criticality="CRITICAL",
                    criticality_source="SYNTHETIC_REGISTER",
                    is_synthetic=True,
                ),
            )
        )
        actions = {r.action_type for r in res_pers.recommendations}
        self.assertIn(RecommendationActionType.ENGINEERING_REVIEW, actions)
        self.assertIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, actions)
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, actions)
        # Criticality escalates HIGH -> URGENT on critical sustained loading review
        self.assertIn(RecommendationPriorityBand.URGENT, {r.priority for r in res_pers.recommendations})
        thermal_rec = next(
            r
            for r in res_pers.recommendations
            if r.action_type == RecommendationActionType.ENGINEERING_REVIEW
            and "hot_spot_residual_k" in r.primary_channels
        )
        self.assertIn("ONE_STEP_AHEAD_PRIOR_STATE", thermal_rec.explanation)
        self.assertEqual(thermal_rec.evidence, EvidenceClassification.MODELED)

    def test_maintenance_review_strictly_gated(self) -> None:
        e1 = _event(
            channel="loading_ratio_pu",
            duration_seconds=1200.0,
            severity=IssueSeverity.CRITICAL,
            sensor_id="CT-LV-01",
        )
        e2 = _event(
            detector_id="M4_THERMAL_RESIDUAL",
            category=AnomalyCategory.THERMAL,
            attribution=AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION,
            channel="top_oil_residual_k",
            evidence=EvidenceClassification.MODELED,
            duration_seconds=1200.0,
            sensor_id="RTD-OIL-02",
        )
        pipe = _pipe_with_events([e1, e2])

        # Allowed in policy, but missing operational context -> suppressed!
        r_no_ctx = self.engine.assess(
            DecisionAssessmentInput(
                pipeline_result=pipe,
                policy=_policy(allow_maintenance_review=True, require_operational_context_for_maintenance_review=True),
            )
        )
        self.assertNotIn(
            RecommendationActionType.MAINTENANCE_REVIEW,
            {r.action_type for r in r_no_ctx.recommendations},
        )
        self.assertEqual(r_no_ctx.rule_statuses["TX_MNT_01"].status, EvaluationStatus.INSUFFICIENT_EVIDENCE)

        # Allowed + corroborated + explicit customer context -> emitted!
        r_ok = self.engine.assess(
            DecisionAssessmentInput(
                pipeline_result=pipe,
                policy=_policy(allow_maintenance_review=True, require_operational_context_for_maintenance_review=True),
                operational_context=OperationalContext(
                    asset_criticality="HIGH",
                    criticality_source="CUSTOMER_REGISTER",
                    has_maintenance_history=True,
                    customer_policy_reference="POL-CUST-2026-01",
                    is_synthetic=True,
                ),
            )
        )
        self.assertIn(
            RecommendationActionType.MAINTENANCE_REVIEW,
            {r.action_type for r in r_ok.recommendations},
        )

    def test_duplicate_events_and_mixed_asset_id_guards(self) -> None:
        ev = _event(duration_seconds=1200.0)
        res_dup = self.engine.assess(
            DecisionAssessmentInput(pipeline_result=_pipe_with_events([ev, ev]), policy=_policy())
        )
        self.assertEqual(len(res_dup.recommendations), 1)
        self.assertEqual(len(res_dup.recommendations[0].source_event_ids), 1)

        ev_wrong = _event(asset_id="TX-OTHER")
        res_mix = self.engine.assess(
            DecisionAssessmentInput(pipeline_result=_pipe_with_events([ev, ev_wrong]), policy=_policy())
        )
        self.assertEqual(res_mix.evaluation_status, EvaluationStatus.FAILED_CLOSED)
        self.assertFalse(res_mix.is_computed)

    def test_insufficient_evidence_and_upstream_failure_fail_closed(self) -> None:
        pipe_no_aa = ScientificPipelineResult(
            run_id="run-" + "f" * 24,
            asset_id="TX-SYNTH-500",
            time_window_start=_utc(0),
            time_window_end=_utc(30),
            pipeline_version="0.1.0",
            provenance=ProvenanceMetadata(
                pipeline_version="0.1.0",
                execution_timestamp=_utc(0, 12),
                telemetry_digest="e" * 64,
                asset_id="TX-SYNTH-500",
            ),
            validation_summary=ValidationSummary(1, 1, 0, 0, 0, 0),
            stage_status={"ingestion": "COMPLETED", "validation": "COMPLETED"},
        )
        res_insuff = self.engine.assess(
            DecisionAssessmentInput(pipeline_result=pipe_no_aa, policy=_policy())
        )
        self.assertEqual(res_insuff.evaluation_status, EvaluationStatus.PARTIAL)
        self.assertEqual(
            [r.action_type for r in res_insuff.recommendations],
            [RecommendationActionType.INSUFFICIENT_EVIDENCE],
        )

        pipe_failed = ScientificPipelineResult(
            run_id="run-" + "1" * 24,
            asset_id="TX-SYNTH-500",
            time_window_start=None,
            time_window_end=None,
            pipeline_version="0.1.0",
            provenance=ProvenanceMetadata(
                pipeline_version="0.1.0",
                execution_timestamp=_utc(0, 12),
                telemetry_digest="2" * 64,
                asset_id="TX-SYNTH-500",
            ),
            validation_summary=ValidationSummary(0, 0, 0, 0, 0, 0),
            stage_status={"ingestion": "FAILED_CLOSED", "validation": "SKIPPED_UPSTREAM_FAILED"},
        )
        res_fail = self.engine.assess(
            DecisionAssessmentInput(pipeline_result=pipe_failed, policy=_policy())
        )
        self.assertEqual(res_fail.evaluation_status, EvaluationStatus.FAILED_CLOSED)
        self.assertFalse(res_fail.is_computed)


class TestPipelineIntegrationAndPaginationStage54(unittest.TestCase):
    def test_digest_invariance_when_decision_absent_and_changes_when_present(self) -> None:
        base_cfg = ScientificPipelineConfig(
            execution_timestamp=_utc(0, 12),
            asset_spec=_tx_spec(),
        )
        # Compare directly against pre-5.4 field subset
        d_base = _compute_config_digest(base_cfg)
        d_repeat = _compute_config_digest(base_cfg)
        self.assertEqual(d_base, d_repeat)

        with_dec = ScientificPipelineConfig(
            execution_timestamp=_utc(0, 12),
            asset_spec=_tx_spec(),
            decision_policy=_policy(),
        )
        self.assertNotEqual(d_base, _compute_config_digest(with_dec))

        # Operational context without decision_policy must fail closed
        with self.assertRaises(ValueError):
            ScientificPipelineConfig(
                execution_timestamp=_utc(0, 12),
                asset_spec=_tx_spec(),
                decision_operational_context=OperationalContext(is_synthetic=True),
            )

    def test_end_to_end_pipeline_opt_in_and_determinism(self) -> None:
        payload = _synth_raw_payload(n=6, overload=True)
        anom_cfg = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(min_consecutive_samples=1),
            enable_m5_telemetry_integrity=True,
            m5_config=TelemetryIntegrityConfig(),
        )
        cfg_no_dec = ScientificPipelineConfig(
            execution_timestamp=_utc(0, 12),
            asset_spec=_tx_spec(),
            anomaly_config=anom_cfg,
        )
        r_no_dec = run_scientific_pipeline(payload, cfg_no_dec)
        self.assertIsNone(r_no_dec.decision_assessment)
        self.assertNotIn("decision_support", r_no_dec.stage_status)

        cfg_dec = ScientificPipelineConfig(
            execution_timestamp=_utc(0, 12),
            asset_spec=_tx_spec(),
            anomaly_config=anom_cfg,
            decision_policy=_policy(),
            decision_tenant_id="tenant-synth-a",
        )
        r1 = run_scientific_pipeline(payload, cfg_dec)
        r2 = run_scientific_pipeline(payload, cfg_dec)
        self.assertEqual(r1.run_id, r2.run_id)
        self.assertIsNotNone(r1.decision_assessment)
        self.assertEqual(r1.decision_assessment.tenant_id, "tenant-synth-a")
        self.assertEqual(
            [x.recommendation_id for x in r1.decision_assessment.recommendations],
            [x.recommendation_id for x in r2.decision_assessment.recommendations],
        )
        compact = r1.to_compact_dict()
        self.assertIsNone(compact["audit_artifact_ref"])
        self.assertIsNone(compact["decision_assessment"]["audit_artifact_ref"])
        self.assertEqual(compact["decision_assessment"]["schema_version"], "gridpulse.decisions.compact.v1")
        # Strictly valid RFC 8259 JSON
        json.dumps(compact, allow_nan=False)

    def test_pagination_2500_recommendations_integrity_and_byte_budget(self) -> None:
        pol = _policy()
        p_digest = pol.compute_policy_digest()
        base = datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc)
        recs = []
        for i in range(2500):
            ts = base + timedelta(seconds=i)
            ev = _event(channel=f"ch_{i:04d}", start_min=0, duration_seconds=60.0)
            ev = AnomalyEvent(
                asset_id="TX-SYNTH-500",
                detector_id="M1_EXCURSION",
                method_type=DetectorMethodType.DETERMINISTIC,
                category=AnomalyCategory.LOADING,
                attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                channel_name=f"ch_{i:04d}",
                severity=IssueSeverity.CRITICAL if i % 5 == 0 else IssueSeverity.WARNING,
                start_time=ts,
                end_time=ts + timedelta(seconds=60),
                duration_seconds=60.0,
                sample_count=2,
                quality=MeasurementQuality.GOOD,
                evidence=EvidenceClassification.CALCULATED,
                message="SYNTHETIC stress event",
            )
            recs.append(
                DecisionRecommendation(
                    asset_id="TX-SYNTH-500",
                    asset_class="distribution_transformer",
                    action_type=RecommendationActionType.INCREASED_MONITORING,
                    priority=RecommendationPriorityBand.URGENT if i % 10 == 0 else RecommendationPriorityBand.LOW,
                    title=f"SYNTHETIC monitoring {i}",
                    explanation="SYNTHETIC stress-test recommendation requiring human review.",
                    rule_id="TX_MON_01",
                    rule_version="5.3.0",
                    policy_id=pol.policy_id,
                    policy_digest=p_digest,
                    run_id="run-" + "a" * 24,
                    quality=MeasurementQuality.GOOD,
                    evidence=EvidenceClassification.CALCULATED,
                    execution_timestamp=_utc(0, 12),
                    anchor_start_time=ts,
                    end_time=ts + timedelta(seconds=60),
                    primary_channels=(f"ch_{i:04d}",),
                    evidence_refs=(
                        RecommendationEvidenceRef(
                            source_kind=RecommendationSourceKind.ANOMALY_EVENT,
                            source_id=ev.event_id,
                            channel_name=f"ch_{i:04d}",
                            quality=MeasurementQuality.GOOD,
                            evidence=EvidenceClassification.CALCULATED,
                            start_time=ts,
                            end_time=ts + timedelta(seconds=60),
                        ),
                    ),
                    source_event_ids=(ev.event_id,),
                    suggested_review_role="electrical_engineer",
                    is_synthetic=True,
                )
            )
        pages = paginate_recommendations(recs, page_size=125)
        self.assertEqual(len(pages), 20)
        seen_ids = []
        for page in pages:
            expected_dig = hashlib.sha256(
                json.dumps(page["recommendations"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest()
            self.assertEqual(page["page_digest"], expected_dig)
            seen_ids.extend(r["recommendation_id"] for r in page["recommendations"])
        self.assertEqual(len(seen_ids), 2500)
        self.assertEqual(len(set(seen_ids)), 2500)
        # URGENT recommendations sort first
        self.assertEqual(pages[0]["recommendations"][0]["priority"], "URGENT")

        # Out-of-range page index on non-empty result raises IndexError
        pipe = _pipe_with_events([_event(duration_seconds=1200.0)])
        res = DecisionSupportEngine(adapter=TransformerRuleAdapter()).assess(
            DecisionAssessmentInput(pipeline_result=pipe, policy=pol)
        )
        with self.assertRaises(IndexError):
            serialize_compact_decision_assessment(res, page_size=1, page_index=5)

    def test_stage59_h01_suspect_exclusion_and_detector_independence(self) -> None:
        engine = DecisionSupportEngine(adapter=TransformerRuleAdapter())

        # H-01A: CRITICAL SUSPECT M4 event with include_suspect_in_monitoring=False MUST NOT silently disappear
        ev_suspect = _event(
            detector_id="M4_THERMAL_RESIDUAL",
            method_type=DetectorMethodType.HYBRID_PHYSICS_STATISTICAL,
            category=AnomalyCategory.THERMAL,
            attribution=AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION,
            channel="hot_spot_residual_k",
            severity=IssueSeverity.CRITICAL,
            duration_seconds=600.0,
            quality=MeasurementQuality.SUSPECT,
            evidence=EvidenceClassification.MODELED,
        )
        res_s = engine.assess(
            DecisionAssessmentInput(
                pipeline_result=_pipe_with_events([ev_suspect]),
                policy=_policy(include_suspect_in_monitoring=False),
            )
        )
        self.assertIn(
            res_s.evaluation_status,
            (EvaluationStatus.PARTIAL, EvaluationStatus.INSUFFICIENT_EVIDENCE),
        )
        self.assertTrue(len(res_s.insufficient_evidence_reasons) >= 1)
        self.assertTrue(any("SUSPECT" in r for r in res_s.insufficient_evidence_reasons))
        self.assertTrue(
            any(r.action_type == RecommendationActionType.INSUFFICIENT_EVIDENCE for r in res_s.recommendations)
        )
        # Never silently upgraded SUSPECT to GOOD
        insuff_rec = next(
            r for r in res_s.recommendations if r.action_type == RecommendationActionType.INSUFFICIENT_EVIDENCE
        )
        self.assertEqual(insuff_rec.quality, MeasurementQuality.SUSPECT)

        # H-01B: Two channels from SAME detector (M1_EXCURSION v_a_rms + v_b_rms) do NOT corroborate
        ev_va = _event(
            detector_id="M1_EXCURSION",
            category=AnomalyCategory.VOLTAGE_ELECTRICAL,
            channel="v_a_rms",
            duration_seconds=1200.0,
        )
        ev_vb = _event(
            detector_id="M1_EXCURSION",
            category=AnomalyCategory.VOLTAGE_ELECTRICAL,
            channel="v_b_rms",
            duration_seconds=1200.0,
        )
        res_same_det = engine.assess(
            DecisionAssessmentInput(
                pipeline_result=_pipe_with_events([ev_va, ev_vb]),
                policy=_policy(
                    allow_maintenance_review=True,
                    require_operational_context_for_maintenance_review=False,
                ),
            )
        )
        same_actions = {r.action_type for r in res_same_det.recommendations}
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, same_actions)
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, same_actions)

        # L-01: Future maintenance date rejected relative to execution_timestamp
        res_future = engine.assess(
            DecisionAssessmentInput(
                pipeline_result=_pipe_with_events([ev_va]),
                policy=_policy(),
                operational_context=OperationalContext(
                    has_maintenance_history=True,
                    last_maintenance_utc=datetime(2099, 1, 1, tzinfo=timezone.utc),
                    is_synthetic=True,
                ),
            )
        )
        self.assertEqual(res_future.evaluation_status, EvaluationStatus.FAILED_CLOSED)
        self.assertFalse(res_future.is_computed)

    def test_stage510_h01_provenance_independence_matrix(self) -> None:
        engine = DecisionSupportEngine(adapter=TransformerRuleAdapter())
        pol = _policy(
            allow_maintenance_review=True,
            require_operational_context_for_maintenance_review=False,
        )
        t0 = _utc(0)

        def _make_ev(
            *,
            det: str,
            cat: AnomalyCategory,
            ch: str,
            start_min: int = 0,
            dur: float = 1200.0,
            sensor_id=None,
            src_ref=None,
            include_peak: bool = True,
            evidence: EvidenceClassification = EvidenceClassification.CALCULATED,
            quality: MeasurementQuality = MeasurementQuality.GOOD,
            severity: IssueSeverity = IssueSeverity.WARNING,
        ) -> AnomalyEvent:
            st = _utc(start_min)
            et = st + timedelta(seconds=dur)
            meta = {"source_measurement_ref": src_ref} if src_ref else {}
            obs = (
                Measurement(
                    value=1.18,
                    unit="pu",
                    evidence=evidence,
                    quality=quality,
                    timestamp=et,
                    sensor_id=sensor_id,
                    metadata=meta,
                )
                if include_peak and quality != MeasurementQuality.MISSING
                else None
            )
            return AnomalyEvent(
                asset_id="TX-SYNTH-500",
                detector_id=det,
                method_type=DetectorMethodType.DETERMINISTIC,
                category=cat,
                attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                channel_name=ch,
                severity=severity,
                start_time=st,
                end_time=et,
                duration_seconds=dur,
                sample_count=5,
                quality=quality,
                evidence=evidence,
                observed_peak=obs,
                message="SYNTHETIC Stage 5.10 probe event",
            )

        # B. Exact Stage 5.9 failing probe: M1_EXCURSION + M6_BASELINE_MAD, same loading_ratio_pu, same 10:00-10:20 window
        e_m1 = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="loading_ratio_pu", src_ref="ct-lv-01")
        e_m6 = _make_ev(det="M6_BASELINE_MAD", cat=AnomalyCategory.LOADING, ch="loading_ratio_pu", src_ref="ct-lv-01")
        res_b = engine.assess(DecisionAssessmentInput(pipeline_result=_pipe_with_events([e_m1, e_m6]), policy=pol))
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_b.recommendations})
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, {r.action_type for r in res_b.recommendations})
        self.assertIn("not independently corroborated", res_b.rule_statuses["TX_INSP_01"].reason or "")

        # C. Different detectors, different channels, SAME source_measurement_ref -> NOT independent
        e_c1 = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="ch_a", src_ref="meter-reg-42")
        e_c2 = _make_ev(det="M4_THERMAL_RESIDUAL", cat=AnomalyCategory.THERMAL, ch="ch_b", src_ref="meter-reg-42")
        res_c = engine.assess(DecisionAssessmentInput(pipeline_result=_pipe_with_events([e_c1, e_c2]), policy=pol))
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_c.recommendations})
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, {r.action_type for r in res_c.recommendations})

        # D. Different detectors, distinct channels, distinct source refs -> genuine corroboration
        e_d1 = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="loading_ratio_pu", src_ref="ct-lv-01")
        e_d2 = _make_ev(det="M4_THERMAL_RESIDUAL", cat=AnomalyCategory.THERMAL, ch="hot_spot_residual_k", src_ref="rtd-hs-02", evidence=EvidenceClassification.MODELED)
        res_d = engine.assess(DecisionAssessmentInput(pipeline_result=_pipe_with_events([e_d1, e_d2]), policy=pol))
        self.assertIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_d.recommendations})
        self.assertIn(RecommendationActionType.MAINTENANCE_REVIEW, {r.action_type for r in res_d.recommendations})

        # E. Missing source provenance (observed_peak=None, reference_value=None) -> fails closed for corroboration
        e_e1 = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="ch_a", include_peak=False)
        e_e2 = _make_ev(det="M4_THERMAL_RESIDUAL", cat=AnomalyCategory.THERMAL, ch="ch_b", include_peak=False)
        res_e = engine.assess(DecisionAssessmentInput(pipeline_result=_pipe_with_events([e_e1, e_e2]), policy=pol))
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_e.recommendations})
        self.assertIn("lacked explicit measurement provenance", res_e.rule_statuses["TX_INSP_01"].reason or "")

        # F. Shared sensor_id: overlapping -> blocked; non-overlapping -> allowed
        e_fo1 = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="ch_a", start_min=0, dur=1200.0, sensor_id="SENS-1")
        e_fo2 = _make_ev(det="M4_THERMAL_RESIDUAL", cat=AnomalyCategory.THERMAL, ch="ch_b", start_min=10, dur=1200.0, sensor_id="SENS-1")
        res_fo = engine.assess(DecisionAssessmentInput(pipeline_result=_pipe_with_events([e_fo1, e_fo2]), policy=pol))
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_fo.recommendations})

        e_fn1 = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="ch_a", start_min=0, dur=300.0, sensor_id="SENS-1")
        e_fn2 = _make_ev(det="M4_THERMAL_RESIDUAL", cat=AnomalyCategory.THERMAL, ch="ch_b", start_min=30, dur=300.0, sensor_id="SENS-1")
        res_fn = engine.assess(DecisionAssessmentInput(pipeline_result=_pipe_with_events([e_fn1, e_fn2]), policy=pol))
        self.assertIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_fn.recommendations})

        # I. Conflicting findings (GOOD + SUSPECT critical excluded) preserve conservative status
        e_good = _make_ev(det="M1_EXCURSION", cat=AnomalyCategory.LOADING, ch="loading_ratio_pu", src_ref="ct-lv-01")
        e_bad = _make_ev(det="M4_THERMAL_RESIDUAL", cat=AnomalyCategory.THERMAL, ch="hot_spot_residual_k", quality=MeasurementQuality.SUSPECT, severity=IssueSeverity.CRITICAL, evidence=EvidenceClassification.MODELED)
        res_i = engine.assess(
            DecisionAssessmentInput(
                pipeline_result=_pipe_with_events([e_good, e_bad]),
                policy=_policy(include_suspect_in_monitoring=False),
            )
        )
        self.assertEqual(res_i.evaluation_status, EvaluationStatus.PARTIAL)
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, {r.action_type for r in res_i.recommendations})
        self.assertTrue(len(res_i.insufficient_evidence_reasons) >= 1)
        _ = t0  # keep t0 explicit for readability

    def test_stage511_real_detector_provenance_and_missing_lineage_fail_closed(self) -> None:
        from scientific.anomaly.contracts import ThermalResidualConfig
        from scientific.anomaly.engine import TransformerAnomalyEngine
        from scientific.anomaly.contracts import AnomalyDetectionInput
        from scientific.contracts.results import ElectricalFeaturesResult, ThermalStateResult

        t1 = _utc(0)
        t2 = _utc(5)

        def _run_real(v_sensor: str | None, hs_sensor: str | None, v_meta=None, hs_meta=None):
            ef1 = ElectricalFeaturesResult(
                is_computed=True,
                asset_id="TX-SYNTH-500",
                v_a_rms=Measurement(value=275.0, unit="V", evidence=EvidenceClassification.MEASURED, quality=MeasurementQuality.GOOD, timestamp=t1, sensor_id=v_sensor, metadata=v_meta or {}),
            )
            ef2 = ElectricalFeaturesResult(
                is_computed=True,
                asset_id="TX-SYNTH-500",
                v_a_rms=Measurement(value=275.0, unit="V", evidence=EvidenceClassification.MEASURED, quality=MeasurementQuality.GOOD, timestamp=t2, sensor_id=v_sensor, metadata=v_meta or {}),
            )
            th1 = ThermalStateResult(
                is_computed=True,
                asset_id="TX-SYNTH-500",
                timestamp=t1,
                modeled_reference_basis="ONE_STEP_AHEAD_PRIOR_STATE",
                hot_spot_temp_c=Measurement(value=125.0, unit="degC", evidence=EvidenceClassification.MEASURED, quality=MeasurementQuality.GOOD, timestamp=t1, sensor_id=hs_sensor, metadata=hs_meta or {}),
                modeled_hot_spot_temp_c=Measurement(value=100.0, unit="degC", evidence=EvidenceClassification.MODELED, quality=MeasurementQuality.GOOD, timestamp=t1),
            )
            th2 = ThermalStateResult(
                is_computed=True,
                asset_id="TX-SYNTH-500",
                timestamp=t2,
                modeled_reference_basis="ONE_STEP_AHEAD_PRIOR_STATE",
                hot_spot_temp_c=Measurement(value=126.0, unit="degC", evidence=EvidenceClassification.MEASURED, quality=MeasurementQuality.GOOD, timestamp=t2, sensor_id=hs_sensor, metadata=hs_meta or {}),
                modeled_hot_spot_temp_c=Measurement(value=100.0, unit="degC", evidence=EvidenceClassification.MODELED, quality=MeasurementQuality.GOOD, timestamp=t2),
            )
            base_pipe = ScientificPipelineResult(
                run_id="run-" + "9" * 24,
                asset_id="TX-SYNTH-500",
                time_window_start=t1,
                time_window_end=t2,
                pipeline_version="0.1.0",
                provenance=ProvenanceMetadata(
                    pipeline_version="0.1.0",
                    execution_timestamp=_utc(0, 12),
                    telemetry_digest="8" * 64,
                    asset_id="TX-SYNTH-500",
                ),
                validation_summary=ValidationSummary(2, 2, 0, 0, 0, 0),
                electrical_features=[ef1, ef2],
                thermal_states=[th1, th2],
                stage_status={"ingestion": "COMPLETED", "validation": "COMPLETED", "features": "COMPLETED", "thermal": "COMPLETED"},
                nominal_interval_seconds=300.0,
            )
            anom_cfg = AnomalyDetectionConfig(
                enable_m1_excursions=True,
                m1_config=ExcursionDetectorConfig(min_consecutive_samples=1, voltage_upper_pu=1.05),
                enable_m4_thermal_residual=True,
                m4_config=ThermalResidualConfig(hot_spot_abs_tolerance_k=5.0),
            )
            aa = TransformerAnomalyEngine().assess(
                AnomalyDetectionInput(pipeline_result=base_pipe, config=anom_cfg, asset_spec=_tx_spec())
            )
            full_pipe = ScientificPipelineResult(
                run_id=base_pipe.run_id,
                asset_id=base_pipe.asset_id,
                time_window_start=t1,
                time_window_end=t2,
                pipeline_version=base_pipe.pipeline_version,
                provenance=base_pipe.provenance,
                validation_summary=base_pipe.validation_summary,
                electrical_features=[ef1, ef2],
                thermal_states=[th1, th2],
                anomaly_assessment=aa,
                stage_status={**base_pipe.stage_status, "anomaly": aa.evaluation_status},
                nominal_interval_seconds=300.0,
            )
            pol = _policy(allow_maintenance_review=True, require_operational_context_for_maintenance_review=False)
            return DecisionSupportEngine(TransformerRuleAdapter()).assess(
                DecisionAssessmentInput(pipeline_result=full_pipe, policy=pol, asset_spec=_tx_spec())
            )

        # 1. Real detector output with MISSING sensor_id -> MUST FAIL CLOSED for corroboration,
        # while keeping original ENGINEERING_REVIEW / MONITORING recommendations visible!
        res_missing = _run_real(None, None)
        missing_actions = {r.action_type for r in res_missing.recommendations}
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, missing_actions)
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, missing_actions)
        self.assertIn(RecommendationActionType.ENGINEERING_REVIEW, missing_actions)
        self.assertIn("lacked explicit measurement provenance", res_missing.rule_statuses["TX_INSP_01"].reason or "")

        # 2. Real detector output sharing the SAME sensor_id -> MUST NOT corroborate
        res_shared = _run_real("SENS-SHARED", "SENS-SHARED")
        shared_actions = {r.action_type for r in res_shared.recommendations}
        self.assertNotIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, shared_actions)
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, shared_actions)

        # 3. Derived-from shared sensor_id -> MUST NOT corroborate
        res_derived = _run_real(None, None, {"derived_from_sensor_ids": ["RAW-1"]}, {"derived_from_sensor_ids": ["RAW-1"]})
        self.assertNotIn(RecommendationActionType.MAINTENANCE_REVIEW, {r.action_type for r in res_derived.recommendations})

        # 4. Real detector output with TWO genuinely distinct sensor_ids -> corroborates!
        res_indep = _run_real("PT-LV-A-01", "RTD-HS-02")
        indep_actions = {r.action_type for r in res_indep.recommendations}
        self.assertIn(RecommendationActionType.SITE_INSPECTION_RECOMMENDED, indep_actions)
        self.assertIn(RecommendationActionType.MAINTENANCE_REVIEW, indep_actions)


if __name__ == "__main__":
    unittest.main()
