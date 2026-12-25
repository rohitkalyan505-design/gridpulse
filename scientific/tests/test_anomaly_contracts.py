"""
GridPulse — Stage 4.4 Anomaly Detection Contract Foundation Tests
Covers enums, baseline specs (legacy defaults + strict validation), explicit
per-detector threshold configs, strict UTC enforcement, asset identity rules,
stable event IDs (independent of mutable end_time), quality/evidence invariants,
backward-compatible AnomalyAssessmentResult construction/serialization, and
full ScientificPipelineResult requirement on AnomalyDetectionInput.
"""

from datetime import datetime, timedelta, timezone
import json
import unittest

from scientific.anomaly import (
    AnomalyBaselineSpec,
    AnomalyDetectionConfig,
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
    BaselineDetectorConfig,
    ConsistencyDetectorConfig,
    DriftDetectorConfig,
    ExcursionDetectorConfig,
    FeatureBaselineStats,
    RateLimitRule,
    RateOfChangeDetectorConfig,
    TelemetryIntegrityConfig,
    ThermalResidualConfig,
    compute_anomaly_event_id,
)
from scientific.contracts import (
    AnomalyAssessmentResult,
    AnomalyAttribution,
    AnomalyCategory,
    CoolingType,
    DetectorMethodType,
    ElectricalFeaturesResult,
    EvaluationStatus,
    EvidenceClassification,
    InsulationClass,
    IssueSeverity,
    Measurement,
    MeasurementQuality,
    ParameterSourceClass,
    PhaseImbalanceResult,
    ProcessingIssue,
    ProvenanceMetadata,
    ScientificRunResult,
    ThermalStateResult,
    TransformerAssetSpec,
    ValidationSummary,
    WindingMaterial,
)
from scientific.features.calculations import NEAR_ZERO_APPARENT_POWER_KVA
from scientific.pipeline import ScientificPipelineConfig, ScientificPipelineResult, run_scientific_pipeline


