"""
GridPulse — Stage 5.2 Decision Support Contract Tests
Verifies strict validation, categorical priority (J1), backward compatibility (J2),
explicit policy enforcement (J3), human-review/safety invariants (J4),
asset-agnostic core (J5), deterministic IDs, and evidence/quality monotonicity.
"""

from datetime import datetime, timedelta, timezone
import unittest

from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    CoolingType,
    EvaluationStatus,
    EvidenceClassification,
    InsulationClass,
    MeasurementQuality,
    WindingMaterial,
)
from scientific.contracts.measurement import Measurement
from scientific.contracts.provenance import ProvenanceMetadata
from scientific.contracts.results import (
    AnomalyAssessmentResult,
    AssetDecisionResult,
    ElectricalFeaturesResult,
    PhaseImbalanceResult,
    ThermalStateResult,
    TransformerLoadingResult,
    ValidationSummary,
)
from scientific.decisions import (
    DecisionAssessmentInput,
    DecisionAssessmentResult,
    DecisionIntelligenceInput,
    DecisionPolicyConfig,
    DecisionRecommendation,
    DecisionRuleCriteria,
    DecisionRuleStatus,
    OperationalContext,
    RecommendationActionType,
    RecommendationEvidenceRef,
    RecommendationPriorityBand,
    RecommendationSourceKind,
    compute_recommendation_id,
)
from scientific.pipeline.contracts import ScientificPipelineResult


def _utc(hour: int = 12, minute: int = 0) -> datetime:
    return datetime(2026, 6, 1, hour, minute, 0, tzinfo=timezone.utc)


def _policy(**overrides) -> DecisionPolicyConfig:
    base = dict(
        policy_id="pol-test",
        policy_version="1.0.0",
        policy_provenance="UNVERIFIED_SYNTHETIC_DEMO",
        enabled_actions=(
            RecommendationActionType.DATA_QUALITY_INVESTIGATION,
            RecommendationActionType.MEASUREMENT_VERIFICATION,
            RecommendationActionType.INCREASED_MONITORING,
            RecommendationActionType.ENGINEERING_REVIEW,
            RecommendationActionType.SITE_INSPECTION_RECOMMENDED,
            RecommendationActionType.INSUFFICIENT_EVIDENCE,
        ),
        min_persistence_seconds_for_engineering_review=900.0,
        min_corroborating_signals_for_inspection=2,
        min_corroborating_signals_for_maintenance_review=2,
        is_synthetic_preset=True,
    )
    base.update(overrides)
    return DecisionPolicyConfig(**base)


def _pipeline_stub(asset_id: str = "TX-SYNTH-01") -> ScientificPipelineResult:
    ts = _utc(10, 0)
    return ScientificPipelineResult(
        run_id="run-" + "a" * 24,
        asset_id=asset_id,
        time_window_start=ts,
        time_window_end=_utc(11, 0),
        pipeline_version="0.1.0",
        provenance=ProvenanceMetadata(
            pipeline_version="0.1.0",
            execution_timestamp=ts,
            telemetry_digest="b" * 64,
            asset_id=asset_id,
        ),
        validation_summary=ValidationSummary(
            total_records=4,
            valid_records=4,
            suspect_records=0,
            bad_records=0,
            missing_records=0,
            dropped_records=0,
        ),
    )


def _evidence_ref(
    *,
    source_id: str = "evt-123",
    evidence: EvidenceClassification = EvidenceClassification.CALCULATED,
    quality: MeasurementQuality = MeasurementQuality.GOOD,
    start_time: datetime | None = None,
) -> RecommendationEvidenceRef:
    return RecommendationEvidenceRef(
        source_kind=RecommendationSourceKind.ANOMALY_EVENT,
        source_id=source_id,
        channel_name="loading_ratio_pu",
        detector_id="M1_EXCURSION",
        method_type="DETERMINISTIC",
        quality=quality,
        evidence=evidence,
        start_time=start_time or _utc(10, 0),
        end_time=_utc(10, 30),
    )


