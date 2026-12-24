"""
GridPulse — Stage 3.7.2 End-to-End Deterministic Scientific Pipeline Tests
Exercises the real Steps 1–6 engines (zero mocked engines) through
run_scientific_pipeline() and validates contracts, identity, strict UTC,
sidecar alignment, quality/evidence propagation, determinism, and strict JSON.
"""

from datetime import datetime, timedelta, timezone
import json
from typing import Any, Dict, List, Optional
import unittest

from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    AgingStandardPreference,
    CoolingType,
    EvidenceClassification,
    InsulationClass,
    InsulationSystemType,
    IssueSeverity,
    MeasurementQuality,
    ParameterSourceClass,
    ThermalModelStandard,
    WindingMaterial,
)
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import ScientificRunResult
from scientific.imbalance.contracts import ThreePhaseQuantity
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.pipeline import (
    ImbalancePipelineConfig,
    ScientificPipelineConfig,
    ScientificPipelineResult,
    ThermalPipelineConfig,
    run_scientific_pipeline,
)
from scientific.thermal.contracts import ProvenancedParameter, ThermalModelParameters


def _make_asset_spec(asset_id: str = "TX-PIPE-01", rated_kva: float = 500.0) -> TransformerAssetSpec:
    return TransformerAssetSpec(
        asset_id=asset_id,
        rated_power_kva=rated_kva,
        primary_voltage_v=11000.0,
        secondary_voltage_v=433.0,
        rated_frequency_hz=50.0,
        phases=3,
        cooling_type=CoolingType.ONAN,
        winding_material=WindingMaterial.COPPER,
        insulation_class=InsulationClass.CLASS_A_105,
        operational_limits=OperationalLimits(
            max_continuous_loading_pu=1.0,
            emergency_loading_pu=1.4,
        ),
    )


def _prov(name: str, value: float, unit: str, asset_id: str = "TX-PIPE-01") -> ProvenancedParameter:
    return ProvenancedParameter(
        parameter_name=name,
        value=value,
        unit=unit,
        source_class=ParameterSourceClass.FACTORY_TEST,
        reference_document="FAT-2026-001",
        is_verified=True,
        applicable_asset_id=asset_id,
    )


def _make_thermal_params(asset_id: str = "TX-PIPE-01") -> ThermalModelParameters:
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


