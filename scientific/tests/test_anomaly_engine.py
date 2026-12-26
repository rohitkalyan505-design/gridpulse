"""
GridPulse — Stages 4.5–4.8 Comprehensive Anomaly Detection Tests
Covers:
- Stage 4.5: M1 (excursions/persistence), M2 (rate-of-change/spikes),
             M3 (electrical consistency & near-zero S suppression),
             M5 (telemetry integrity, deduplication, cadence).
- Stage 4.6: M4 (thermal modeled residuals), M6 (robust median/MAD baseline),
             M7 (bounded Theil-Sen, Mann-Kendall, Page-Hinkley drift).
- Stage 4.7: TransformerAnomalyEngine semantics, failed-closed/partial handling,
             pipeline integration with anomaly_config=None vs enabled,
             config_digest & run_id invariants, zero measurement mutation.
- Stage 4.8: Compact serialization, critical-event preservation & pagination,
             warning/info capping & exact omitted counts, strict JSON.
"""

from datetime import datetime, timedelta, timezone
import json
import unittest

from scientific.anomaly import (
    COMPACT_ANOMALY_SCHEMA_VERSION,
    AnomalyBaselineSpec,
    AnomalyDetectionConfig,
    AnomalyDetectionInput,
    AnomalyDetector,
    AnomalyEvent,
    BaselineDetectorConfig,
    ConsistencyDetectorConfig,
    DetectionContext,
    DriftDetectorConfig,
    ExcursionDetectorConfig,
    FeatureBaselineStats,
    RateLimitRule,
    RateOfChangeDetectorConfig,
    TelemetryIntegrityConfig,
    ThermalResidualConfig,
    TransformerAnomalyEngine,
    paginate_critical_events,
    serialize_compact_anomaly_assessment,
)
from scientific.anomaly.detectors import (
    compute_theil_sen_and_mann_kendall,
    detect_page_hinkley_shifts,
)
from scientific.contracts import (
    AgingStandardPreference,
    AnomalyAssessmentResult,
    AnomalyAttribution,
    AnomalyCategory,
    CoolingType,
    DetectorMethodType,
    ElectricalFeaturesResult,
    EvaluationStatus,
    EvidenceClassification,
    InsulationClass,
    InsulationSystemType,
    IssueSeverity,
    Measurement,
    MeasurementQuality,
    OperationalLimits,
    ParameterSourceClass,
    PhaseImbalanceResult,
    ProcessingIssue,
    ThermalModelStandard,
    ThermalStateResult,
    TransformerAssetSpec,
    TransformerLoadingResult,
    WindingMaterial,
)
from scientific.contracts.results import OverloadCycle
from scientific.contracts.enums import OverloadSeverity
from scientific.pipeline import (
    ImbalancePipelineConfig,
    ScientificPipelineConfig,
    ScientificPipelineResult,
    ThermalPipelineConfig,
    run_scientific_pipeline,
)
from scientific.thermal.contracts import ProvenancedParameter, ThermalModelParameters


def _make_spec(asset_id: str = "TX-A45", rated_kva: float = 500.0) -> TransformerAssetSpec:
    return TransformerAssetSpec(
        asset_id=asset_id,
        rated_power_kva=rated_kva,
        primary_voltage_v=11000.0,
        secondary_voltage_v=400.0,
        rated_frequency_hz=50.0,
        phases=3,
        cooling_type=CoolingType.ONAN,
        winding_material=WindingMaterial.COPPER,
        insulation_class=InsulationClass.CLASS_A_105,
        operational_limits=OperationalLimits(
            max_continuous_loading_pu=1.0,
            emergency_loading_pu=1.4,
            voltage_tolerance_lower_pu=0.90,
            voltage_tolerance_upper_pu=1.10,
            max_voltage_unbalance_percent=2.0,
            max_current_unbalance_percent=10.0,
        ),
    )


def _prov(name: str, val: float, unit: str, asset_id: str = "TX-A45") -> ProvenancedParameter:
    return ProvenancedParameter(
        parameter_name=name,
        value=val,
        unit=unit,
        source_class=ParameterSourceClass.FACTORY_TEST,
        reference_document="FAT-2026-01",
        is_verified=True,
        applicable_asset_id=asset_id,
    )


def _make_thermal_params(asset_id: str = "TX-A45") -> ThermalModelParameters:
    return ThermalModelParameters(
        rated_top_oil_rise_k=_prov("rated_top_oil_rise_k", 55.0, "K", asset_id),
        rated_hot_spot_rise_k=_prov("rated_hot_spot_rise_k", 25.0, "K", asset_id),
        loss_ratio_r=_prov("loss_ratio_r", 5.0, "ratio", asset_id),
        oil_exponent_x=_prov("oil_exponent_x", 0.8, "ratio", asset_id),
        winding_exponent_y=_prov("winding_exponent_y", 0.8, "ratio", asset_id),
        time_constant_oil_hours=_prov("time_constant_oil_hours", 3.0, "hours", asset_id),
        time_constant_winding_hours=_prov("time_constant_winding_hours", 0.1, "hours", asset_id),
        reference_life_hours=_prov("reference_life_hours", 180000.0, "hours", asset_id),
    )


def _readings(
    *,
    v: float = 230.0,
    i: float = 100.0,
    p: float = 300.0,
    q: float = 200.0,
    s=None,
    pf=None,
    freq: float = 50.0,
    amb=25.0,
    flag=None,
) -> list:
    out = [
        {"channel_tag": "voltage_a", "raw_value": v, "source_unit": "V", "raw_status_flag": flag},
        {"channel_tag": "voltage_b", "raw_value": v, "source_unit": "V", "raw_status_flag": flag},
        {"channel_tag": "voltage_c", "raw_value": v, "source_unit": "V", "raw_status_flag": flag},
        {"channel_tag": "current_a", "raw_value": i, "source_unit": "A", "raw_status_flag": flag},
        {"channel_tag": "current_b", "raw_value": i, "source_unit": "A", "raw_status_flag": flag},
        {"channel_tag": "current_c", "raw_value": i, "source_unit": "A", "raw_status_flag": flag},
        {"channel_tag": "frequency", "raw_value": freq, "source_unit": "Hz", "raw_status_flag": flag},
        {"channel_tag": "active_power", "raw_value": p, "source_unit": "kW", "raw_status_flag": flag},
        {"channel_tag": "reactive_power", "raw_value": q, "source_unit": "kVAR", "raw_status_flag": flag},
    ]
    if s is not None:
        out.append({"channel_tag": "apparent_power", "raw_value": s, "source_unit": "kVA", "raw_status_flag": flag})
    if pf is not None:
        out.append({"channel_tag": "power_factor", "raw_value": pf, "source_unit": "ratio", "raw_status_flag": flag})
    if amb is not None:
        out.append({"channel_tag": "ambient_temp", "raw_value": amb, "source_unit": "degC", "raw_status_flag": flag})
    return out