class TestDecisionContractsStage52(unittest.TestCase):
    def test_legacy_contracts_preserved(self) -> None:
        spec = TransformerAssetSpec(
            asset_id="TX-LEG-01",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=415.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )
        criteria = DecisionRuleCriteria()
        self.assertEqual(criteria.critical_risk_threshold, 85.0)
        legacy_input = DecisionIntelligenceInput(
            asset_spec=spec,
            features=ElectricalFeaturesResult(),
            loading=TransformerLoadingResult(),
            thermal=ThermalStateResult(),
            imbalance=PhaseImbalanceResult(),
            anomaly=AnomalyAssessmentResult(),
            operational_limits=OperationalLimits(),
        )
        self.assertIsNone(legacy_input.rule_criteria)
        self.assertFalse(AssetDecisionResult().is_computed)

    def test_policy_requires_explicit_arguments_and_digest_is_deterministic(self) -> None:
        with self.assertRaises(TypeError):
            DecisionPolicyConfig()  # type: ignore[call-arg]
        p1 = _policy()
        p2 = _policy(enabled_actions=tuple(reversed(p1.enabled_actions)))
        self.assertEqual(p1.compute_policy_digest(), p2.compute_policy_digest())
        p3 = _policy(min_persistence_seconds_for_engineering_review=1800.0)
        self.assertNotEqual(p1.compute_policy_digest(), p3.compute_policy_digest())

    def test_policy_rejects_invalid_values(self) -> None:
        with self.assertRaises(ValueError):
            _policy(min_persistence_seconds_for_engineering_review=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            _policy(min_persistence_seconds_for_engineering_review=-1.0)
        with self.assertRaises(ValueError):
            _policy(min_corroborating_signals_for_inspection=1)
        with self.assertRaises(ValueError):
            _policy(is_synthetic_preset=True, is_verified=True)
        with self.assertRaises(ValueError):
            _policy(allow_maintenance_review=True)  # missing MAINTENANCE_REVIEW in enabled_actions
        with self.assertRaises(ValueError):
            _policy(enabled_actions=())

    def test_operational_context_strict_utc_and_criticality(self) -> None:
        with self.assertRaises(ValueError):
            OperationalContext(asset_criticality="CRITICAL")  # missing criticality_source
        with self.assertRaises(ValueError):
            OperationalContext(last_inspection_utc=datetime(2026, 6, 1, 10, 0))  # naive
        with self.assertRaises(ValueError):
            OperationalContext(
                last_maintenance_utc=datetime(2026, 6, 1, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
            )
        ctx = OperationalContext(
            asset_criticality="CRITICAL",
            criticality_source="CUSTOMER_REGISTER",
            has_maintenance_history=True,
            is_synthetic=True,
        )
        self.assertEqual(ctx.asset_criticality, "CRITICAL")

    def test_recommendation_deterministic_id_and_safety_invariants(self) -> None:
        pol = _policy()
        ref = _evidence_ref(evidence=EvidenceClassification.INFERRED, quality=MeasurementQuality.SUSPECT)
        r1 = DecisionRecommendation(
            asset_id="TX-SYNTH-01",
            asset_class="distribution_transformer",
            action_type=RecommendationActionType.INCREASED_MONITORING,
            priority=RecommendationPriorityBand.LOW,
            title="Monitor loading behavior",
            explanation="Repeated screening excursion observed; human review required.",
            rule_id="TX_MON_01",
            rule_version="1.0.0",
            policy_id=pol.policy_id,
            policy_digest=pol.compute_policy_digest(),
            run_id="run-" + "a" * 24,
            quality=MeasurementQuality.SUSPECT,
            evidence=EvidenceClassification.INFERRED,
            execution_timestamp=_utc(12, 0),
            anchor_start_time=_utc(10, 0),
            end_time=_utc(10, 30),
            primary_channels=("loading_ratio_pu",),
            evidence_refs=(ref,),
            source_event_ids=("evt-123",),
            suggested_review_role="electrical_engineer",
        )
        r2 = DecisionRecommendation(
            asset_id="TX-SYNTH-01",
            asset_class="distribution_transformer",
            action_type=RecommendationActionType.INCREASED_MONITORING,
            priority=RecommendationPriorityBand.HIGH,  # mutable field excluded from ID
            title="Monitor loading behavior updated",
            explanation="Extended window still requires human review.",
            rule_id="TX_MON_01",
            rule_version="1.0.0",
            policy_id=pol.policy_id,
            policy_digest=pol.compute_policy_digest(),
            run_id="run-" + "a" * 24,
            quality=MeasurementQuality.SUSPECT,
            evidence=EvidenceClassification.INFERRED,
            execution_timestamp=_utc(12, 15),
            anchor_start_time=_utc(10, 0),
            end_time=_utc(11, 0),
            primary_channels=("loading_ratio_pu",),
            evidence_refs=(ref,),
            source_event_ids=("evt-123",),
            suggested_review_role="electrical_engineer",
        )
        self.assertEqual(r1.recommendation_id, r2.recommendation_id)
        self.assertTrue(r1.recommendation_id.startswith("rec-"))

        # Reject evidence upgrade
        with self.assertRaises(ValueError):
            DecisionRecommendation(
                asset_id="TX-SYNTH-01",
                asset_class="distribution_transformer",
                action_type=RecommendationActionType.INCREASED_MONITORING,
                priority=RecommendationPriorityBand.LOW,
                title="Invalid upgrade",
                explanation="Should fail.",
                rule_id="TX_MON_01",
                rule_version="1.0.0",
                policy_id=pol.policy_id,
                policy_digest=pol.compute_policy_digest(),
                run_id="run-" + "a" * 24,
                quality=MeasurementQuality.SUSPECT,
                evidence=EvidenceClassification.MEASURED,  # stronger than INFERRED!
                execution_timestamp=_utc(12, 0),
                anchor_start_time=_utc(10, 0),
                primary_channels=("loading_ratio_pu",),
                evidence_refs=(ref,),
                suggested_review_role="electrical_engineer",
            )

        # Reject quality upgrade
        with self.assertRaises(ValueError):
            DecisionRecommendation(
                asset_id="TX-SYNTH-01",
                asset_class="distribution_transformer",
                action_type=RecommendationActionType.INCREASED_MONITORING,
                priority=RecommendationPriorityBand.LOW,
                title="Invalid quality upgrade",
                explanation="Should fail.",
                rule_id="TX_MON_01",
                rule_version="1.0.0",
                policy_id=pol.policy_id,
                policy_digest=pol.compute_policy_digest(),
                run_id="run-" + "a" * 24,
                quality=MeasurementQuality.GOOD,  # better than SUSPECT!
                evidence=EvidenceClassification.INFERRED,
                execution_timestamp=_utc(12, 0),
                anchor_start_time=_utc(10, 0),
                primary_channels=("loading_ratio_pu",),
                evidence_refs=(ref,),
                suggested_review_role="electrical_engineer",
            )

        # Reject requires_human_review=False
        with self.assertRaises(ValueError):
            DecisionRecommendation(
                asset_id="TX-SYNTH-01",
                asset_class="distribution_transformer",
                action_type=RecommendationActionType.INCREASED_MONITORING,
                priority=RecommendationPriorityBand.LOW,
                title="No human review",
                explanation="Should fail.",
                rule_id="TX_MON_01",
                rule_version="1.0.0",
                policy_id=pol.policy_id,
                policy_digest=pol.compute_policy_digest(),
                run_id="run-" + "a" * 24,
                quality=MeasurementQuality.SUSPECT,
                evidence=EvidenceClassification.INFERRED,
                execution_timestamp=_utc(12, 0),
                anchor_start_time=_utc(10, 0),
                primary_channels=("loading_ratio_pu",),
                evidence_refs=(ref,),
                suggested_review_role="electrical_engineer",
                requires_human_review=False,
            )

        # Reject prohibited overclaim phrasing
        with self.assertRaises(ValueError):
            DecisionRecommendation(
                asset_id="TX-SYNTH-01",
                asset_class="distribution_transformer",
                action_type=RecommendationActionType.ENGINEERING_REVIEW,
                priority=RecommendationPriorityBand.HIGH,
                title="Bad claim",
                explanation="This is a confirmed fault on the unit.",
                rule_id="TX_MON_01",
                rule_version="1.0.0",
                policy_id=pol.policy_id,
                policy_digest=pol.compute_policy_digest(),
                run_id="run-" + "a" * 24,
                quality=MeasurementQuality.SUSPECT,
                evidence=EvidenceClassification.INFERRED,
                execution_timestamp=_utc(12, 0),
                anchor_start_time=_utc(10, 0),
                primary_channels=("loading_ratio_pu",),
                evidence_refs=(ref,),
                suggested_review_role="electrical_engineer",
            )

    def test_assessment_input_rejects_compact_dict_and_asset_mismatch(self) -> None:
        pipe = _pipeline_stub()
        pol = _policy()
        with self.assertRaises(TypeError):
            DecisionAssessmentInput(pipeline_result=pipe.to_compact_dict(), policy=pol)
        spec_wrong = TransformerAssetSpec(
            asset_id="TX-OTHER",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=415.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )
        with self.assertRaises(ValueError):
            DecisionAssessmentInput(pipeline_result=pipe, policy=pol, asset_spec=spec_wrong)

    def test_assessment_result_serializes_losslessly(self) -> None:
        pol = _policy()
        rec_id = compute_recommendation_id(
            asset_id="TX-SYNTH-01",
            rule_id="SYS_INSUFF_01",
            action_type=RecommendationActionType.INSUFFICIENT_EVIDENCE,
            primary_channels=(),
            anchor_start_time=None,
        )
        rec = DecisionRecommendation(
            recommendation_id=rec_id,
            asset_id="TX-SYNTH-01",
            asset_class="distribution_transformer",
            action_type=RecommendationActionType.INSUFFICIENT_EVIDENCE,
            priority=RecommendationPriorityBand.INFO,
            title="Insufficient evidence for operational screening",
            explanation="Required upstream anomaly assessment was not executed.",
            rule_id="SYS_INSUFF_01",
            rule_version="1.0.0",
            policy_id=pol.policy_id,
            policy_digest=pol.compute_policy_digest(),
            run_id="run-" + "a" * 24,
            quality=MeasurementQuality.MISSING,
            evidence=EvidenceClassification.UNKNOWN,
            execution_timestamp=_utc(12, 0),
            suggested_review_role="operations_lead",
        )
        res = DecisionAssessmentResult(
            is_computed=True,
            asset_id="TX-SYNTH-01",
            asset_class="distribution_transformer",
            evaluation_status=EvaluationStatus.INSUFFICIENT_EVIDENCE,
            run_id="run-" + "a" * 24,
            policy_id=pol.policy_id,
            policy_version=pol.policy_version,
            policy_digest=pol.compute_policy_digest(),
            execution_timestamp=_utc(12, 0),
            recommendations=(rec,),
            rule_statuses={
                "SYS_INSUFF_01": DecisionRuleStatus(
                    rule_id="SYS_INSUFF_01",
                    rule_version="1.0.0",
                    status=EvaluationStatus.EVALUATED,
                    evaluated_items=1,
                    emitted_recommendations=1,
                )
            },
            insufficient_evidence_reasons=("anomaly_assessment is None",),
        )
        d = res.to_dict()
        self.assertEqual(d["evaluation_status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(len(d["recommendations"]), 1)
        self.assertEqual(d["recommendations"][0]["priority"], "INFO")
        self.assertTrue(d["recommendations"][0]["requires_human_review"])

    def test_stage59_l01_l02_l03_contract_hardening(self) -> None:
        pol = _policy()
        ref = _evidence_ref(source_id="evt-real-1")

        # L-01: last_maintenance_utc contradicts has_maintenance_history=False
        with self.assertRaises(ValueError):
            OperationalContext(
                has_maintenance_history=False,
                last_maintenance_utc=_utc(9, 0),
            )

        # L-02: prohibited phrases rejected in limitations, missing_information, alternative_explanations
        for field_name in ("limitations", "missing_information", "alternative_explanations"):
            with self.assertRaises(ValueError):
                DecisionRecommendation(
                    asset_id="TX-SYNTH-01",
                    asset_class="distribution_transformer",
                    action_type=RecommendationActionType.INCREASED_MONITORING,
                    priority=RecommendationPriorityBand.LOW,
                    title="Safe title",
                    explanation="Safe explanation.",
                    rule_id="TX_MON_01",
                    rule_version="1.0.0",
                    policy_id=pol.policy_id,
                    policy_digest=pol.compute_policy_digest(),
                    run_id="run-" + "a" * 24,
                    quality=MeasurementQuality.GOOD,
                    evidence=EvidenceClassification.CALCULATED,
                    execution_timestamp=_utc(12, 0),
                    anchor_start_time=_utc(10, 0),
                    primary_channels=("loading_ratio_pu",),
                    evidence_refs=(ref,),
                    suggested_review_role="electrical_engineer",
                    **{field_name: ("This is a confirmed fault.",)},
                )

        # L-03: source_event_ids must match actual ANOMALY_EVENT evidence_refs
        with self.assertRaises(ValueError):
            DecisionRecommendation(
                asset_id="TX-SYNTH-01",
                asset_class="distribution_transformer",
                action_type=RecommendationActionType.INCREASED_MONITORING,
                priority=RecommendationPriorityBand.LOW,
                title="Mismatched source event",
                explanation="Should fail lineage check.",
                rule_id="TX_MON_01",
                rule_version="1.0.0",
                policy_id=pol.policy_id,
                policy_digest=pol.compute_policy_digest(),
                run_id="run-" + "a" * 24,
                quality=MeasurementQuality.GOOD,
                evidence=EvidenceClassification.CALCULATED,
                execution_timestamp=_utc(12, 0),
                anchor_start_time=_utc(10, 0),
                primary_channels=("loading_ratio_pu",),
                evidence_refs=(ref,),
                source_event_ids=("evt-unreferenced",),
                suggested_review_role="electrical_engineer",
            )


if __name__ == "__main__":
    unittest.main()