class TestStage44AnomalyContracts(unittest.TestCase):
    """Comprehensive contract verification for Stage 4.4 anomaly foundation."""

    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(minutes=15)
        self.t2 = self.t1 + timedelta(minutes=15)
        self.naive = datetime(2026, 12, 25, 10, 0, 0)
        self.ist = datetime(2026, 12, 25, 15, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        self.spec = TransformerAssetSpec(
            asset_id="TX-ANOM-01",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=400.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )

    def _make_pipeline_result(self, asset_id: str = "TX-ANOM-01") -> ScientificPipelineResult:
        payload = {
            "asset_id": asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {
                    "timestamp": self.t0.isoformat(),
                    "readings": [
                        {"channel_tag": "voltage_a", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "voltage_b", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "voltage_c", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "current_a", "raw_value": 100.0, "source_unit": "A"},
                        {"channel_tag": "current_b", "raw_value": 100.0, "source_unit": "A"},
                        {"channel_tag": "current_c", "raw_value": 100.0, "source_unit": "A"},
                        {"channel_tag": "frequency", "raw_value": 50.0, "source_unit": "Hz"},
                        {"channel_tag": "active_power", "raw_value": 300.0, "source_unit": "kW"},
                        {"channel_tag": "reactive_power", "raw_value": 400.0, "source_unit": "kVAR"},
                    ],
                }
            ],
        }
        cfg = ScientificPipelineConfig(
            execution_timestamp=self.t1,
            asset_spec=self.spec if asset_id == self.spec.asset_id else None,
        )
        return run_scientific_pipeline(payload, cfg)

    def _make_event(self, **overrides) -> AnomalyEvent:
        kwargs = {
            "asset_id": "TX-ANOM-01",
            "detector_id": "M6_BASELINE_MAD",
            "method_type": DetectorMethodType.STATISTICAL,
            "category": AnomalyCategory.LOADING,
            "attribution": AnomalyAttribution.BEHAVIORAL_DEVIATION,
            "channel_name": "loading_ratio_pu",
            "severity": IssueSeverity.WARNING,
            "start_time": self.t0,
            "end_time": self.t1,
            "duration_seconds": 900.0,
            "sample_count": 2,
            "quality": MeasurementQuality.GOOD,
            "evidence": EvidenceClassification.INFERRED,
            "message": "Observed loading deviation above configured baseline threshold.",
            "peak_score": Measurement(
                value=4.2,
                unit="ratio",
                evidence=EvidenceClassification.INFERRED,
                quality=MeasurementQuality.GOOD,
                timestamp=self.t0,
                metadata={"score_method": "MODIFIED_MAD_Z"},
            ),
        }
        kwargs.update(overrides)
        return AnomalyEvent(**kwargs)

    # ------------------------------------------------------------------
    # Enums
    # ------------------------------------------------------------------

    def test_01_enum_values_and_string_behavior(self) -> None:
        self.assertEqual(AnomalyCategory.LOADING.value, "LOADING")
        self.assertEqual(AnomalyCategory.TELEMETRY_SENSOR.value, "TELEMETRY_SENSOR")
        self.assertEqual(AnomalyAttribution.DATA_QUALITY_OBSERVATION.value, "DATA_QUALITY_OBSERVATION")
        self.assertEqual(AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION.value, "MODEL_RESIDUAL_OBSERVATION")
        self.assertEqual(EvaluationStatus.INSUFFICIENT_EVIDENCE.value, "INSUFFICIENT_EVIDENCE")
        self.assertEqual(EvaluationStatus.SKIPPED_MISSING_BASELINE.value, "SKIPPED_MISSING_BASELINE")
        self.assertEqual(DetectorMethodType.DETERMINISTIC.value, "DETERMINISTIC")
        self.assertEqual(DetectorMethodType.ML.value, "ML")
        self.assertIsInstance(AnomalyCategory.THERMAL, str)

    # ------------------------------------------------------------------
    # Baseline Spec & Legacy Defaults
    # ------------------------------------------------------------------

    def test_02_baseline_spec_legacy_defaults_and_positional_compatibility(self) -> None:
        spec = AnomalyBaselineSpec("BL-01", "TX-ANOM-01")
        self.assertEqual(spec.baseline_id, "BL-01")
        self.assertEqual(spec.asset_id, "TX-ANOM-01")
        self.assertEqual(spec.feature_names, [])
        self.assertEqual(spec.anomaly_threshold, 3.0)
        self.assertEqual(spec.drift_sensitivity, 0.05)
        self.assertEqual(spec.model_metadata, {})
        self.assertIsNone(spec.baseline_window_start)
        self.assertIsNone(spec.baseline_window_end)
        self.assertEqual(spec.feature_stats, {})
        self.assertEqual(spec.source_class, ParameterSourceClass.UNKNOWN)
        self.assertFalse(spec.is_verified)

    def test_03_baseline_spec_validation_rejects_invalid_values(self) -> None:
        for bad_thresh in (0, -1.0, True, False, float("nan"), float("inf"), float("-inf"), 10**400, "3.0"):
            with self.assertRaises(ValueError, msg=f"anomaly_threshold={bad_thresh!r}"):
                AnomalyBaselineSpec("BL-01", "TX-ANOM-01", anomaly_threshold=bad_thresh)
        for bad_sens in (0.0, -0.05, True, False, float("nan"), float("inf"), 10**400):
            with self.assertRaises(ValueError, msg=f"drift_sensitivity={bad_sens!r}"):
                AnomalyBaselineSpec("BL-01", "TX-ANOM-01", drift_sensitivity=bad_sens)
        for bad_id in ("", "   ", " BL-01", "BL-01 "):
            with self.assertRaises(ValueError, msg=f"baseline_id={bad_id!r}"):
                AnomalyBaselineSpec(bad_id, "TX-ANOM-01")
            with self.assertRaises(ValueError, msg=f"asset_id={bad_id!r}"):
                AnomalyBaselineSpec("BL-01", bad_id)
        for bad_ts in (self.naive, self.ist):
            with self.assertRaises(ValueError):
                AnomalyBaselineSpec("BL-01", "TX-ANOM-01", baseline_window_start=bad_ts)
            with self.assertRaises(ValueError):
                AnomalyBaselineSpec("BL-01", "TX-ANOM-01", baseline_window_end=bad_ts)
        with self.assertRaises(ValueError):
            AnomalyBaselineSpec(
                "BL-01",
                "TX-ANOM-01",
                baseline_window_start=self.t1,
                baseline_window_end=self.t0,
            )
        with self.assertRaises(TypeError):
            AnomalyBaselineSpec("BL-01", "TX-ANOM-01", model_metadata={"obj": object()})
        with self.assertRaises(ValueError):
            AnomalyBaselineSpec("BL-01", "TX-ANOM-01", model_metadata={1: "bad_key"})
        with self.assertRaises(ValueError):
            AnomalyBaselineSpec("BL-01", "TX-ANOM-01", source_config_digest="not-a-sha256")

        stats = FeatureBaselineStats(
            feature_name="loading_ratio_pu",
            unit="pu",
            median=0.65,
            mad=0.10,
            sample_count=48,
            evidence=EvidenceClassification.INFERRED,
        )
        valid_bl = AnomalyBaselineSpec(
            "BL-02",
            "TX-ANOM-01",
            baseline_window_start=self.t0,
            baseline_window_end=self.t2,
            feature_stats={"loading_ratio_pu": stats},
            source_config_digest="a" * 64,
        )
        self.assertEqual(valid_bl.feature_stats["loading_ratio_pu"].median, 0.65)
        with self.assertRaises(ValueError):
            AnomalyBaselineSpec("BL-02", "TX-ANOM-01", feature_stats={"wrong_key": stats})
        with self.assertRaises(ValueError):
            FeatureBaselineStats("x", "pu", 0.5, 0.1, 10, evidence=EvidenceClassification.UNKNOWN)
        with self.assertRaises(ValueError):
            FeatureBaselineStats("x", "pu", 0.5, -0.1, 10)
        with self.assertRaises(ValueError):
            FeatureBaselineStats("x", "pu", 0.5, 0.1, True)

    # ------------------------------------------------------------------
    # Detector Configs & Top-Level AnomalyDetectionConfig
    # ------------------------------------------------------------------

    def test_04_detector_configs_enforce_explicit_thresholds_and_strict_utc(self) -> None:
        # AnomalyDetectionConfig carries no separate execution_timestamp or local timezone field
        cfg = AnomalyDetectionConfig()
        self.assertFalse(hasattr(cfg, "execution_timestamp"))
        self.assertFalse(hasattr(cfg, "site_timezone_offset_minutes"))
        with self.assertRaises(TypeError):
            AnomalyDetectionConfig(execution_timestamp=self.t0)

        # Strict UTC remains enforced at the authoritative ScientificPipelineConfig boundary
        for bad_ts in (self.naive, self.ist, "2026-12-25T10:00:00Z"):
            with self.assertRaises(ValueError):
                ScientificPipelineConfig(execution_timestamp=bad_ts)

        # Existing run_id and config_digest remain invariant to pipeline execution_timestamp shifts
        pipe_a = self._make_pipeline_result("TX-ANOM-01")
        payload = {
            "asset_id": "TX-ANOM-01",
            "nominal_interval_seconds": 900,
            "records": [
                {
                    "timestamp": self.t0.isoformat(),
                    "readings": [
                        {"channel_tag": "voltage_a", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "voltage_b", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "voltage_c", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "current_a", "raw_value": 100.0, "source_unit": "A"},
                        {"channel_tag": "current_b", "raw_value": 100.0, "source_unit": "A"},
                        {"channel_tag": "current_c", "raw_value": 100.0, "source_unit": "A"},
                        {"channel_tag": "frequency", "raw_value": 50.0, "source_unit": "Hz"},
                        {"channel_tag": "active_power", "raw_value": 300.0, "source_unit": "kW"},
                        {"channel_tag": "reactive_power", "raw_value": 400.0, "source_unit": "kVAR"},
                    ],
                }
            ],
        }
        pipe_b = run_scientific_pipeline(
            payload,
            ScientificPipelineConfig(
                execution_timestamp=self.t2 + timedelta(hours=3),
                asset_spec=self.spec,
            ),
        )
        self.assertEqual(pipe_a.run_id, pipe_b.run_id)
        self.assertEqual(pipe_a.config_digest, pipe_b.config_digest)

        # Enabled flag requires explicit matching config
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m1_excursions=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m2_rate_of_change=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m3_consistency=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m4_thermal_residual=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m5_telemetry_integrity=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m6_baseline=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(enable_m7_drift=True)

        # Numeric & bool rejections
        for bad_val in (True, False, float("nan"), float("inf"), -1.0, 10**400):
            with self.assertRaises(ValueError):
                AnomalyDetectionConfig(cooldown_seconds=bad_val)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(compact_warning_info_cap=True)
        with self.assertRaises(ValueError):
            AnomalyDetectionConfig(compact_max_critical_events=0)

        # Per-detector validations
        with self.assertRaises(ValueError):
            ExcursionDetectorConfig(voltage_lower_pu=1.1, voltage_upper_pu=0.9)
        with self.assertRaises(ValueError):
            RateLimitRule(unit="pu")  # requires step or rate
        with self.assertRaises(ValueError):
            RateOfChangeDetectorConfig(channel_limits={})
        with self.assertRaises(ValueError):
            ConsistencyDetectorConfig(min_apparent_power_kva=NEAR_ZERO_APPARENT_POWER_KVA / 10.0, pf_abs_tolerance=0.05)
        with self.assertRaises(ValueError):
            ConsistencyDetectorConfig(min_apparent_power_kva=1.0)  # no tolerance
        with self.assertRaises(ValueError):
            ThermalResidualConfig()  # no tolerance
        with self.assertRaises(ValueError):
            TelemetryIntegrityConfig(min_completeness_ratio=1.2)
        with self.assertRaises(ValueError):
            BaselineDetectorConfig(feature_thresholds_mad_z={}, min_baseline_samples=10)
        with self.assertRaises(ValueError):
            DriftDetectorConfig(min_drift_samples=2, min_elapsed_hours=24.0, slope_thresholds_per_day={"x": 0.1})
        with self.assertRaises(ValueError):
            DriftDetectorConfig(min_drift_samples=10, min_elapsed_hours=24.0)

        # Valid full config constructs cleanly without execution_timestamp
        full_cfg = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            enable_m2_rate_of_change=True,
            enable_m3_consistency=True,
            enable_m4_thermal_residual=True,
            enable_m5_telemetry_integrity=True,
            enable_m6_baseline=True,
            enable_m7_drift=True,
            m1_config=ExcursionDetectorConfig(min_persistence_duration_seconds=900.0),
            m2_config=RateOfChangeDetectorConfig(
                channel_limits={"loading_ratio_pu": RateLimitRule(unit="pu", max_step_abs=0.5)}
            ),
            m3_config=ConsistencyDetectorConfig(min_apparent_power_kva=1.0, pf_abs_tolerance=0.05),
            m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0),
            m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.9),
            m6_config=BaselineDetectorConfig(
                feature_thresholds_mad_z={"loading_ratio_pu": 3.5}, min_baseline_samples=30
            ),
            m7_config=DriftDetectorConfig(
                min_drift_samples=24, min_elapsed_hours=168.0, slope_thresholds_per_day={"oil_residual_k": 0.5}
            ),
        )
        self.assertEqual(full_cfg.threshold_provenance, "CALLER_CONFIGURED")

    # ------------------------------------------------------------------
    # Event ID Stability & Evidence Preservation
    # ------------------------------------------------------------------

    def test_05_event_id_stability_and_independence_from_end_time(self) -> None:
        ev_short = self._make_event(end_time=self.t1, duration_seconds=900.0, sample_count=2)
        ev_expanded = self._make_event(
            end_time=self.t2 + timedelta(hours=3),
            duration_seconds=12600.0,
            sample_count=15,
            peak_score=Measurement(
                value=6.8,
                unit="ratio",
                evidence=EvidenceClassification.INFERRED,
                quality=MeasurementQuality.GOOD,
                timestamp=self.t2,
                metadata={"score_method": "MODIFIED_MAD_Z"},
            ),
        )
        self.assertTrue(ev_short.event_id.startswith("evt-"))
        self.assertEqual(ev_short.event_id, ev_expanded.event_id)

        # Changing any identity anchor produces a distinct ID
        for field_name, val in (
            ("asset_id", "TX-OTHER"),
            ("detector_id", "M7_DRIFT"),
            ("category", AnomalyCategory.THERMAL),
            ("channel_name", "top_oil_temp_c"),
            ("start_time", self.t1),
        ):
            ev_diff = self._make_event(
                **{
                    field_name: val,
                    "end_time": self.t2,
                }
            )
            self.assertNotEqual(ev_short.event_id, ev_diff.event_id, msg=f"Anchor {field_name}")

        # Explicit mismatched event_id rejected
        with self.assertRaises(ValueError):
            self._make_event(event_id="evt-wrong-id")

    def test_06_event_validation_score_unit_metadata_and_no_evidence_upgrade(self) -> None:
        # Wrong score unit rejected
        with self.assertRaises(ValueError):
            self._make_event(
                peak_score=Measurement(
                    value=4.0,
                    unit="z_score",
                    evidence=EvidenceClassification.INFERRED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=self.t0,
                    metadata={"score_method": "MODIFIED_MAD_Z"},
                )
            )
        # Missing score_method metadata rejected
        with self.assertRaises(ValueError):
            self._make_event(
                peak_score=Measurement(
                    value=4.0,
                    unit="ratio",
                    evidence=EvidenceClassification.INFERRED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=self.t0,
                )
            )
        # Upgrading INFERRED peak_score into CALCULATED event evidence rejected
        with self.assertRaises(ValueError):
            self._make_event(evidence=EvidenceClassification.CALCULATED)
        # Upgrading MODELED observed_peak into MEASURED event evidence rejected
        with self.assertRaises(ValueError):
            self._make_event(
                evidence=EvidenceClassification.MEASURED,
                peak_score=None,
                observed_peak=Measurement(
                    value=95.0,
                    unit="degC",
                    evidence=EvidenceClassification.MODELED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=self.t0,
                ),
            )
        # Naive/non-UTC/inverted timestamps rejected
        with self.assertRaises(ValueError):
            self._make_event(start_time=self.naive)
        with self.assertRaises(ValueError):
            self._make_event(end_time=self.ist)
        with self.assertRaises(ValueError):
            self._make_event(start_time=self.t2, end_time=self.t1)

        # Pure helper matches event ID
        direct_id = compute_anomaly_event_id(
            asset_id="TX-ANOM-01",
            detector_id="M6_BASELINE_MAD",
            category=AnomalyCategory.LOADING,
            channel_name="loading_ratio_pu",
            start_time=self.t0,
        )
        self.assertEqual(direct_id, self._make_event().event_id)

    def test_07_detector_status_validation(self) -> None:
        ok = AnomalyDetectorStatus(
            detector_id="M1_EXCURSION",
            method_type=DetectorMethodType.DETERMINISTIC,
            status=EvaluationStatus.EVALUATED,
            evaluated_samples=10,
            excluded_unusable_samples=0,
        )
        self.assertIsNone(ok.reason)
        with self.assertRaises(ValueError):
            AnomalyDetectorStatus(
                detector_id="M6_BASELINE_MAD",
                method_type=DetectorMethodType.STATISTICAL,
                status=EvaluationStatus.INSUFFICIENT_EVIDENCE,
                evaluated_samples=0,
                excluded_unusable_samples=5,
            )
        with self.assertRaises(ValueError):
            AnomalyDetectorStatus(
                detector_id="M1_EXCURSION",
                method_type=DetectorMethodType.DETERMINISTIC,
                status=EvaluationStatus.EVALUATED,
                evaluated_samples=True,
                excluded_unusable_samples=0,
            )

    # ------------------------------------------------------------------
    # AnomalyAssessmentResult Backward Compatibility & Serialization
    # ------------------------------------------------------------------

    def test_08_anomaly_assessment_result_compatibility_and_serialization(self) -> None:
        # Step 1 empty & positional forms preserved
        default_res = AnomalyAssessmentResult()
        self.assertFalse(default_res.is_computed)
        self.assertIsNone(default_res.confidence)
        self.assertEqual(default_res.events, [])
        self.assertEqual(default_res.detector_statuses, {})
        self.assertEqual(default_res.data_quality_event_count, 0)
        self.assertEqual(default_res.qualifying_anomaly_event_count, 0)

        pos_res = AnomalyAssessmentResult(True, False, None, False, None, [], None)
        self.assertTrue(pos_res.is_computed)

        # Validation rejects invalid new fields
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(confidence=True)
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(confidence=float("nan"))
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(
                anomaly_score=Measurement(1.0, "z_score", EvidenceClassification.INFERRED, MeasurementQuality.GOOD, self.t0)
            )
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(evaluation_status="UNKNOWN_STATUS")
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(time_window_start=self.t1, time_window_end=self.t0)
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(time_window_start=self.naive)
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(data_quality_event_count=True)
        with self.assertRaises(ValueError):
            AnomalyAssessmentResult(config_digest="bad")

        # Full serialization round-trip inside ScientificRunResult
        ev = self._make_event()
        st = AnomalyDetectorStatus(
            detector_id="M6_BASELINE_MAD",
            method_type=DetectorMethodType.STATISTICAL,
            status=EvaluationStatus.EVALUATED,
            evaluated_samples=2,
            excluded_unusable_samples=0,
            event_count=1,
        )
        aa = AnomalyAssessmentResult(
            is_computed=True,
            anomaly_detected=True,
            anomaly_score=ev.peak_score,
            drift_detected=False,
            drift_score=None,
            flagged_dimensions=["loading_ratio_pu"],
            confidence=None,
            asset_id="TX-ANOM-01",
            evaluation_status=EvaluationStatus.EVALUATED.value,
            time_window_start=self.t0,
            time_window_end=self.t1,
            events=[ev],
            detector_statuses={"M6_BASELINE_MAD": st},
            data_quality_event_count=0,
            qualifying_anomaly_event_count=1,
            baseline_id="BL-01",
            config_digest="b" * 64,
            issues=[ProcessingIssue("anomaly", IssueSeverity.INFO, "INFO_NOTE", "Note", timestamp=None)],
            calculation_provenance={"note": "stage44"},
        )
        run = ScientificRunResult(
            run_id="run-aa-01",
            asset_id="TX-ANOM-01",
            time_window_start=self.t0,
            time_window_end=self.t1,
            pipeline_version="0.2.0-step1",
            provenance=ProvenanceMetadata("0.2.0-step1", self.t1, "a" * 64, "TX-ANOM-01"),
            validation_summary=ValidationSummary(1, 1, 0, 0, 0, 0),
            anomaly_assessment=aa,
        )
        d = run.to_dict()
        encoded = json.dumps(d, allow_nan=False)
        parsed = json.loads(encoded)
        self.assertEqual(parsed["anomaly_assessment"]["events"][0]["event_id"], ev.event_id)
        self.assertEqual(parsed["anomaly_assessment"]["events"][0]["peak_score"]["unit"], "ratio")
        self.assertIsNone(parsed["anomaly_assessment"]["confidence"])
        self.assertEqual(
            parsed["anomaly_assessment"]["detector_statuses"]["M6_BASELINE_MAD"]["status"],
            "EVALUATED",
        )

    # ------------------------------------------------------------------
    # AnomalyDetectionInput Full Pipeline Requirement & Identity Rules
    # ------------------------------------------------------------------

    def test_09_input_requires_full_pipeline_result_and_rejects_compact_dicts(self) -> None:
        pipe_res = self._make_pipeline_result("TX-ANOM-01")
        cfg = AnomalyDetectionConfig()

        valid_in = AnomalyDetectionInput(
            pipeline_result=pipe_res,
            config=cfg,
            asset_spec=self.spec,
            baseline_spec=AnomalyBaselineSpec("BL-01", "TX-ANOM-01"),
            nominal_interval_seconds=900.0,
            record_timestamps=(self.t0,),
        )
        self.assertIs(valid_in.pipeline_result, pipe_res)

        # Reject compact dict, full dict, None, arbitrary objects
        for bad_input in (pipe_res.to_compact_dict(), pipe_res.to_dict(), {}, None, "compact"):
            with self.assertRaises(TypeError, msg=f"Should reject {type(bad_input).__name__}"):
                AnomalyDetectionInput(pipeline_result=bad_input, config=cfg)

        # Asset identity mismatches
        other_spec = TransformerAssetSpec(
            asset_id="TX-OTHER-99",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=400.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )
        with self.assertRaises(ValueError):
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, asset_spec=other_spec)
        with self.assertRaises(ValueError):
            AnomalyDetectionInput(
                pipeline_result=pipe_res,
                config=cfg,
                baseline_spec=AnomalyBaselineSpec("BL-99", "TX-OTHER-99"),
            )

        # Per-record asset mismatch inside pipeline_result
        bad_feat = ElectricalFeaturesResult(is_computed=False, asset_id="TX-OTHER-99")
        mixed_res = ScientificPipelineResult(
            run_id="run-mixed",
            asset_id="TX-ANOM-01",
            time_window_start=self.t0,
            time_window_end=self.t0,
            pipeline_version="0.2.0-step1",
            provenance=None,
            validation_summary=None,
            electrical_features=[bad_feat],
        )
        with self.assertRaises(ValueError):
            AnomalyDetectionInput(pipeline_result=mixed_res, config=cfg)

        # Nominal interval conflict / invalid values & non-UTC record_timestamps
        with self.assertRaises(ValueError):
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, nominal_interval_seconds=300.0)
        for bad_int in (0, -900.0, True, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, nominal_interval_seconds=bad_int)
        with self.assertRaises(ValueError):
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, record_timestamps=(self.naive,))
        with self.assertRaises(ValueError):
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, record_timestamps=(self.ist,))


if __name__ == "__main__":
    unittest.main()