class TestStage45DeterministicDetectors(unittest.TestCase):
    """Tests M1, M2, M3, and M5 deterministic anomaly detectors."""

    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 25, 0, 0, 0, tzinfo=timezone.utc)
        self.spec = _make_spec()

    def _run_pipe(self, records: list, interval: int = 900, anomaly_cfg=None, spec="DEFAULT"):
        eff_spec = self.spec if spec == "DEFAULT" else spec
        payload = {
            "asset_id": eff_spec.asset_id if eff_spec else "TX-A45",
            "nominal_interval_seconds": interval,
            "records": records,
        }
        cfg = ScientificPipelineConfig(
            execution_timestamp=self.t0 + timedelta(days=1),
            asset_spec=eff_spec,
            anomaly_config=anomaly_cfg,
        )
        return run_scientific_pipeline(payload, cfg)

    def test_m1_reuses_overload_cycles_excludes_normal_terminator(self) -> None:
        # L = [0.72, 1.15, 1.50, 0.72] -> 1 EMERGENCY_OVERLOAD cycle, 2 contributing overloaded samples
        recs = [
            {"timestamp": (self.t0 + timedelta(minutes=15 * k)).isoformat(), "readings": _readings(p=p, q=0.0)}
            for k, p in enumerate([360.0, 575.0, 750.0, 360.0])
        ]
        anom_cfg = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(min_persistence_duration_seconds=900.0),
        )
        res = self._run_pipe(recs, anomaly_cfg=anom_cfg)
        aa = res.anomaly_assessment
        self.assertIsNotNone(aa)
        self.assertTrue(aa.anomaly_detected)
        self.assertFalse(aa.drift_detected)
        self.assertIsNone(aa.confidence)
        load_events = [e for e in aa.events if e.channel_name == "loading_ratio_pu"]
        self.assertEqual(len(load_events), 1)
        ev = load_events[0]
        self.assertEqual(ev.severity, IssueSeverity.CRITICAL)
        self.assertEqual(ev.attribution, AnomalyAttribution.OPERATIONAL_EXCURSION)
        self.assertEqual(ev.sample_count, 2)  # excludes normal terminating record
        self.assertEqual(ev.evidence, EvidenceClassification.CALCULATED)

    def test_m1_missing_asset_spec_reports_skipped_status(self) -> None:
        recs = [{"timestamp": self.t0.isoformat(), "readings": _readings(p=300.0, q=0.0)}]
        anom_cfg = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(),
        )
        res = self._run_pipe(recs, anomaly_cfg=anom_cfg, spec=None)
        st = res.anomaly_assessment.detector_statuses["M1_EXCURSION"]
        self.assertEqual(st.status, EvaluationStatus.SKIPPED_MISSING_ASSET_SPEC)

    def test_m2_rate_of_change_spike_and_gap_skip(self) -> None:
        # [0.6, 1.3, 0.6, (gap 2h), 1.4] -> spike at k=1, gap at k=3 skipped
        times = [self.t0, self.t0 + timedelta(minutes=15), self.t0 + timedelta(minutes=30), self.t0 + timedelta(hours=3)]
        ps = [300.0, 650.0, 300.0, 700.0]
        recs = [{"timestamp": t.isoformat(), "readings": _readings(p=p, q=0.0)} for t, p in zip(times, ps)]
        anom_cfg = AnomalyDetectionConfig(
            enable_m2_rate_of_change=True,
            m2_config=RateOfChangeDetectorConfig(
                channel_limits={
                    "loading_ratio_pu": RateLimitRule(
                        unit="pu", max_step_abs=0.5, spike_return_window_samples=2
                    )
                }
            ),
        )
        res = self._run_pipe(recs, anomaly_cfg=anom_cfg)
        ev_list = [e for e in res.anomaly_assessment.events if e.detector_id == "M2_RATE_OF_CHANGE"]
        self.assertEqual(len(ev_list), 1)
        self.assertEqual(ev_list[0].start_time, times[1])
        self.assertEqual(ev_list[0].end_time, times[2])
        self.assertIn("RATE_SPIKE_DETECTED", ev_list[0].supporting_issue_codes)
        self.assertEqual(ev_list[0].peak_score.unit, "ratio")
        self.assertEqual(res.anomaly_assessment.detector_statuses["M2_RATE_OF_CHANGE"].suppressed_samples, 1)

    def test_m3_consistency_and_near_zero_s_suppression(self) -> None:
        # Record 0: P=300, Q=400 -> S_calc=500, S_meas=620 (mismatch), PF_calc=0.6, PF_meas=0.9 (mismatch)
        # Record 1: P=0, Q=0, S_meas=0.0000005 -> near-zero S suppresses PF check
        recs = [
            {
                "timestamp": self.t0.isoformat(),
                "readings": _readings(p=300.0, q=400.0, s=620.0, pf=0.9),
            },
            {
                "timestamp": (self.t0 + timedelta(minutes=15)).isoformat(),
                "readings": _readings(p=0.0, q=0.0, s=5e-7, pf=0.5),
            },
        ]
        anom_cfg = AnomalyDetectionConfig(
            enable_m3_consistency=True,
            m3_config=ConsistencyDetectorConfig(
                min_apparent_power_kva=1.0,
                s_abs_tolerance_kva=20.0,
                pf_abs_tolerance=0.05,
            ),
        )
        res = self._run_pipe(recs, anomaly_cfg=anom_cfg)
        m3_events = [e for e in res.anomaly_assessment.events if e.detector_id == "M3_CONSISTENCY"]
        self.assertEqual({e.channel_name for e in m3_events}, {"apparent_power_consistency", "power_factor_consistency"})
        for ev in m3_events:
            self.assertEqual(ev.attribution, AnomalyAttribution.MEASUREMENT_INCONSISTENCY)
            self.assertNotEqual(ev.evidence, EvidenceClassification.MEASURED)
        st = res.anomaly_assessment.detector_statuses["M3_CONSISTENCY"]
        self.assertGreaterEqual(st.suppressed_samples, 1)

    def test_m5_flatline_does_not_set_anomaly_detected_and_deduplicates(self) -> None:
        # 6 identical readings -> Step 2 emits WARN_FLATLINE_DETECTED; M5 ONLY -> anomaly_detected MUST be False
        recs = [
            {"timestamp": (self.t0 + timedelta(minutes=15 * k)).isoformat(), "readings": _readings(p=200.0, q=100.0)}
            for k in range(6)
        ]
        anom_cfg = AnomalyDetectionConfig(
            enable_m5_telemetry_integrity=True,
            m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.95),
        )
        res = self._run_pipe(recs, anomaly_cfg=anom_cfg)
        aa = res.anomaly_assessment
        self.assertFalse(aa.anomaly_detected)
        self.assertIsNone(aa.anomaly_score)
        self.assertEqual(aa.qualifying_anomaly_event_count, 0)
        self.assertGreaterEqual(aa.data_quality_event_count, 1)
        self.assertTrue(all(e.attribution == AnomalyAttribution.DATA_QUALITY_OBSERVATION for e in aa.events))

    def test_m5_cadence_gap_and_unknown_interval_partial(self) -> None:
        times = [self.t0, self.t0 + timedelta(hours=2)]
        recs = [{"timestamp": t.isoformat(), "readings": _readings()} for t in times]
        anom_cfg = AnomalyDetectionConfig(
            enable_m5_telemetry_integrity=True,
            m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.9),
        )
        res = self._run_pipe(recs, interval=900, anomaly_cfg=anom_cfg)
        channels = {e.channel_name for e in res.anomaly_assessment.events}
        self.assertIn("cadence:irregular_interval", channels)
        self.assertIn("cadence:completeness", channels)
        self.assertFalse(res.anomaly_assessment.anomaly_detected)

        # Synthetic pipeline result without nominal_interval_seconds -> PARTIAL, never infers cadence
        no_int = ScientificPipelineResult(
            run_id="run-no-int",
            asset_id="TX-A45",
            time_window_start=self.t0,
            time_window_end=self.t0,
            pipeline_version="0.2.0-step1",
            provenance=None,
            validation_summary=None,
            issues=[ProcessingIssue("validation", IssueSeverity.WARNING, "WARN_FLATLINE_DETECTED", "flat", "V", self.t0)],
            nominal_interval_seconds=None,
        )
        aa = TransformerAnomalyEngine().assess(AnomalyDetectionInput(pipeline_result=no_int, config=anom_cfg))
        self.assertEqual(aa.detector_statuses["M5_TELEMETRY_INTEGRITY"].status, EvaluationStatus.PARTIAL)