def _make_readings(
    *,
    p: Optional[float] = 300.0,
    q: Optional[float] = 100.0,
    s: Optional[float] = None,
    va: Optional[float] = 230.0,
    vb: Optional[float] = 228.0,
    vc: Optional[float] = 232.0,
    ia: Optional[float] = 100.0,
    ib: Optional[float] = 98.0,
    ic: Optional[float] = 102.0,
    freq: Optional[float] = 50.0,
    amb: Optional[float] = 30.0,
    p_unit: str = "kW",
    q_unit: str = "kVAR",
    s_unit: str = "kVA",
    amb_flag: Optional[str] = None,
    v_flag: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = [
        {"channel_tag": "v_a", "raw_value": va, "source_unit": "V", "raw_status_flag": v_flag},
        {"channel_tag": "v_b", "raw_value": vb, "source_unit": "V", "raw_status_flag": v_flag},
        {"channel_tag": "v_c", "raw_value": vc, "source_unit": "V", "raw_status_flag": v_flag},
        {"channel_tag": "i_a", "raw_value": ia, "source_unit": "A"},
        {"channel_tag": "i_b", "raw_value": ib, "source_unit": "A"},
        {"channel_tag": "i_c", "raw_value": ic, "source_unit": "A"},
        {"channel_tag": "frequency", "raw_value": freq, "source_unit": "Hz"},
        {"channel_tag": "p", "raw_value": p, "source_unit": p_unit},
        {"channel_tag": "q", "raw_value": q, "source_unit": q_unit},
        {"channel_tag": "ambient_temp", "raw_value": amb, "source_unit": "degC", "raw_status_flag": amb_flag},
    ]
    if s is not None:
        items.append({"channel_tag": "s", "raw_value": s, "source_unit": s_unit})
    return items


def _make_v_phasor(asset_id: str, ts: datetime, va: float = 230.0) -> ThreePhaseQuantity:
    def _m(v: float, u: str) -> Measurement[float]:
        return Measurement(v, u, EvidenceClassification.MEASURED, MeasurementQuality.GOOD, ts)

    return ThreePhaseQuantity.from_phasors(
        mag_a=_m(va, "V"),
        ang_a=_m(0.0, "degrees"),
        mag_b=_m(228.0, "V"),
        ang_b=_m(-120.0, "degrees"),
        mag_c=_m(232.0, "V"),
        ang_c=_m(120.0, "degrees"),
        asset_id=asset_id,
        timestamp=ts,
    )


def _assert_exact_builtin_str_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert type(k) is str, f"Non-builtin str key: {type(k).__name__} ({k!r})"
            _assert_exact_builtin_str_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_exact_builtin_str_keys(item)


class TestDeterministicScientificPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.asset_id = "TX-PIPE-01"
        self.spec = _make_asset_spec(self.asset_id)
        self.exec_ts = datetime(2026, 12, 24, 16, 0, 0, tzinfo=timezone.utc)
        self.t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(minutes=15)
        self.t2 = self.t0 + timedelta(minutes=30)

    def _base_config(
        self,
        *,
        asset_spec: Optional[TransformerAssetSpec] = None,
        with_thermal: bool = True,
        with_phasors: bool = False,
        exec_ts: Optional[datetime] = None,
        oil_map: Optional[Dict[datetime, Optional[float]]] = None,
        hs_map: Optional[Dict[datetime, Optional[float]]] = None,
        amb_map: Optional[Dict[datetime, Optional[float]]] = None,
    ) -> ScientificPipelineConfig:
        thermal_cfg = (
            ThermalPipelineConfig(
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                thermal_parameters=_make_thermal_params(
                    asset_spec.asset_id if asset_spec is not None else self.asset_id
                ),
                continuity_tolerance_seconds=1800.0,
                ambient_temp_by_ts=amb_map,
                top_oil_temp_by_ts=oil_map,
                hot_spot_temp_by_ts=hs_map,
            )
            if with_thermal
            else None
        )
        imb_cfg = (
            ImbalancePipelineConfig(
                voltage_phasors_by_ts={
                    self.t0: _make_v_phasor(self.asset_id, self.t0, 230.0),
                    self.t1: _make_v_phasor(self.asset_id, self.t1, 229.0),
                },
            )
            if with_phasors
            else None
        )
        return ScientificPipelineConfig(
            execution_timestamp=exec_ts or self.exec_ts,
            asset_spec=asset_spec,
            thermal_config=thermal_cfg,
            imbalance_config=imb_cfg,
        )

    def _valid_payload(self) -> Dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(p=300.0, q=400.0)},
                {"timestamp": self.t1.isoformat(), "readings": _make_readings(p=240.0, q=320.0)},
            ],
        }

    # 1. Valid complete payload through Steps 1–6
    def test_01_valid_complete_payload_through_steps_1_to_6(self) -> None:
        cfg = self._base_config(
            asset_spec=self.spec,
            with_thermal=True,
            with_phasors=True,
            oil_map={self.t0: 75.0, self.t1: 72.0},
            hs_map={self.t0: 95.0, self.t1: 90.0},
        )
        res = run_scientific_pipeline(self._valid_payload(), cfg)
        self.assertIsInstance(res, ScientificPipelineResult)
        self.assertEqual(res.asset_id, self.asset_id)
        for st in ("ingestion", "validation", "features", "loading", "phase_imbalance", "thermal"):
            self.assertEqual(res.stage_status[st], "COMPLETED", msg=f"stage={st}: {res.stage_status}")

        self.assertEqual(len(res.electrical_features), 2)
        self.assertAlmostEqual(res.electrical_features[0].apparent_power_kva.value, 500.0)
        self.assertAlmostEqual(res.electrical_features[0].power_factor_calculated.value, 0.6)
        self.assertEqual(len(res.record_loadings), 2)
        self.assertAlmostEqual(res.record_loadings[0].loading_ratio_pu.value, 1.0)
        self.assertAlmostEqual(res.record_loadings[1].loading_ratio_pu.value, 0.8)
        self.assertIsNotNone(res.batch_loading)
        self.assertTrue(res.batch_loading.is_computed)
        self.assertEqual(len(res.phase_imbalances), 2)
        self.assertIsNotNone(res.phase_imbalances[0].voltage_symmetrical_components)
        self.assertEqual(len(res.thermal_states), 2)
        self.assertEqual(res.thermal_states[0].top_oil_temp_c.unit, "degC")
        self.assertEqual(res.thermal_states[0].top_oil_rise_k.unit, "K")
        self.assertEqual(res.thermal_states[0].cumulative_aging_hours.unit, "hours")
        self.assertEqual(res.thermal_states[0].loss_of_life_percent.unit, "percent")
        self.assertIsNotNone(res.provenance)
        self.assertEqual(len(res.provenance.telemetry_digest), 64)
        self.assertIn("CALCULATED", res.provenance.evidence_tally)
        self.assertIn("MEASURED", res.provenance.evidence_tally)

        # Projection to legacy ScientificRunResult preserves existing contract
        legacy = res.to_single_record_run_result()
        self.assertIsInstance(legacy, ScientificRunResult)
        json.dumps(legacy.to_dict(), allow_nan=False)

    # 2. Missing measurements remain missing (never zero-filled)
    def test_02_missing_measurements_and_loading_gaps_no_zero_fill(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(p=None, q=None, s=None)},
                {"timestamp": self.t1.isoformat(), "readings": _make_readings(p=300.0, q=400.0)},
            ],
        }
        res = run_scientific_pipeline(payload, self._base_config(asset_spec=self.spec, with_thermal=True))
        self.assertIsNone(res.electrical_features[0].apparent_power_kva)
        self.assertFalse(res.record_loadings[0].is_computed)
        self.assertEqual(res.record_loadings[0].loading_ratio_pu.quality, MeasurementQuality.MISSING)
        self.assertIsNone(res.record_loadings[0].loading_ratio_pu.value)
        self.assertEqual(res.record_loadings[0].loading_ratio_pu.evidence, EvidenceClassification.UNKNOWN)
        self.assertTrue(res.record_loadings[1].is_computed)
        self.assertAlmostEqual(res.record_loadings[1].loading_ratio_pu.value, 1.0)
        self.assertTrue(res.thermal_states[0].is_thermal_quarantined)
        self.assertFalse(res.thermal_states[0].is_integration_complete)

    # 3. Invalid unit symbols & exact SI casing
    def test_03_invalid_units_and_si_casing_rejected(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {
                    "timestamp": self.t0.isoformat(),
                    "readings": _make_readings(p=3.0, q=4.0, s=1.0, p_unit="mW", q_unit="kVAR", s_unit="mVA"),
                },
            ],
        }
        res = run_scientific_pipeline(payload, self._base_config(asset_spec=self.spec, with_thermal=False))
        self.assertTrue(any(i.code == "ERR_UNSUPPORTED_UNIT" for i in res.issues))
        self.assertIsNone(res.electrical_features[0].apparent_power_kva)
        self.assertFalse(res.record_loadings[0].is_computed)

    # 4. Missing, padded, and mismatched asset IDs
    def test_04_asset_id_validation_and_mixed_asset_rejection(self) -> None:
        for bad_id in ("", "   ", " TX-PIPE-01", "TX-PIPE-01 "):
            payload = {
                "asset_id": bad_id,
                "nominal_interval_seconds": 900,
                "records": [{"timestamp": self.t0.isoformat(), "readings": _make_readings()}],
            }
            res = run_scientific_pipeline(payload, self._base_config(asset_spec=self.spec, with_thermal=False))
            self.assertIn(res.stage_status["ingestion"], ("FAILED_CLOSED", "COMPLETED"))
            self.assertTrue(
                any(i.code in ("ERR_ASSET_ID_MISMATCH", "ERR_INVALID_ASSET_ID") for i in res.issues),
                msg=f"bad_id={bad_id!r}, issues={res.issues}",
            )
            self.assertEqual(res.electrical_features, [])

        # Mixed-asset RawTelemetryBatch rejected before validation
        rec_a = RawTelemetryRecord(asset_id="TX-PIPE-01", timestamp=self.t0, readings=[])
        rec_b = RawTelemetryRecord(asset_id="TX-OTHER-99", timestamp=self.t1, readings=[])
        mixed = RawTelemetryBatch(asset_id="TX-PIPE-01", nominal_interval_seconds=900, records=[rec_a, rec_b])
        res_mix = run_scientific_pipeline(mixed, self._base_config(asset_spec=self.spec, with_thermal=False))
        self.assertEqual(res_mix.stage_status["validation"], "FAILED_CLOSED")
        self.assertTrue(any(i.code == "ERR_ASSET_ID_MISMATCH" for i in res_mix.issues))
        self.assertEqual(res_mix.electrical_features, [])

    # 5. Duplicate, conflicting, and out-of-order timestamps + sidecar alignment after sorting
    def test_05_out_of_order_sidecar_alignment_and_conflicting_duplicates(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                # Deliberately reversed order!
                {"timestamp": self.t1.isoformat(), "readings": _make_readings(p=240.0, q=320.0)},
                {
                    "timestamp": self.t0.isoformat(),
                    "readings": _make_readings(p=300.0, q=400.0)
                    + [{"channel_tag": "v_a", "raw_value": 215.0, "source_unit": "V"}],
                },
            ],
        }
        cfg = self._base_config(
            asset_spec=self.spec,
            with_thermal=True,
            oil_map={self.t0: 81.0, self.t1: 66.0},
            hs_map={self.t0: 101.0, self.t1: 86.0},
        )
        res = run_scientific_pipeline(payload, cfg)
        # Sidecars must follow exact UTC timestamps (sorted order: t0 then t1), NOT raw input index
        self.assertEqual(res.thermal_states[0].timestamp, self.t0)
        self.assertAlmostEqual(res.thermal_states[0].top_oil_temp_c.value, 81.0)
        self.assertAlmostEqual(res.thermal_states[0].hot_spot_temp_c.value, 101.0)
        self.assertEqual(res.thermal_states[1].timestamp, self.t1)
        self.assertAlmostEqual(res.thermal_states[1].top_oil_temp_c.value, 66.0)
        self.assertAlmostEqual(res.thermal_states[1].hot_spot_temp_c.value, 86.0)
        self.assertTrue(any(i.code == "WARN_TIMESTAMP_OUT_OF_ORDER" for i in res.issues))
        self.assertTrue(any(i.code == "WARN_DUPLICATE_CONFLICTING" for i in res.issues))

    # 6. Strict UTC enforcement (naive and non-UTC rejected)
    def test_06_strict_utc_enforcement(self) -> None:
        ist = timezone(timedelta(hours=5, minutes=30))
        with self.assertRaises(ValueError):
            ScientificPipelineConfig(execution_timestamp=datetime(2026, 12, 24, 16, 0, 0))
        with self.assertRaises(ValueError):
            ScientificPipelineConfig(execution_timestamp=datetime(2026, 12, 24, 21, 30, 0, tzinfo=ist))
        with self.assertRaises(ValueError):
            ThermalPipelineConfig(
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                top_oil_temp_by_ts={datetime(2026, 12, 24, 10, 0, 0, tzinfo=ist): 70.0},
            )

        payload_non_utc = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": "2026-12-24T15:30:00+05:30", "readings": _make_readings()},
            ],
        }
        res = run_scientific_pipeline(payload_non_utc, self._base_config(asset_spec=self.spec, with_thermal=False))
        self.assertEqual(res.stage_status["ingestion"], "COMPLETED")
        self.assertEqual(res.stage_status["features"], "SKIPPED_EMPTY_BATCH")
        self.assertTrue(
            any(i.code in ("ERR_NON_UTC_TIMESTAMP", "ERR_INVALID_TIMESTAMP") for i in res.issues)
        )

    # 7. GOOD vs SUSPECT ambient temperature handling (Decision #4)
    def test_07_suspect_ambient_excluded_from_thermal_good_accepted(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(amb=32.0, amb_flag="GOOD")},
                {"timestamp": self.t1.isoformat(), "readings": _make_readings(amb=34.0, amb_flag="SUSPECT")},
            ],
        }
        res = run_scientific_pipeline(payload, self._base_config(asset_spec=self.spec, with_thermal=True))
        self.assertIsNotNone(res.thermal_states[0].ambient_temp_c)
        self.assertAlmostEqual(res.thermal_states[0].ambient_temp_c.value, 32.0)
        self.assertIsNone(res.thermal_states[1].ambient_temp_c)
        self.assertTrue(
            any(
                i.code == "WARN_AMBIENT_TEMP_EXCLUDED"
                and i.timestamp == self.t1
                and "SUSPECT" in i.message
                for i in res.issues
            )
        )

    # 8. BAD and OUT_OF_RANGE quality preservation
    def test_08_bad_and_out_of_range_quality_preserved(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(va=-50.0, v_flag="BAD")},
                {"timestamp": self.t1.isoformat(), "readings": _make_readings(va=250000.0)},
            ],
        }
        res = run_scientific_pipeline(payload, self._base_config(asset_spec=self.spec, with_thermal=False))
        self.assertEqual(res.electrical_features[0].v_a_rms.quality, MeasurementQuality.BAD)
        self.assertIn(
            res.electrical_features[1].v_a_rms.quality,
            (MeasurementQuality.OUT_OF_RANGE, MeasurementQuality.BAD),
        )
        self.assertEqual(res.validation_summary.valid_records, 0)

    # 9. INFERRED and MODELED evidence preservation (non-upgrade)
    def test_09_inferred_and_modeled_evidence_preserved(self) -> None:
        def _reading(tag: str, val: float, unit: str, ts: datetime, flag: Optional[str] = None) -> RawTelemetryReading:
            return RawTelemetryReading(tag, val, unit, ts, raw_status_flag=flag)

        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.t0,
            readings=[
                _reading("v_a", 230.0, "V", self.t0),
                _reading("v_b", 230.0, "V", self.t0),
                _reading("v_c", 230.0, "V", self.t0),
                _reading("i_a", 100.0, "A", self.t0),
                _reading("i_b", 100.0, "A", self.t0),
                _reading("i_c", 100.0, "A", self.t0),
                _reading("frequency", 50.0, "Hz", self.t0),
                _reading("p", 300.0, "kW", self.t0),
                _reading("q", 400.0, "kVAR", self.t0),
                _reading("ambient_temp", 30.0, "degC", self.t0),
            ],
        )
        raw_batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=900, records=[rec])

        def _mp(v: float, u: str, ev: EvidenceClassification) -> Measurement[float]:
            return Measurement(v, u, ev, MeasurementQuality.GOOD, self.t0)

        v_inferred = ThreePhaseQuantity.from_phasors(
            mag_a=_mp(230.0, "V", EvidenceClassification.INFERRED),
            ang_a=_mp(0.0, "degrees", EvidenceClassification.MEASURED),
            mag_b=_mp(228.0, "V", EvidenceClassification.MEASURED),
            ang_b=_mp(-120.0, "degrees", EvidenceClassification.MEASURED),
            mag_c=_mp(232.0, "V", EvidenceClassification.MEASURED),
            ang_c=_mp(120.0, "degrees", EvidenceClassification.MEASURED),
            asset_id=self.asset_id,
            timestamp=self.t0,
        )
        i_modeled = ThreePhaseQuantity.from_phasors(
            mag_a=_mp(100.0, "A", EvidenceClassification.MODELED),
            ang_a=_mp(0.0, "degrees", EvidenceClassification.MEASURED),
            mag_b=_mp(98.0, "A", EvidenceClassification.MEASURED),
            ang_b=_mp(-120.0, "degrees", EvidenceClassification.MEASURED),
            mag_c=_mp(102.0, "A", EvidenceClassification.MEASURED),
            ang_c=_mp(120.0, "degrees", EvidenceClassification.MEASURED),
            asset_id=self.asset_id,
            timestamp=self.t0,
        )
        cfg = ScientificPipelineConfig(
            execution_timestamp=self.exec_ts,
            asset_spec=self.spec,
            thermal_config=ThermalPipelineConfig(
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                thermal_parameters=_make_thermal_params(self.asset_id),
                continuity_tolerance_seconds=1800.0,
                top_oil_temp_by_ts={self.t0: None},
            ),
            imbalance_config=ImbalancePipelineConfig(
                voltage_phasors_by_ts={self.t0: v_inferred},
                current_phasors_by_ts={self.t0: i_modeled},
            ),
        )
        res = run_scientific_pipeline(raw_batch, cfg)
        self.assertEqual(res.stage_status["ingestion"], "PROVIDED_BATCH")
        self.assertEqual(res.electrical_features[0].apparent_power_calculated_kva.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(res.record_loadings[0].loading_ratio_pu.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(
            res.phase_imbalances[0].voltage_unbalance_factor_vuf.evidence,
            EvidenceClassification.INFERRED,
        )
        self.assertEqual(
            res.phase_imbalances[0].current_unbalance_factor_cuf.evidence,
            EvidenceClassification.MODELED,
        )
        self.assertIsNotNone(res.provenance)
        self.assertGreater(res.provenance.evidence_tally.get("INFERRED", 0), 0)
        self.assertGreater(res.provenance.evidence_tally.get("MODELED", 0), 0)
        self.assertGreater(res.provenance.evidence_tally.get("CALCULATED", 0), 0)

    # 10. Thermal continuity gap severs integration
    def test_10_thermal_continuity_gap_marks_incomplete(self) -> None:
        t_far = self.t0 + timedelta(hours=3)
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(p=300.0, q=400.0)},
                {"timestamp": t_far.isoformat(), "readings": _make_readings(p=300.0, q=400.0)},
            ],
        }
        cfg = self._base_config(
            asset_spec=self.spec,
            with_thermal=True,
            oil_map={self.t0: 80.0},
            hs_map={self.t0: 100.0},
        )
        res = run_scientific_pipeline(payload, cfg)
        self.assertTrue(any(s.is_continuity_break for s in res.thermal_states))
        self.assertFalse(res.thermal_states[-1].is_integration_complete)

    # 11. Overflow, NaN, Inf, and extreme integers fail closed
    def test_11_non_finite_and_extreme_integer_inputs_fail_closed(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {
                    "timestamp": self.t0.isoformat(),
                    "readings": _make_readings(p=float("nan"), q=float("inf"), va=10**400),
                },
            ],
        }
        res = run_scientific_pipeline(payload, self._base_config(asset_spec=self.spec, with_thermal=True))
        self.assertTrue(
            any(i.severity == IssueSeverity.CRITICAL for i in res.issues)
        )
        # Strict JSON serialization must STILL succeed (no bare NaN/Inf!)
        d = res.to_dict()
        _assert_exact_builtin_str_keys(d)
        json.dumps(d, allow_nan=False)

    # 12. Repeated deterministic execution & run_id ignores execution_timestamp
    def test_12_repeated_execution_determinism_and_run_id_stability(self) -> None:
        payload = self._valid_payload()
        cfg1 = self._base_config(
            asset_spec=self.spec,
            with_thermal=True,
            with_phasors=True,
            exec_ts=datetime(2026, 12, 24, 16, 0, 0, tzinfo=timezone.utc),
            oil_map={self.t0: 75.0, self.t1: 72.0},
            hs_map={self.t0: 95.0, self.t1: 90.0},
        )
        cfg2 = self._base_config(
            asset_spec=self.spec,
            with_thermal=True,
            with_phasors=True,
            exec_ts=datetime(2026, 12, 25, 8, 30, 0, tzinfo=timezone.utc),
            oil_map={self.t0: 75.0, self.t1: 72.0},
            hs_map={self.t0: 95.0, self.t1: 90.0},
        )
        r1 = run_scientific_pipeline(payload, cfg1)
        r1_repeat = run_scientific_pipeline(payload, cfg1)
        r2_later_exec = run_scientific_pipeline(payload, cfg2)

        s1 = json.dumps(r1.to_dict(), sort_keys=True, allow_nan=False)
        s1_repeat = json.dumps(r1_repeat.to_dict(), sort_keys=True, allow_nan=False)
        self.assertEqual(s1, s1_repeat)
        self.assertEqual(r1.run_id, r2_later_exec.run_id)
        self.assertNotEqual(
            r1.provenance.execution_timestamp,
            r2_later_exec.provenance.execution_timestamp,
        )
        _assert_exact_builtin_str_keys(r1.to_dict())

    # 13. Multiple separate assets produce distinct run_ids & no cross-contamination
    def test_13_multiple_separate_assets_isolated(self) -> None:
        spec_a = _make_asset_spec("TX-A", 500.0)
        spec_b = _make_asset_spec("TX-B", 1000.0)
        p_a = {
            "asset_id": "TX-A",
            "nominal_interval_seconds": 900,
            "records": [{"timestamp": self.t0.isoformat(), "readings": _make_readings(p=300.0, q=400.0)}],
        }
        p_b = {
            "asset_id": "TX-B",
            "nominal_interval_seconds": 900,
            "records": [{"timestamp": self.t0.isoformat(), "readings": _make_readings(p=300.0, q=400.0)}],
        }
        res_a = run_scientific_pipeline(p_a, self._base_config(asset_spec=spec_a, with_thermal=False))
        res_b = run_scientific_pipeline(p_b, self._base_config(asset_spec=spec_b, with_thermal=False))
        self.assertNotEqual(res_a.run_id, res_b.run_id)
        self.assertAlmostEqual(res_a.record_loadings[0].loading_ratio_pu.value, 1.0)
        self.assertAlmostEqual(res_b.record_loadings[0].loading_ratio_pu.value, 0.5)

    # 14. Missing optional configs produce explicit skipped statuses & partial outputs
    def test_14_missing_optional_configs_skip_explicitly(self) -> None:
        res = run_scientific_pipeline(
            self._valid_payload(),
            ScientificPipelineConfig(execution_timestamp=self.exec_ts),
        )
        self.assertEqual(res.stage_status["ingestion"], "COMPLETED")
        self.assertEqual(res.stage_status["validation"], "COMPLETED")
        self.assertEqual(res.stage_status["features"], "COMPLETED")
        self.assertEqual(res.stage_status["loading"], "SKIPPED_MISSING_ASSET_SPEC")
        self.assertEqual(res.stage_status["phase_imbalance"], "SKIPPED_MISSING_ASSET_SPEC")
        self.assertEqual(res.stage_status["thermal"], "SKIPPED_MISSING_CONFIG")
        self.assertEqual(res.record_loadings, [])
        self.assertIsNone(res.batch_loading)
        self.assertEqual(res.phase_imbalances, [])
        self.assertEqual(res.thermal_states, [])
        self.assertTrue(any(i.code == "INFO_STAGE_SKIPPED" for i in res.issues))
        json.dumps(res.to_dict(), allow_nan=False)

    # 15. Magnitude-only imbalance (no phasor angles) never fabricates symmetrical components
    def test_15_magnitude_only_imbalance_without_angles(self) -> None:
        res = run_scientific_pipeline(
            self._valid_payload(),
            self._base_config(asset_spec=self.spec, with_thermal=False, with_phasors=False),
        )
        self.assertEqual(res.stage_status["phase_imbalance"], "COMPLETED")
        self.assertIsNotNone(res.phase_imbalances[0].voltage_magnitude_imbalance)
        self.assertIsNone(res.phase_imbalances[0].voltage_symmetrical_components)

    # 16. Issue aggregation ordering preserves pipeline stage order
    def test_16_issue_aggregation_preserves_stage_order(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(amb=30.0, amb_flag="SUSPECT")},
            ],
        }
        res = run_scientific_pipeline(
            payload,
            self._base_config(asset_spec=self.spec, with_thermal=True),
        )
        stages = [i.stage for i in res.issues]
        self.assertIn("validation", stages)
        self.assertIn("phase_imbalance_analysis", stages)
        self.assertIn("pipeline", stages)
        self.assertIn("thermal_analysis_engine", stages)
        self.assertLess(stages.index("validation"), stages.index("phase_imbalance_analysis"))
        self.assertLess(stages.index("phase_imbalance_analysis"), stages.index("pipeline"))
        self.assertLess(stages.index("pipeline"), stages.index("thermal_analysis_engine"))

    # 17. Duplicate record timestamps block ambiguous sidecar alignment
    def test_17_duplicate_record_timestamps_block_ambiguous_sidecar(self) -> None:
        payload = {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": 900,
            "records": [
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(p=300.0, q=400.0)},
                {"timestamp": self.t0.isoformat(), "readings": _make_readings(p=300.0, q=400.0)},
            ],
        }
        cfg = self._base_config(
            asset_spec=self.spec,
            with_thermal=True,
            with_phasors=True,
            oil_map={self.t0: 80.0},
            hs_map={self.t0: 100.0},
        )
        res = run_scientific_pipeline(payload, cfg)
        amb_issues = [i for i in res.issues if i.code == "ERR_AMBIGUOUS_SIDECAR_TIMESTAMP"]
        self.assertGreaterEqual(len(amb_issues), 1)
        self.assertTrue(all(i.severity == IssueSeverity.CRITICAL for i in amb_issues))

    # 18. Stage 3.7.2.2: run_id incorporates canonical config_digest (excluding execution_timestamp)
    def test_18_run_id_distinguishes_all_result_affecting_config_changes(self) -> None:
        from dataclasses import replace as dc_replace
        from scientific.contracts.enums import DeratingMethod
        from scientific.imbalance.contracts import DeratingConfiguration
        from scientific.validation.rules import FlatlineThreshold, MeasurementType, ValidationConfig

        payload = self._valid_payload()
        base_thermal = ThermalPipelineConfig(
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            thermal_parameters=_make_thermal_params(self.asset_id),
            continuity_tolerance_seconds=1800.0,
            top_oil_temp_by_ts={self.t0: 75.0, self.t1: 72.0},
            hot_spot_temp_by_ts={self.t0: 95.0, self.t1: 90.0},
        )
        base_imbalance = ImbalancePipelineConfig(
            voltage_phasors_by_ts={
                self.t0: _make_v_phasor(self.asset_id, self.t0, 230.0),
                self.t1: _make_v_phasor(self.asset_id, self.t1, 229.0),
            },
            derating_config=DeratingConfiguration(method=DeratingMethod.MAX_PHASE_CURRENT_CAPACITY),
        )
        base_cfg = ScientificPipelineConfig(
            execution_timestamp=self.exec_ts,
            asset_spec=self.spec,
            thermal_config=base_thermal,
            imbalance_config=base_imbalance,
        )
        r_base = run_scientific_pipeline(payload, base_cfg)

        # Identical input + config -> identical run_id & JSON; telemetry_digest independent of config
        r_repeat = run_scientific_pipeline(payload, base_cfg)
        self.assertEqual(r_base.run_id, r_repeat.run_id)
        self.assertEqual(
            json.dumps(r_base.to_dict(), sort_keys=True, allow_nan=False),
            json.dumps(r_repeat.to_dict(), sort_keys=True, allow_nan=False),
        )

        # Changing ONLY execution_timestamp preserves run_id & telemetry_digest
        r_later = run_scientific_pipeline(
            payload, dc_replace(base_cfg, execution_timestamp=self.exec_ts + timedelta(days=3))
        )
        self.assertEqual(r_base.run_id, r_later.run_id)
        self.assertEqual(r_base.provenance.telemetry_digest, r_later.provenance.telemetry_digest)

        # Reversing sidecar dictionary insertion order preserves run_id & telemetry_digest
        reversed_cfg = dc_replace(
            base_cfg,
            thermal_config=dc_replace(
                base_thermal,
                top_oil_temp_by_ts={self.t1: 72.0, self.t0: 75.0},
                hot_spot_temp_by_ts={self.t1: 90.0, self.t0: 95.0},
            ),
            imbalance_config=dc_replace(
                base_imbalance,
                voltage_phasors_by_ts={
                    self.t1: _make_v_phasor(self.asset_id, self.t1, 229.0),
                    self.t0: _make_v_phasor(self.asset_id, self.t0, 230.0),
                },
            ),
        )
        r_rev = run_scientific_pipeline(payload, reversed_cfg)
        self.assertEqual(r_base.run_id, r_rev.run_id)

        # All result-affecting variations must produce distinct run_ids while keeping telemetry_digest unchanged
        alt_params = _make_thermal_params(self.asset_id)
        alt_params_diff = dc_replace(
            alt_params,
            rated_top_oil_rise_k=_prov("rated_top_oil_rise_k", 65.0, "K", self.asset_id),
        )
        variants = {
            "thermal_model_standard": dc_replace(
                base_cfg,
                thermal_config=dc_replace(
                    base_thermal,
                    thermal_model_standard=ThermalModelStandard.IEC,
                    aging_standard=AgingStandardPreference.IEC,
                ),
            ),
            "insulation_system": dc_replace(
                base_cfg,
                thermal_config=dc_replace(
                    base_thermal,
                    insulation_system=InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
                ),
            ),
            "thermal_parameters": dc_replace(
                base_cfg,
                thermal_config=dc_replace(base_thermal, thermal_parameters=alt_params_diff),
            ),
            "rated_power_kva": dc_replace(
                base_cfg,
                asset_spec=_make_asset_spec(self.asset_id, rated_kva=1000.0),
            ),
            "temperature_sidecar": dc_replace(
                base_cfg,
                thermal_config=dc_replace(
                    base_thermal,
                    top_oil_temp_by_ts={self.t0: 85.0, self.t1: 82.0},
                ),
            ),
            "phasor_sidecar": dc_replace(
                base_cfg,
                imbalance_config=dc_replace(
                    base_imbalance,
                    voltage_phasors_by_ts={
                        self.t0: _make_v_phasor(self.asset_id, self.t0, 240.0),
                        self.t1: _make_v_phasor(self.asset_id, self.t1, 229.0),
                    },
                ),
            ),
            "max_gap_seconds": dc_replace(base_cfg, max_gap_seconds=100.0),
            "asset_spec_absent": dc_replace(base_cfg, asset_spec=None),
            "validation_config": dc_replace(
                base_cfg,
                validation_config=ValidationConfig(
                    flatline_thresholds={
                        MeasurementType.VOLTAGE_A: FlatlineThreshold(min_consecutive_readings=2, abs_tol=0.1)
                    },
                    allow_missing_phases=False,
                ),
            ),
            "derating_config": dc_replace(
                base_cfg,
                imbalance_config=dc_replace(
                    base_imbalance,
                    derating_config=DeratingConfiguration(
                        method=DeratingMethod.LOSS_BASED_NEGATIVE_SEQUENCE
                    ),
                ),
            ),
        }

        seen_ids = {r_base.run_id: "base"}
        for name, cfg_var in variants.items():
            r_var = run_scientific_pipeline(payload, cfg_var)
            self.assertEqual(
                r_var.provenance.telemetry_digest,
                r_base.provenance.telemetry_digest,
                msg=f"telemetry_digest should remain raw-telemetry-only for {name}",
            )
            self.assertNotIn(
                r_var.run_id,
                seen_ids,
                msg=f"run_id collision between {name!r} and {seen_ids.get(r_var.run_id)!r}",
            )
            seen_ids[r_var.run_id] = name
            json.dumps(r_var.to_dict(), allow_nan=False)

        # Non-serializable configuration fails explicitly (never produces an incomplete digest)
        bad_cfg = ScientificPipelineConfig(execution_timestamp=self.exec_ts, validation_config=object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            run_scientific_pipeline(payload, bad_cfg)


if __name__ == "__main__":
    unittest.main()