class TestStage46ThermalAndStatisticalDetectors(unittest.TestCase):
    """Tests M4, M6, and M7 detectors."""

    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
        self.spec = _make_spec()

    def test_m4_thermal_residual_measured_vs_one_step_modeled(self) -> None:
        t1 = self.t0 + timedelta(hours=1)
        recs = [
            {"timestamp": self.t0.isoformat(), "readings": _readings(p=300.0, q=0.0, amb=30.0)},
            {"timestamp": t1.isoformat(), "readings": _readings(p=400.0, q=0.0, amb=30.0)},
        ]
        pipe_cfg = ScientificPipelineConfig(
            execution_timestamp=t1 + timedelta(hours=1),
            asset_spec=self.spec,
            thermal_config=ThermalPipelineConfig(
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                thermal_parameters=_make_thermal_params(self.spec.asset_id),
                continuity_tolerance_seconds=7200.0,
                top_oil_temp_by_ts={self.t0: 85.0, t1: 105.0},
                hot_spot_temp_by_ts={self.t0: 110.0, t1: 135.0},
            ),
            anomaly_config=AnomalyDetectionConfig(
                enable_m4_thermal_residual=True,
                m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, hot_spot_abs_tolerance_k=5.0),
            ),
        )
        res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 3600, "records": recs},
            pipe_cfg,
        )
        m4_events = [e for e in res.anomaly_assessment.events if e.detector_id == "M4_THERMAL_RESIDUAL"]
        self.assertEqual(len(m4_events), 2)
        for ev in m4_events:
            self.assertEqual(ev.attribution, AnomalyAttribution.MODEL_RESIDUAL_OBSERVATION)
            self.assertEqual(ev.evidence, EvidenceClassification.MODELED)
            self.assertEqual(ev.peak_score.metadata["direction"], "MEASURED_ABOVE_MODELED")
            self.assertTrue(any("teacher-forced" in lim for lim in ev.limitations))

    def test_m6_modified_mad_z_zero_mad_floor_unit_and_suspect_exclusion(self) -> None:
        t1 = self.t0 + timedelta(minutes=15)
        recs = [
            {"timestamp": self.t0.isoformat(), "readings": _readings(p=600.0, q=0.0)},  # L=1.2
            {"timestamp": t1.isoformat(), "readings": _readings(p=600.0, q=0.0, flag="SUSPECT")},
        ]
        pipe_res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(execution_timestamp=t1, asset_spec=self.spec),
        )

        # (a) Normal baseline -> modified z = 0.67448975 * (1.2 - 0.6) / 0.1 = 4.0469385 > 3.5
        bl = AnomalyBaselineSpec(
            baseline_id="BL-01",
            asset_id=self.spec.asset_id,
            feature_stats={
                "loading_ratio_pu": FeatureBaselineStats(
                    feature_name="loading_ratio_pu", unit="pu", median=0.6, mad=0.1, sample_count=40
                )
            },
        )
        cfg = AnomalyDetectionConfig(
            enable_m6_baseline=True,
            m6_config=BaselineDetectorConfig(
                feature_thresholds_mad_z={"loading_ratio_pu": 3.5}, min_baseline_samples=30
            ),
        )
        aa = TransformerAnomalyEngine().assess(
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, asset_spec=self.spec, baseline_spec=bl)
        )
        self.assertTrue(aa.anomaly_detected)
        ev = aa.events[0]
        self.assertEqual(ev.evidence, EvidenceClassification.INFERRED)
        self.assertEqual(ev.peak_score.unit, "ratio")
        self.assertEqual(ev.peak_score.metadata["score_method"], "MODIFIED_MAD_Z")
        self.assertAlmostEqual(ev.peak_score.value, 0.67448975 * (1.2 - 0.6) / 0.1, places=6)
        self.assertEqual(ev.sample_count, 1)  # SUSPECT record excluded

        # (b) MAD == 0 without explicit floor -> INSUFFICIENT_EVIDENCE (no ZeroDivisionError)
        bl_zero = AnomalyBaselineSpec(
            baseline_id="BL-Z",
            asset_id=self.spec.asset_id,
            feature_stats={
                "loading_ratio_pu": FeatureBaselineStats(
                    feature_name="loading_ratio_pu", unit="pu", median=0.6, mad=0.0, sample_count=40
                )
            },
        )
        aa_zero = TransformerAnomalyEngine().assess(
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, asset_spec=self.spec, baseline_spec=bl_zero)
        )
        self.assertFalse(aa_zero.anomaly_detected)
        self.assertIsNone(aa_zero.anomaly_score)
        self.assertEqual(aa_zero.detector_statuses["M6_BASELINE_MAD"].status, EvaluationStatus.INSUFFICIENT_EVIDENCE)

        # (c) MAD == 0 WITH explicit floor -> evaluates cleanly
        cfg_floor = AnomalyDetectionConfig(
            enable_m6_baseline=True,
            m6_config=BaselineDetectorConfig(
                feature_thresholds_mad_z={"loading_ratio_pu": 3.5},
                min_baseline_samples=30,
                mad_floor_by_feature={"loading_ratio_pu": 0.1},
            ),
        )
        aa_floor = TransformerAnomalyEngine().assess(
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg_floor, asset_spec=self.spec, baseline_spec=bl_zero)
        )
        self.assertTrue(aa_floor.anomaly_detected)

        # (d) Missing baseline -> SKIPPED_MISSING_BASELINE
        aa_miss = TransformerAnomalyEngine().assess(
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, asset_spec=self.spec, baseline_spec=None)
        )
        self.assertEqual(aa_miss.detector_statuses["M6_BASELINE_MAD"].status, EvaluationStatus.SKIPPED_MISSING_BASELINE)

        # (e) Unit mismatch -> excluded + WARNING
        bl_unit = AnomalyBaselineSpec(
            baseline_id="BL-U",
            asset_id=self.spec.asset_id,
            feature_stats={
                "loading_ratio_pu": FeatureBaselineStats(
                    feature_name="loading_ratio_pu", unit="percent", median=60.0, mad=5.0, sample_count=40
                )
            },
        )
        aa_unit = TransformerAnomalyEngine().assess(
            AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg, asset_spec=self.spec, baseline_spec=bl_unit)
        )
        self.assertFalse(aa_unit.anomaly_detected)
        self.assertTrue(any(i.code == "WARN_ANOMALY_UNIT_MISMATCH" for i in aa_unit.issues))

    def test_m7_theil_sen_mann_kendall_page_hinkley_and_bounds(self) -> None:
        # Increasing series: 24 daily samples -> clear upward trend
        pts = [(self.t0 + timedelta(days=k), 0.4 + 0.05 * k) for k in range(24)]
        stats = compute_theil_sen_and_mann_kendall(pts, max_pairwise_samples=10)
        self.assertIsNotNone(stats)
        self.assertTrue(stats["strided"])
        self.assertLessEqual(stats["sampled_count"], 10)
        self.assertAlmostEqual(stats["slope_per_day"], 0.05, places=6)
        self.assertLess(stats["mann_kendall_p_value"], 0.01)

        # Page-Hinkley shift resets across continuity break
        ph_pts = [(self.t0 + timedelta(hours=k), 0.5) for k in range(5)] + [
            (self.t0 + timedelta(hours=5 + k), 2.0) for k in range(5)
        ]
        shifts = detect_page_hinkley_shifts(ph_pts, delta=0.1, lam=2.0, max_gap_seconds=7200.0)
        self.assertTrue(any(d[2] == "UPWARD_SHIFT" for d in shifts))

        recs = [
            {
                "timestamp": (self.t0 + timedelta(days=k)).isoformat(),
                "readings": _readings(
                    v=230.0 + (k % 3) * 0.5,
                    i=100.0 + k * 2.0,
                    p=200.0 + 25.0 * k,
                    q=40.0 + 3.0 * k,
                    freq=50.0 + (k % 2) * 0.02,
                    amb=25.0 + (k % 4) * 0.4,
                ),
            }
            for k in range(12)
        ]
        pipe_res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 86400, "records": recs},
            ScientificPipelineConfig(execution_timestamp=self.t0 + timedelta(days=15), asset_spec=self.spec),
        )
        cfg = AnomalyDetectionConfig(
            enable_m7_drift=True,
            m7_config=DriftDetectorConfig(
                min_drift_samples=10,
                min_elapsed_hours=24.0 * 5,
                slope_thresholds_per_day={"loading_ratio_pu": 0.02},
                significance_alpha=0.05,
                page_hinkley_delta={"loading_ratio_pu": 0.01},
                page_hinkley_lambda={"loading_ratio_pu": 0.2},
            ),
        )
        aa = TransformerAnomalyEngine().assess(AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg))
        self.assertTrue(aa.anomaly_detected)
        self.assertTrue(aa.drift_detected)
        self.assertIsNotNone(aa.drift_score)
        self.assertEqual(aa.drift_score.unit, "ratio")

        # Insufficient samples -> INSUFFICIENT_EVIDENCE
        cfg_short = AnomalyDetectionConfig(
            enable_m7_drift=True,
            m7_config=DriftDetectorConfig(
                min_drift_samples=50,
                min_elapsed_hours=24.0,
                slope_thresholds_per_day={"loading_ratio_pu": 0.02},
            ),
        )
        aa_short = TransformerAnomalyEngine().assess(AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg_short))
        self.assertFalse(aa_short.drift_detected)
        self.assertIsNone(aa_short.drift_score)
        self.assertEqual(aa_short.detector_statuses["M7_DRIFT"].status, EvaluationStatus.INSUFFICIENT_EVIDENCE)


class TestStage47And48IntegrationAndCompactSerialization(unittest.TestCase):
    """Tests pipeline integration, digest compatibility, fault isolation, and pagination."""

    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 25, 0, 0, 0, tzinfo=timezone.utc)
        self.spec = _make_spec()

    def test_stage47_digest_and_run_id_compatibility_and_no_mutation(self) -> None:
        payload = {
            "asset_id": self.spec.asset_id,
            "nominal_interval_seconds": 900,
            "records": [{"timestamp": self.t0.isoformat(), "readings": _readings(p=300.0, q=400.0)}],
        }
        cfg_none = ScientificPipelineConfig(execution_timestamp=self.t0, asset_spec=self.spec)
        r_none = run_scientific_pipeline(payload, cfg_none)
        self.assertIsNone(r_none.anomaly_assessment)
        self.assertNotIn("anomaly", r_none.stage_status)

        anom_cfg = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(),
        )
        cfg_on = ScientificPipelineConfig(
            execution_timestamp=self.t0,
            asset_spec=self.spec,
            anomaly_config=anom_cfg,
        )
        cfg_on_later = ScientificPipelineConfig(
            execution_timestamp=self.t0 + timedelta(hours=5),
            asset_spec=self.spec,
            anomaly_config=anom_cfg,
        )
        r_on = run_scientific_pipeline(payload, cfg_on)
        r_on_later = run_scientific_pipeline(payload, cfg_on_later)

        self.assertNotEqual(r_none.config_digest, r_on.config_digest)
        self.assertNotEqual(r_none.run_id, r_on.run_id)
        self.assertEqual(r_on.config_digest, r_on_later.config_digest)
        self.assertEqual(r_on.run_id, r_on_later.run_id)
        self.assertEqual(r_on.stage_status["anomaly"], "EVALUATED")
        self.assertEqual(
            r_none.record_loadings[0].loading_ratio_pu.value,
            r_on.record_loadings[0].loading_ratio_pu.value,
        )
        json.dumps(r_on.to_dict(), allow_nan=False)
        json.dumps(r_on.to_compact_dict(), allow_nan=False)

    def test_stage47_detector_failure_fails_closed_safely(self) -> None:
        class BrokenDetector(AnomalyDetector):
            detector_id = "BROKEN_TEST"
            method_type = DetectorMethodType.DETERMINISTIC

            def evaluate(self, input_data, context):
                raise RuntimeError("boom")

        payload = {
            "asset_id": self.spec.asset_id,
            "nominal_interval_seconds": 900,
            "records": [{"timestamp": self.t0.isoformat(), "readings": _readings()}],
        }
        pipe_res = run_scientific_pipeline(
            payload, ScientificPipelineConfig(execution_timestamp=self.t0, asset_spec=self.spec)
        )
        aa = TransformerAnomalyEngine(detectors=[BrokenDetector()]).assess(
            AnomalyDetectionInput(pipeline_result=pipe_res, config=AnomalyDetectionConfig())
        )
        self.assertEqual(aa.evaluation_status, EvaluationStatus.FAILED_CLOSED.value)
        self.assertEqual(aa.detector_statuses["BROKEN_TEST"].status, EvaluationStatus.FAILED_CLOSED)
        self.assertTrue(any(i.code == "ERR_DETECTOR_EXECUTION_FAILED" for i in aa.issues))

    def test_stage48_critical_pagination_warning_cap_and_no_fabricated_ref(self) -> None:
        events = []
        # 120 CRITICAL events (must ALL be individually recoverable via pagination)
        for k in range(120):
            ts = self.t0 + timedelta(minutes=k)
            events.append(
                AnomalyEvent(
                    asset_id="TX-A45",
                    detector_id="M1_EXCURSION",
                    method_type=DetectorMethodType.DETERMINISTIC,
                    category=AnomalyCategory.LOADING,
                    attribution=AnomalyAttribution.OPERATIONAL_EXCURSION,
                    channel_name="loading_ratio_pu",
                    severity=IssueSeverity.CRITICAL,
                    start_time=ts,
                    end_time=ts,
                    duration_seconds=0.0,
                    sample_count=1,
                    quality=MeasurementQuality.GOOD,
                    evidence=EvidenceClassification.CALCULATED,
                    observed_peak=Measurement(1.5, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, ts),
                    message=f"Critical event {k}",
                )
            )
        # 80 WARNING + 30 INFO events
        for k in range(80):
            ts = self.t0 + timedelta(minutes=200 + k)
            events.append(
                AnomalyEvent(
                    asset_id="TX-A45",
                    detector_id="M2_RATE_OF_CHANGE",
                    method_type=DetectorMethodType.DETERMINISTIC,
                    category=AnomalyCategory.LOADING,
                    attribution=AnomalyAttribution.BEHAVIORAL_DEVIATION,
                    channel_name="loading_ratio_pu",
                    severity=IssueSeverity.WARNING,
                    start_time=ts,
                    end_time=ts,
                    duration_seconds=0.0,
                    sample_count=1,
                    quality=MeasurementQuality.GOOD,
                    evidence=EvidenceClassification.CALCULATED,
                    message=f"Warning event {k}",
                )
            )
        for k in range(30):
            ts = self.t0 + timedelta(minutes=400 + k)
            events.append(
                AnomalyEvent(
                    asset_id="TX-A45",
                    detector_id="M5_TELEMETRY_INTEGRITY",
                    method_type=DetectorMethodType.DETERMINISTIC,
                    category=AnomalyCategory.TELEMETRY_SENSOR,
                    attribution=AnomalyAttribution.DATA_QUALITY_OBSERVATION,
                    channel_name="cadence:info",
                    severity=IssueSeverity.INFO,
                    start_time=ts,
                    end_time=ts,
                    duration_seconds=0.0,
                    sample_count=1,
                    quality=MeasurementQuality.SUSPECT,
                    evidence=EvidenceClassification.CALCULATED,
                    message=f"Info event {k}",
                )
            )

        aa = AnomalyAssessmentResult(
            is_computed=True,
            anomaly_detected=True,
            asset_id="TX-A45",
            evaluation_status=EvaluationStatus.EVALUATED.value,
            time_window_start=self.t0,
            time_window_end=self.t0 + timedelta(minutes=430),
            events=events,
            data_quality_event_count=30,
            qualifying_anomaly_event_count=200,
        )

        # Page through all CRITICAL events deterministically
        crit_only = [e for e in events if e.severity == IssueSeverity.CRITICAL]
        pages = paginate_critical_events(crit_only, page_size=25)
        self.assertEqual(len(pages), 5)
        recovered_ids = [item["event_id"] for p in pages for item in p["events"]]
        self.assertEqual(len(recovered_ids), 120)
        self.assertEqual(len(set(recovered_ids)), 120)

        # Compact block with warning/info cap=10 and page_size=25
        compact = serialize_compact_anomaly_assessment(
            aa, warning_info_cap=10, critical_page_size=25, critical_page_index=0
        )
        self.assertEqual(compact["schema_version"], COMPACT_ANOMALY_SCHEMA_VERSION)
        self.assertIsNone(compact["audit_artifact_ref"])
        self.assertEqual(compact["event_counts_total"], 230)
        self.assertEqual(compact["event_counts_by_severity"], {"CRITICAL": 120, "WARNING": 80, "INFO": 30})
        self.assertEqual(compact["critical_event_pagination"]["total_pages"], 5)
        self.assertEqual(compact["critical_event_pagination"]["returned_critical_count"], 25)
        self.assertEqual(compact["critical_event_pagination"]["pending_critical_count"], 95)
        self.assertEqual(len(compact["warning_info_events"]), 10)
        self.assertEqual(compact["omitted_warning_count"], 70)
        self.assertEqual(compact["omitted_info_count"], 30)
        self.assertIn("non_critical_events_beyond_cap", compact["omissions"])
        self.assertIn("critical_events_on_other_pages", compact["omissions"])
        # Readable measurement object check
        obs_p = compact["critical_events"][0]["observed_peak"]
        self.assertEqual(set(obs_p.keys()), {"value", "unit", "quality", "evidence"})
        json.dumps(compact, allow_nan=False)

        # Empty assessment serialization
        empty_c = serialize_compact_anomaly_assessment(AnomalyAssessmentResult())
        self.assertEqual(empty_c["event_counts_total"], 0)
        self.assertIsNone(empty_c["audit_artifact_ref"])
        json.dumps(empty_c, allow_nan=False)


class TestAuditRemediationFA1ToFA9(unittest.TestCase):
    """Targeted regression tests for independent audit findings F-A1 through F-A9."""

    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
        self.spec = _make_spec()

    def _bl(self, asset_id: str = "TX-A45") -> AnomalyBaselineSpec:
        return AnomalyBaselineSpec(
            baseline_id="BL-AUD",
            asset_id=asset_id,
            feature_stats={
                "loading_ratio_pu": FeatureBaselineStats("loading_ratio_pu", "pu", 0.6, 0.1, 40)
            },
        )

    def _anom_m1(self, **m1_kwargs) -> AnomalyDetectionConfig:
        return AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(**m1_kwargs),
        )

    def test_fa1_baseline_without_anomaly_config_rejected_and_historical_digest_preserved(self) -> None:
        import hashlib
        from dataclasses import fields as dc_fields
        from scientific.pipeline.runner import _canonicalize_config_value, _compute_config_digest

        # Baseline only -> ValueError
        with self.assertRaises(ValueError):
            ScientificPipelineConfig(
                execution_timestamp=self.t0,
                asset_spec=self.spec,
                anomaly_config=None,
                anomaly_baseline_spec=self._bl(),
            )

        # L-04: Verify exact frozen pre-4.7 field tuple AND byte-for-byte pinned historical digests
        # (no decision fields = 12a91a84..., anomaly only = 6059c4c0... verified against commit 6a18d1f).
        FROZEN_PRE_47_FIELDS = (
            "asset_spec",
            "validation_config",
            "strict_parsing",
            "max_gap_seconds",
            "thermal_config",
            "imbalance_config",
            "pipeline_version",
            "standards_referenced",
            "assumptions_applied",
        )
        c_none = ScientificPipelineConfig(execution_timestamp=self.t0, asset_spec=self.spec)
        hist_fields = {
            name: _canonicalize_config_value(getattr(c_none, name))
            for name in FROZEN_PRE_47_FIELDS
        }
        hist_digest = hashlib.sha256(
            json.dumps(hist_fields, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        self.assertEqual(_compute_config_digest(c_none), hist_digest)

        # Also assert explicit pinned baseline digests for TX-AUDIT fixture from commit 6a18d1f
        from scientific.anomaly.contracts import ExcursionDetectorConfig
        from scientific.contracts.enums import CoolingType, InsulationClass, WindingMaterial
        from scientific.contracts.asset import TransformerAssetSpec
        audit_spec = TransformerAssetSpec(
            asset_id="TX-AUDIT",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=415.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )
        audit_t0 = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        audit_no_dec = ScientificPipelineConfig(execution_timestamp=audit_t0, asset_spec=audit_spec)
        self.assertEqual(
            _compute_config_digest(audit_no_dec),
            "12a91a84e35b2cb5bd8f6ca8b649f27a96fe8a3d52bbcd6d88c3aa542da5fdd5",
        )
        audit_anom = ScientificPipelineConfig(
            execution_timestamp=audit_t0,
            asset_spec=audit_spec,
            anomaly_config=AnomalyDetectionConfig(
                enable_m1_excursions=True,
                m1_config=ExcursionDetectorConfig(min_consecutive_samples=1),
            ),
        )
        self.assertEqual(
            _compute_config_digest(audit_anom),
            "6059c4c0d16b531ff4bdb75dd2ae7e6c0be934603c0846f8a38e637892918c1a",
        )

        # Anomaly config only and both supplied -> valid and distinct digests
        c_anom = ScientificPipelineConfig(
            execution_timestamp=self.t0, asset_spec=self.spec, anomaly_config=self._anom_m1()
        )
        c_both = ScientificPipelineConfig(
            execution_timestamp=self.t0,
            asset_spec=self.spec,
            anomaly_config=self._anom_m1(),
            anomaly_baseline_spec=self._bl(),
        )
        self.assertNotEqual(_compute_config_digest(c_none), _compute_config_digest(c_anom))
        self.assertNotEqual(_compute_config_digest(c_anom), _compute_config_digest(c_both))

    def test_fa2_baseline_asset_mismatch_fails_closed_preserving_steps_1_to_6(self) -> None:
        payload = {
            "asset_id": self.spec.asset_id,
            "nominal_interval_seconds": 900,
            "records": [{"timestamp": self.t0.isoformat(), "readings": _readings(p=300.0, q=100.0)}],
        }
        # Matching asset succeeds
        r_ok = run_scientific_pipeline(
            payload,
            ScientificPipelineConfig(
                execution_timestamp=self.t0,
                asset_spec=self.spec,
                anomaly_config=self._anom_m1(),
                anomaly_baseline_spec=self._bl(self.spec.asset_id),
            ),
        )
        self.assertIsNotNone(r_ok.anomaly_assessment)
        self.assertEqual(r_ok.stage_status["anomaly"], "EVALUATED")

        # Mismatched baseline asset fails closed (no unhandled ValueError), preserving Steps 1-6
        r_mm = run_scientific_pipeline(
            payload,
            ScientificPipelineConfig(
                execution_timestamp=self.t0,
                asset_spec=self.spec,
                anomaly_config=self._anom_m1(),
                anomaly_baseline_spec=self._bl("TX-OTHER-999"),
            ),
        )
        self.assertIsInstance(r_mm, ScientificPipelineResult)
        self.assertEqual(r_mm.stage_status["anomaly"], "SKIPPED_UPSTREAM_FAILED")
        self.assertIsNone(r_mm.anomaly_assessment)
        self.assertEqual(len(r_mm.electrical_features), 1)
        self.assertEqual(len(r_mm.record_loadings), 1)
        self.assertEqual(
            r_mm.record_loadings[0].loading_ratio_pu.value,
            r_ok.record_loadings[0].loading_ratio_pu.value,
        )
        self.assertTrue(
            any(
                i.code == "ERR_ASSET_ID_MISMATCH"
                and i.severity == IssueSeverity.CRITICAL
                and i.field_name == "anomaly_baseline_spec.asset_id"
                for i in r_mm.issues
            )
        )

    def test_fa3_m7_order_independence_duplicate_rejection_and_reference_math(self) -> None:
        import math

        # Hand-calculated reference case
        pts = [
            (self.t0 + timedelta(days=0), 1.0),
            (self.t0 + timedelta(days=1), 2.0),
            (self.t0 + timedelta(days=2), 2.0),
            (self.t0 + timedelta(days=3), 5.0),
        ]
        exp_var = (4 * 3 * 13 - 18) / 18.0
        exp_z = 4.0 / math.sqrt(exp_var)
        exp_p = math.erfc(abs(exp_z) / math.sqrt(2.0))

        for ordered in (pts, list(reversed(pts)), [pts[2], pts[0], pts[3], pts[1]]):
            stats = compute_theil_sen_and_mann_kendall(ordered)
            self.assertIsNotNone(stats)
            self.assertEqual(stats["mann_kendall_s"], 5)
            self.assertEqual(stats["pair_count"], 6)
            self.assertEqual(stats["total_pairs"], 6)
            self.assertAlmostEqual(stats["slope_per_day"], 7.0 / 6.0, places=10)
            self.assertAlmostEqual(stats["mann_kendall_tau"], 5.0 / 6.0, places=10)
            self.assertAlmostEqual(stats["mann_kendall_z"], exp_z, places=10)
            self.assertAlmostEqual(stats["mann_kendall_p_value"], exp_p, places=10)

        # Duplicate timestamps (equal or differing values) MUST be rejected consistently
        self.assertIsNone(
            compute_theil_sen_and_mann_kendall(
                [(self.t0, 1.0), (self.t0, 1.0), (self.t0 + timedelta(days=1), 2.0)]
            )
        )
        self.assertIsNone(
            compute_theil_sen_and_mann_kendall(
                [(self.t0, 1.0), (self.t0, 10.0), (self.t0 + timedelta(days=1), 2.0)]
            )
        )
        self.assertIsNone(compute_theil_sen_and_mann_kendall([(self.t0, 1.0), (self.t0, 2.0), (self.t0, 3.0)]))

        # All values identical at distinct timestamps -> slope=0, S=0, tau=0, z=0, p=1
        ties = compute_theil_sen_and_mann_kendall([(self.t0 + timedelta(days=k), 5.0) for k in range(5)])
        self.assertEqual(ties["slope_per_day"], 0.0)
        self.assertEqual(ties["mann_kendall_s"], 0)
        self.assertEqual(ties["mann_kendall_tau"], 0.0)
        self.assertEqual(ties["mann_kendall_p_value"], 1.0)

        # Missing timestamps & non-finite/bool values filtered cleanly
        dirty = [(None, 1.0), (self.t0, True), (self.t0, float("nan"))] + pts
        cleaned_stats = compute_theil_sen_and_mann_kendall(dirty)
        self.assertEqual(cleaned_stats["mann_kendall_s"], 5)

        # DriftDetector emits explicit WARN_DUPLICATE_DRIFT_TIMESTAMPS when GOOD records share a UTC timestamp
        dup_loadings = [
            TransformerLoadingResult(
                is_computed=True,
                loading_ratio_pu=Measurement(
                    0.5 + 0.1 * k,
                    "pu",
                    EvidenceClassification.CALCULATED,
                    MeasurementQuality.GOOD,
                    self.t0 + timedelta(days=k if k != 1 else 0),
                ),
            )
            for k in range(6)
        ]
        pipe_dup = ScientificPipelineResult(
            run_id="run-fa3-dup",
            asset_id=self.spec.asset_id,
            time_window_start=self.t0,
            time_window_end=self.t0 + timedelta(days=5),
            pipeline_version="0.2.0-step1",
            provenance=None,
            validation_summary=None,
            record_loadings=dup_loadings,
        )
        aa = TransformerAnomalyEngine().assess(
            AnomalyDetectionInput(
                pipeline_result=pipe_dup,
                config=AnomalyDetectionConfig(
                    enable_m7_drift=True,
                    m7_config=DriftDetectorConfig(
                        min_drift_samples=4,
                        min_elapsed_hours=24.0,
                        slope_thresholds_per_day={"loading_ratio_pu": 0.01},
                    ),
                ),
            )
        )
        self.assertFalse(aa.drift_detected)
        self.assertTrue(any(i.code == "WARN_DUPLICATE_DRIFT_TIMESTAMPS" for i in aa.issues))

    def test_fa4_m7_physical_rate_units_and_ratio_score(self) -> None:
        # Test A/day, kVA/day, degC/day, pu/day, and dimensionless ratio/day
        recs = [
            {
                "timestamp": (self.t0 + timedelta(days=k)).isoformat(),
                "readings": _readings(
                    v=230.0 + (k % 3) * 0.5,
                    i=100.0 + k * 10.0,
                    p=200.0 + k * 25.0,
                    q=50.0 + k * 5.0,
                    freq=50.0 + (k % 2) * 0.02,
                    amb=20.0 + k * 2.0,
                ),
            }
            for k in range(10)
        ]
        pipe_res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 86400, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0 + timedelta(days=15),
                asset_spec=self.spec,
                thermal_config=ThermalPipelineConfig(
                    insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                    thermal_model_standard=ThermalModelStandard.IEEE,
                    aging_standard=AgingStandardPreference.IEEE,
                    thermal_parameters=_make_thermal_params(self.spec.asset_id),
                    continuity_tolerance_seconds=172800.0,
                    top_oil_temp_by_ts={self.t0 + timedelta(days=k): 60.0 + k * 3.0 for k in range(10)},
                    hot_spot_temp_by_ts={self.t0 + timedelta(days=k): 80.0 + k * 4.0 for k in range(10)},
                ),
            ),
        )
        cfg = AnomalyDetectionConfig(
            enable_m7_drift=True,
            m7_config=DriftDetectorConfig(
                min_drift_samples=8,
                min_elapsed_hours=24.0 * 4,
                slope_thresholds_per_day={
                    "loading_ratio_pu": 0.01,
                    "i_a_rms": 1.0,
                    "apparent_power_kva": 5.0,
                    "top_oil_temp_c": 0.5,
                },
            ),
        )
        aa = TransformerAnomalyEngine().assess(AnomalyDetectionInput(pipeline_result=pipe_res, config=cfg))
        by_ch = {e.channel_name: e for e in aa.events if e.detector_id == "M7_DRIFT"}
        self.assertEqual(by_ch["loading_ratio_pu:trend"].observed_peak.unit, "pu/day")
        self.assertEqual(by_ch["i_a_rms:trend"].observed_peak.unit, "A/day")
        self.assertEqual(by_ch["apparent_power_kva:trend"].observed_peak.unit, "kVA/day")
        self.assertEqual(by_ch["top_oil_temp_c:trend"].observed_peak.unit, "degC/day")
        for ev in by_ch.values():
            self.assertEqual(ev.peak_score.unit, "ratio")
            self.assertEqual(ev.peak_score.metadata["score_method"], "THEIL_SEN_MANN_KENDALL")

    def test_fa5_m1_bisect_cycle_counting_accuracy_and_boundaries(self) -> None:
        # Cycle 1: [t0, t2] with overloaded t0, t1 and normal terminator t2 -> sample_count=2
        # Normal: t3
        # Cycle 2: [t4, t5] with overloaded t4, t5 (open at end) -> sample_count=2
        ps = [550.0, 560.0, 300.0, 310.0, 580.0, 590.0]
        recs = [
            {"timestamp": (self.t0 + timedelta(minutes=15 * k)).isoformat(), "readings": _readings(p=p, q=10.0 + k)}
            for k, p in enumerate(ps)
        ]
        res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0 + timedelta(days=1),
                asset_spec=self.spec,
                anomaly_config=self._anom_m1(),
            ),
        )
        load_evs = sorted(
            [e for e in res.anomaly_assessment.events if e.channel_name == "loading_ratio_pu"],
            key=lambda e: e.start_time,
        )
        self.assertEqual(len(load_evs), 2)
        self.assertEqual(load_evs[0].sample_count, 2)
        self.assertEqual(load_evs[1].sample_count, 2)

    def test_fa6_m1_use_asset_operational_limits_false_disables_overload_events(self) -> None:
        # p=750 kW (1.5 pu overload) AND v=265 V (high voltage vs explicit 1.05 pu = 242.5 V)
        recs = [{"timestamp": self.t0.isoformat(), "readings": _readings(v=265.0, p=750.0, q=10.0)}]
        r_on = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0,
                asset_spec=self.spec,
                anomaly_config=self._anom_m1(
                    use_asset_operational_limits=True, voltage_lower_pu=0.95, voltage_upper_pu=1.05
                ),
            ),
        )
        self.assertIn("loading_ratio_pu", {e.channel_name for e in r_on.anomaly_assessment.events})

        r_off = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0,
                asset_spec=self.spec,
                anomaly_config=self._anom_m1(
                    use_asset_operational_limits=False, voltage_lower_pu=0.95, voltage_upper_pu=1.05
                ),
            ),
        )
        ch_off = {e.channel_name for e in r_off.anomaly_assessment.events}
        self.assertNotIn("loading_ratio_pu", ch_off)
        self.assertIn("v_a_rms", ch_off)

    def test_fa7_m1_missing_asset_spec_reports_skipped_status(self) -> None:
        recs = [{"timestamp": self.t0.isoformat(), "readings": _readings(v=265.0, p=300.0, q=10.0)}]
        # spec=None with explicit voltage limits cannot establish nominal voltage base
        r_v = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0,
                asset_spec=None,
                anomaly_config=self._anom_m1(
                    use_asset_operational_limits=False, voltage_lower_pu=0.95, voltage_upper_pu=1.05
                ),
            ),
        )
        self.assertEqual(
            r_v.anomaly_assessment.detector_statuses["M1_EXCURSION"].status,
            EvaluationStatus.SKIPPED_MISSING_ASSET_SPEC,
        )

    def test_fa8_m2_uses_explicit_rate_limit_rule_only(self) -> None:
        from scientific.validation.contracts import PhysicalBoundaryRule
        from scientific.validation.rules import ValidationConfig

        recs = [
            {"timestamp": self.t0.isoformat(), "readings": _readings(p=300.0, q=10.0)},
            {"timestamp": (self.t0 + timedelta(minutes=15)).isoformat(), "readings": _readings(p=450.0, q=12.0)},
        ]
        # High explicit RateLimitRule (0.5 pu) should NOT trigger even with tight unrelated validation config
        val_cfg = ValidationConfig()
        res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0 + timedelta(hours=1),
                asset_spec=self.spec,
                validation_config=val_cfg,
                anomaly_config=AnomalyDetectionConfig(
                    enable_m2_rate_of_change=True,
                    m2_config=RateOfChangeDetectorConfig({"loading_ratio_pu": RateLimitRule("pu", max_step_abs=0.5)}),
                ),
            ),
        )
        self.assertEqual(res.anomaly_assessment.events, [])
        self.assertTrue(PhysicalBoundaryRule("v", 0.0, 1000.0, max_rate_of_change_per_second=1.0))

    def test_fa9_m1_repeated_excursion_preserves_category_and_drift_false(self) -> None:
        recs = [
            {"timestamp": (self.t0 + timedelta(minutes=15 * k)).isoformat(), "readings": _readings(p=p, q=10.0 + k)}
            for k, p in enumerate([550.0, 300.0, 560.0])
        ]
        res = run_scientific_pipeline(
            {"asset_id": self.spec.asset_id, "nominal_interval_seconds": 900, "records": recs},
            ScientificPipelineConfig(
                execution_timestamp=self.t0 + timedelta(hours=2),
                asset_spec=self.spec,
                anomaly_config=self._anom_m1(min_episode_count_for_repeat=2),
            ),
        )
        aa = res.anomaly_assessment
        self.assertTrue(aa.anomaly_detected)
        self.assertFalse(aa.drift_detected)
        rep = [e for e in aa.events if e.channel_name == "loading_ratio_pu:repeated"]
        self.assertEqual(len(rep), 1)
        self.assertEqual(rep[0].category, AnomalyCategory.LOADING)
        self.assertEqual(rep[0].attribution, AnomalyAttribution.OPERATIONAL_EXCURSION)


if __name__ == "__main__":
    unittest.main()
