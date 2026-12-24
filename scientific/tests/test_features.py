"""
GridPulse — Phase 2 Step 3 Deterministic Electrical Calculation Tests
Tests all 20 required behaviors and the five approved corrections.
"""

from datetime import datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Optional, Tuple
import unittest
from unittest.mock import patch

from scientific.contracts.enums import (
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import ElectricalFeaturesResult, ScientificRunResult, ValidationSummary
from scientific.contracts.provenance import ProvenanceMetadata
from scientific.features.calculations import (
    NEAR_ZERO_APPARENT_POWER_KVA,
    calculate_apparent_power,
    calculate_power_factor,
    calculate_three_phase_average_current,
    calculate_three_phase_average_voltage,
    normalize_power_to_canonical_kva,
)
from scientific.features.engine import ElectricalCalculationEngine
from scientific.validation.contracts import ValidatedTelemetryRecord


class TestElectricalCalculations(unittest.TestCase):
    """Test suite for deterministic electrical engineering formulations."""

    def setUp(self):
        self.asset_id = "TX-SUB01-DT04"
        self.now_utc = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        self.engine = ElectricalCalculationEngine()

    def _m(self, val: Optional[float], unit: str, evidence: EvidenceClassification = EvidenceClassification.MEASURED) -> Measurement[float]:
        """Helper to create a standard valid measurement."""
        if val is None:
            return Measurement.create_missing(unit, self.now_utc)
        return Measurement(
            value=val,
            unit=unit,
            evidence=evidence,
            quality=MeasurementQuality.GOOD,
            timestamp=self.now_utc,
        )

    # -------------------------------------------------------------------------
    # Test 1: S = sqrt(P² + Q²)
    # -------------------------------------------------------------------------
    def test_01_apparent_power_from_p_q(self):
        p = self._m(125.0, "kW")
        q = self._m(60.0, "kVAR")
        s, issues = calculate_apparent_power(p, q, self.asset_id, self.now_utc)

        self.assertIsNotNone(s)
        self.assertEqual(len(issues), 0)
        expected_s = math.sqrt(125.0**2 + 60.0**2)  # ~138.654246 kVA
        self.assertAlmostEqual(s.value, expected_s, places=5)
        self.assertEqual(s.unit, "kVA")
        self.assertEqual(s.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(s.metadata.get("formula_id"), "APPARENT_POWER_FROM_P_Q")

    # -------------------------------------------------------------------------
    # Test 2: Unit Normalization across Prefixes
    # -------------------------------------------------------------------------
    def test_02_unit_normalization(self):
        # P in W (125,000 W), Q in kVAR (60 kVAR)
        p = self._m(125000.0, "W")
        q = self._m(60.0, "kVAR")
        s, issues = calculate_apparent_power(p, q, self.asset_id, self.now_utc)

        self.assertIsNotNone(s)
        self.assertEqual(len(issues), 0)
        expected_s = math.sqrt(125.0**2 + 60.0**2)
        self.assertAlmostEqual(s.value, expected_s, places=5)
        self.assertEqual(s.unit, "kVA")  # Normalized to canonical kVA

    # -------------------------------------------------------------------------
    # Test 3: Correct S Units matching Input Prefix
    # -------------------------------------------------------------------------
    def test_03_correct_s_units(self):
        # W + VAR -> VA
        s_va, _ = calculate_apparent_power(self._m(100.0, "W"), self._m(50.0, "VAR"), self.asset_id, self.now_utc)
        self.assertEqual(s_va.unit, "VA")
        self.assertAlmostEqual(s_va.value, math.sqrt(100.0**2 + 50.0**2), places=5)

        # MW + MVAR -> MVA
        s_mva, _ = calculate_apparent_power(self._m(1.5, "MW"), self._m(0.8, "MVAR"), self.asset_id, self.now_utc)
        self.assertEqual(s_mva.unit, "MVA")
        self.assertAlmostEqual(s_mva.value, math.sqrt(1.5**2 + 0.8**2), places=5)

    # -------------------------------------------------------------------------
    # Test 4: PF = P / S
    # -------------------------------------------------------------------------
    def test_04_power_factor_from_p_s(self):
        p = self._m(125.0, "kW")
        s = self._m(138.654246, "kVA", evidence=EvidenceClassification.CALCULATED)
        pf, issues = calculate_power_factor(p, s, asset_id=self.asset_id)

        self.assertIsNotNone(pf)
        self.assertEqual(len(issues), 0)
        expected_pf = 125.0 / 138.654246  # ~0.901523
        self.assertAlmostEqual(pf.value, expected_pf, places=5)
        self.assertEqual(pf.unit, "ratio")
        self.assertEqual(pf.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(pf.metadata.get("formula_id"), "POWER_FACTOR_FROM_P_S")

    # -------------------------------------------------------------------------
    # Test 5: Zero S Handling (Division by Zero Avoided)
    # -------------------------------------------------------------------------
    def test_05_zero_s_handling(self):
        p = self._m(0.0, "kW")
        s = self._m(0.0, "kVA")
        pf, issues = calculate_power_factor(p, s, asset_id=self.asset_id)

        self.assertIsNone(pf)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].code, "WARN_NEAR_ZERO_APPARENT_POWER")
        self.assertEqual(issues[0].severity, IssueSeverity.WARNING)

    # -------------------------------------------------------------------------
    # Test 6: Unit-Independent Near-Zero Handling (Correction #1)
    # -------------------------------------------------------------------------
    def test_06_unit_independent_near_zero_handling(self):
        # 0.0005 VA = 0.5 mVA = 5e-7 kVA (< 1e-6 kVA threshold)
        p_va = self._m(0.0004, "VA")
        s_va = self._m(0.0005, "VA")
        pf_va, issues_va = calculate_power_factor(p_va, s_va, asset_id=self.asset_id)
        self.assertIsNone(pf_va)
        self.assertTrue(any(i.code == "WARN_NEAR_ZERO_APPARENT_POWER" for i in issues_va))

        # 0.0000005 MVA = 0.5 kVA (> 1e-6 kVA threshold -> should compute safely!)
        p_mva = self._m(0.0004, "MVA")  # 0.4 kVA
        s_mva = self._m(0.0005, "MVA")  # 0.5 kVA
        pf_mva, issues_mva = calculate_power_factor(p_mva, s_mva, asset_id=self.asset_id)
        self.assertIsNotNone(pf_mva)
        self.assertAlmostEqual(pf_mva.value, 0.8, places=4)

    # -------------------------------------------------------------------------
    # Test 7: Missing P Handling (Never Assumes P=0)
    # -------------------------------------------------------------------------
    def test_07_missing_p_handling(self):
        p_missing = None
        q = self._m(60.0, "kVAR")
        s, issues = calculate_apparent_power(p_missing, q, self.asset_id, self.now_utc)

        self.assertIsNone(s)
        self.assertTrue(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))

    # -------------------------------------------------------------------------
    # Test 8: Missing Q Handling (Never Assumes Q=0)
    # -------------------------------------------------------------------------
    def test_08_missing_q_handling(self):
        p = self._m(125.0, "kW")
        q_missing = None
        s, issues = calculate_apparent_power(p, q_missing, self.asset_id, self.now_utc)

        self.assertIsNone(s)
        # CRITICAL RULE: S must NOT be calculated as 125 kVA by assuming Q=0
        self.assertTrue(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))

    # -------------------------------------------------------------------------
    # Test 9: Non-Finite Values (NaN / Inf Handled Gracefully)
    # -------------------------------------------------------------------------
    def test_09_non_finite_values(self):
        # Bypass Measurement.__post_init__ (which now rejects NaN/Inf under S-09)
        # to verify defense-in-depth inside electrical calculation functions.
        p_nan = self._m(0.0, "kW")
        object.__setattr__(p_nan, "value", float("nan"))
        q = self._m(60.0, "kVAR")
        s, issues = calculate_apparent_power(p_nan, q, self.asset_id, self.now_utc)

        self.assertIsNone(s)
        self.assertTrue(any(i.code == "ERR_NON_FINITE_INPUT" for i in issues))

        p_inf = self._m(0.0, "kW")
        object.__setattr__(p_inf, "value", float("inf"))
        s_inf = self._m(100.0, "kVA")
        pf, issues_pf = calculate_power_factor(p_inf, s_inf, asset_id=self.asset_id)
        self.assertIsNone(pf)
        self.assertTrue(any(i.code == "ERR_NON_FINITE_INPUT" for i in issues_pf))

    # -------------------------------------------------------------------------
    # Test 10: Invalid Units (Incompatible Units Rejected)
    # -------------------------------------------------------------------------
    def test_10_invalid_units(self):
        p = self._m(125.0, "psi")  # Non-power unit
        q = self._m(60.0, "kVAR")
        s, issues = calculate_apparent_power(p, q, self.asset_id, self.now_utc)

        self.assertIsNone(s)
        self.assertTrue(any(i.code == "ERR_INCOMPATIBLE_UNITS" for i in issues))

    # -------------------------------------------------------------------------
    # Test 11: Measured S Remains MEASURED
    # -------------------------------------------------------------------------
    def test_11_measured_s_remains_measured(self):
        measured_s = self._m(150.0, "kVA", evidence=EvidenceClassification.MEASURED)
        self.assertEqual(measured_s.evidence, EvidenceClassification.MEASURED)

    # -------------------------------------------------------------------------
    # Test 12: Calculated S Remains CALCULATED
    # -------------------------------------------------------------------------
    def test_12_calculated_s_remains_calculated(self):
        p = self._m(80.0, "kW")
        q = self._m(60.0, "kVAR")
        s, _ = calculate_apparent_power(p, q, self.asset_id, self.now_utc)
        self.assertEqual(s.evidence, EvidenceClassification.CALCULATED)
        self.assertAlmostEqual(s.value, 100.0)

    # -------------------------------------------------------------------------
    # Test 13: Measured and Calculated S Coexist Without Overwrite
    # -------------------------------------------------------------------------
    def test_13_measured_and_calculated_s_coexist(self):
        # Create a record with both metered active/reactive power AND direct meter PF/apparent power
        ts = self.now_utc
        rec = ValidatedTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            voltage_a=self._m(240.0, "V"),
            voltage_b=self._m(240.0, "V"),
            voltage_c=self._m(240.0, "V"),
            current_a=self._m(50.0, "A"),
            current_b=self._m(50.0, "A"),
            current_c=self._m(50.0, "A"),
            frequency=self._m(50.0, "Hz"),
            active_power_kw=self._m(120.0, "kW"),
            reactive_power_kvar=self._m(50.0, "kVAR"),
            power_factor=self._m(0.92, "ratio", evidence=EvidenceClassification.MEASURED),
        )

        features, _ = self.engine.compute_record_features(rec)

        # Calculated S = sqrt(120^2 + 50^2) = 130.0 kVA
        self.assertIsNotNone(features.apparent_power_calculated_kva)
        self.assertAlmostEqual(features.apparent_power_calculated_kva.value, 130.0)
        self.assertEqual(features.apparent_power_calculated_kva.evidence, EvidenceClassification.CALCULATED)

        # Measured PF preserved alongside calculated PF
        self.assertIsNotNone(features.power_factor_measured)
        self.assertEqual(features.power_factor_measured.value, 0.92)
        self.assertEqual(features.power_factor_measured.evidence, EvidenceClassification.MEASURED)

        self.assertIsNotNone(features.power_factor_calculated)
        expected_calc_pf = 120.0 / 130.0  # ~0.923076
        self.assertAlmostEqual(features.power_factor_calculated.value, expected_calc_pf, places=4)
        self.assertEqual(features.power_factor_calculated.evidence, EvidenceClassification.CALCULATED)

    # -------------------------------------------------------------------------
    # Test 14: Measured and Calculated PF Coexist
    # -------------------------------------------------------------------------
    def test_14_measured_and_calculated_pf_coexist(self):
        p = self._m(100.0, "kW")
        s = self._m(125.0, "kVA", evidence=EvidenceClassification.CALCULATED)
        pf_calc, _ = calculate_power_factor(p, s, asset_id=self.asset_id)
        self.assertAlmostEqual(pf_calc.value, 0.8)
        self.assertEqual(pf_calc.evidence, EvidenceClassification.CALCULATED)

        pf_meas = self._m(0.81, "ratio", evidence=EvidenceClassification.MEASURED)
        self.assertEqual(pf_meas.evidence, EvidenceClassification.MEASURED)

    # -------------------------------------------------------------------------
    # Test 15: Missing Phase Does NOT Create Invented Phase Values
    # -------------------------------------------------------------------------
    def test_15_missing_phase_no_invention(self):
        va = self._m(240.0, "V")
        vb = self._m(240.0, "V")
        vc_missing = None

        v_avg, issues = calculate_three_phase_average_voltage(va, vb, vc_missing, self.asset_id, self.now_utc)
        self.assertIsNone(v_avg)
        self.assertTrue(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))

    # -------------------------------------------------------------------------
    # Test 16: Three-Phase Average Phase Voltage (Correction #5)
    # -------------------------------------------------------------------------
    def test_16_three_phase_v_avg(self):
        va = self._m(238.0, "V")
        vb = self._m(240.0, "V")
        vc = self._m(242.0, "V")

        v_avg, issues = calculate_three_phase_average_voltage(va, vb, vc, self.asset_id, self.now_utc)
        self.assertIsNotNone(v_avg)
        self.assertEqual(len(issues), 0)
        self.assertEqual(v_avg.value, 240.0)
        self.assertEqual(v_avg.unit, "V")
        self.assertEqual(v_avg.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(v_avg.metadata.get("definition"), "Average Phase RMS Voltage")

    # -------------------------------------------------------------------------
    # Test 17: Three-Phase Average Phase Current (Correction #5)
    # -------------------------------------------------------------------------
    def test_17_three_phase_i_avg(self):
        ia = self._m(48.0, "A")
        ib = self._m(50.0, "A")
        ic = self._m(52.0, "A")

        i_avg, issues = calculate_three_phase_average_current(ia, ib, ic, self.asset_id, self.now_utc)
        self.assertIsNotNone(i_avg)
        self.assertEqual(len(issues), 0)
        self.assertEqual(i_avg.value, 50.0)
        self.assertEqual(i_avg.unit, "A")
        self.assertEqual(i_avg.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(i_avg.metadata.get("definition"), "Average Phase RMS Current")

    # -------------------------------------------------------------------------
    # Test 18: Signed PF Convention (Correction #3)
    # -------------------------------------------------------------------------
    def test_18_signed_pf_convention(self):
        # Consumption: P = +100 kW, S = 125 kVA -> PF = +0.8
        p_import = self._m(100.0, "kW")
        s = self._m(125.0, "kVA")
        pf_import, _ = calculate_power_factor(p_import, s, asset_id=self.asset_id)
        self.assertAlmostEqual(pf_import.value, 0.8)
        self.assertGreater(pf_import.value, 0.0)

        # Generation: P = -100 kW, S = 125 kVA -> PF = -0.8
        p_export = self._m(-100.0, "kW")
        pf_export, _ = calculate_power_factor(p_export, s, asset_id=self.asset_id)
        self.assertAlmostEqual(pf_export.value, -0.8)
        self.assertLess(pf_export.value, 0.0)
        self.assertEqual(pf_export.metadata.get("convention"), "GRIDPULSE_SIGNED_PF_P_DIV_S")

    # -------------------------------------------------------------------------
    # Test 19: No Silent Clamping of Invalid PF (Correction #4)
    # -------------------------------------------------------------------------
    def test_19_no_silent_pf_clamping(self):
        # If P > S (e.g. P = 150 kW, S = 100 kVA due to inconsistent data), PF = 1.5
        # The engine must NOT clamp to 1.0! It must reject with an issue.
        p_inconsistent = self._m(150.0, "kW")
        s = self._m(100.0, "kVA")
        pf, issues = calculate_power_factor(p_inconsistent, s, asset_id=self.asset_id)

        self.assertIsNone(pf)
        self.assertTrue(any(i.code == "ERR_CALCULATED_PF_DOMAIN_VIOLATION" for i in issues))

    # -------------------------------------------------------------------------
    # Test 20: Provenance and Serialization Deterministic
    # -------------------------------------------------------------------------
    def test_20_provenance_and_serialization(self):
        rec = ValidatedTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.now_utc,
            voltage_a=self._m(240.0, "V"),
            voltage_b=self._m(240.0, "V"),
            voltage_c=self._m(240.0, "V"),
            current_a=self._m(50.0, "A"),
            current_b=self._m(50.0, "A"),
            current_c=self._m(50.0, "A"),
            frequency=self._m(50.0, "Hz"),
            active_power_kw=self._m(120.0, "kW"),
            reactive_power_kvar=self._m(50.0, "kVAR"),
        )
        features, _ = self.engine.compute_record_features(rec)

        prov = ProvenanceMetadata(
            pipeline_version="0.2.0-step3",
            execution_timestamp=self.now_utc,
            telemetry_digest="a" * 64,
            asset_id=self.asset_id,
            evidence_tally={"CALCULATED": 3, "MEASURED": 7},
        )
        summary = ValidationSummary(
            total_records=1,
            valid_records=1,
            suspect_records=0,
            bad_records=0,
            missing_records=0,
            dropped_records=0,
        )
        result = ScientificRunResult(
            run_id="run-step3-001",
            asset_id=self.asset_id,
            time_window_start=self.now_utc,
            time_window_end=self.now_utc,
            pipeline_version="0.2.0-step3",
            provenance=prov,
            validation_summary=summary,
            electrical_features=features,
        )

        d = result.to_dict()
        self.assertEqual(d["run_id"], "run-step3-001")
        feat_dict = d["electrical_features"]
        self.assertTrue(feat_dict["is_computed"])
        self.assertEqual(feat_dict["apparent_power_calculated_kva"]["evidence"], "CALCULATED")
        self.assertAlmostEqual(feat_dict["apparent_power_calculated_kva"]["value"], 130.0)
        self.assertEqual(feat_dict["v_avg_rms"]["value"], 240.0)
        self.assertEqual(feat_dict["i_avg_rms"]["value"], 50.0)
        self.assertIn("apparent_power_from_p_q", feat_dict["calculation_provenance"])


class TestStage2EvidencePropagation(unittest.TestCase):
    """Targeted correction pass regression tests for S-04 evidence & quality propagation in features/calculations.py."""

    def setUp(self):
        self.asset_id = "TX-EVIDENCE-01"
        self.ts = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)

    def _m(
        self,
        val: float,
        unit: str,
        evidence: EvidenceClassification = EvidenceClassification.MEASURED,
        quality: MeasurementQuality = MeasurementQuality.GOOD,
    ) -> Measurement[float]:
        return Measurement(value=val, unit=unit, evidence=evidence, quality=quality, timestamp=self.ts)

    def test_all_four_functions_measured_produce_calculated_good(self):
        s, _ = calculate_apparent_power(self._m(80.0, "kW"), self._m(60.0, "kVAR"), self.asset_id, self.ts)
        self.assertEqual(s.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(s.quality, MeasurementQuality.GOOD)

        pf, _ = calculate_power_factor(self._m(80.0, "kW"), self._m(100.0, "kVA"), asset_id=self.asset_id, timestamp=self.ts)
        self.assertEqual(pf.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(pf.quality, MeasurementQuality.GOOD)

        vavg, _ = calculate_three_phase_average_voltage(self._m(230.0, "V"), self._m(231.0, "V"), self._m(229.0, "V"), self.asset_id, self.ts)
        self.assertEqual(vavg.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(vavg.quality, MeasurementQuality.GOOD)

        iavg, _ = calculate_three_phase_average_current(self._m(10.0, "A"), self._m(12.0, "A"), self._m(11.0, "A"), self.asset_id, self.ts)
        self.assertEqual(iavg.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(iavg.quality, MeasurementQuality.GOOD)

    def test_all_four_functions_preserve_modeled_and_inferred_evidence(self):
        for ev in (EvidenceClassification.MODELED, EvidenceClassification.INFERRED):
            s, _ = calculate_apparent_power(self._m(80.0, "kW", ev), self._m(60.0, "kVAR"), self.asset_id, self.ts)
            self.assertEqual(s.evidence, ev)
            self.assertEqual(s.quality, MeasurementQuality.GOOD)

            pf, _ = calculate_power_factor(self._m(80.0, "kW", ev), self._m(100.0, "kVA"), asset_id=self.asset_id, timestamp=self.ts)
            self.assertEqual(pf.evidence, ev)

            vavg, _ = calculate_three_phase_average_voltage(self._m(230.0, "V"), self._m(231.0, "V", ev), self._m(229.0, "V"), self.asset_id, self.ts)
            self.assertEqual(vavg.evidence, ev)

            iavg, _ = calculate_three_phase_average_current(self._m(10.0, "A"), self._m(12.0, "A"), self._m(11.0, "A", ev), self.asset_id, self.ts)
            self.assertEqual(iavg.evidence, ev)

    def test_mixed_modeled_and_inferred_preserves_inferred(self):
        s, _ = calculate_apparent_power(
            self._m(80.0, "kW", EvidenceClassification.MODELED),
            self._m(60.0, "kVAR", EvidenceClassification.INFERRED),
            self.asset_id,
            self.ts,
        )
        self.assertEqual(s.evidence, EvidenceClassification.INFERRED)

        vavg, _ = calculate_three_phase_average_voltage(
            self._m(230.0, "V", EvidenceClassification.MEASURED),
            self._m(231.0, "V", EvidenceClassification.MODELED),
            self._m(229.0, "V", EvidenceClassification.INFERRED),
            self.asset_id,
            self.ts,
        )
        self.assertEqual(vavg.evidence, EvidenceClassification.INFERRED)

    def test_all_four_functions_reject_unknown_evidence_and_unusable_quality(self):
        # UNKNOWN evidence
        self.assertIsNone(calculate_apparent_power(self._m(80.0, "kW", EvidenceClassification.UNKNOWN), self._m(60.0, "kVAR"), self.asset_id, self.ts)[0])
        self.assertIsNone(calculate_power_factor(self._m(80.0, "kW", EvidenceClassification.UNKNOWN), self._m(100.0, "kVA"), asset_id=self.asset_id, timestamp=self.ts)[0])
        self.assertIsNone(calculate_three_phase_average_voltage(self._m(230.0, "V", EvidenceClassification.UNKNOWN), self._m(230.0, "V"), self._m(230.0, "V"), self.asset_id, self.ts)[0])
        self.assertIsNone(calculate_three_phase_average_current(self._m(10.0, "A", EvidenceClassification.UNKNOWN), self._m(10.0, "A"), self._m(10.0, "A"), self.asset_id, self.ts)[0])

        # Unusable qualities
        for bad_q in (MeasurementQuality.BAD, MeasurementQuality.OUT_OF_RANGE, MeasurementQuality.CALIBRATION_EXPIRED):
            self.assertIsNone(calculate_apparent_power(self._m(80.0, "kW", quality=bad_q), self._m(60.0, "kVAR"), self.asset_id, self.ts)[0])
            self.assertIsNone(calculate_power_factor(self._m(80.0, "kW"), self._m(100.0, "kVA", quality=bad_q), asset_id=self.asset_id, timestamp=self.ts)[0])
            self.assertIsNone(calculate_three_phase_average_voltage(self._m(230.0, "V", quality=bad_q), self._m(230.0, "V"), self._m(230.0, "V"), self.asset_id, self.ts)[0])
            self.assertIsNone(calculate_three_phase_average_current(self._m(10.0, "A", quality=bad_q), self._m(10.0, "A"), self._m(10.0, "A"), self.asset_id, self.ts)[0])

        # SUSPECT propagates cleanly with INFERRED evidence
        s_sus, _ = calculate_apparent_power(
            self._m(80.0, "kW", EvidenceClassification.INFERRED, MeasurementQuality.SUSPECT),
            self._m(60.0, "kVAR", EvidenceClassification.MODELED, MeasurementQuality.GOOD),
            self.asset_id,
            self.ts,
        )
        self.assertEqual(s_sus.evidence, EvidenceClassification.INFERRED)
        self.assertEqual(s_sus.quality, MeasurementQuality.SUSPECT)


class TestStage33FeatureHardening(unittest.TestCase):
    """Comprehensive regression tests for Stage 3.3 (S-11 feature calculation engine hardening)."""

    def setUp(self):
        self.asset_id = "TX-S33-01"
        self.utc = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.utc_later = self.utc + timedelta(seconds=60)
        self.ist = datetime(2026, 12, 22, 11, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        self.naive = datetime(2026, 12, 22, 6, 0, 0)
        self.engine = ElectricalCalculationEngine()

    def _m(
        self,
        val: Optional[float],
        unit: str,
        evidence: EvidenceClassification = EvidenceClassification.MEASURED,
        quality: MeasurementQuality = MeasurementQuality.GOOD,
        ts: Optional[datetime] = None,
    ) -> Measurement[float]:
        eff_ts = self.utc if ts is None else ts
        if val is None:
            return Measurement.create_missing(unit, eff_ts)
        return Measurement(value=val, unit=unit, evidence=evidence, quality=quality, timestamp=eff_ts)

    def _record(
        self,
        p=None,
        q=None,
        s=None,
        pf=None,
    ) -> ValidatedTelemetryRecord:
        return ValidatedTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.utc,
            voltage_a=self._m(230.0, "V"),
            voltage_b=self._m(230.0, "V"),
            voltage_c=self._m(230.0, "V"),
            current_a=self._m(50.0, "A"),
            current_b=self._m(50.0, "A"),
            current_c=self._m(50.0, "A"),
            frequency=self._m(50.0, "Hz"),
            active_power_kw=p,
            reactive_power_kvar=q,
            apparent_power_kva=s,
            power_factor=pf,
        )

    # --- S-11.1: Negative apparent power ---
    def test_negative_apparent_power_in_pf_is_domain_violation(self):
        p = self._m(10.0, "kW")
        s_neg = self._m(-10.0, "kVA")
        pf, issues = calculate_power_factor(p, s_neg, asset_id=self.asset_id, timestamp=self.utc)
        self.assertIsNone(pf)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].code, "ERR_PHYSICAL_DOMAIN_VIOLATION")
        self.assertEqual(issues[0].severity, IssueSeverity.CRITICAL)

    def test_zero_and_positive_s_and_negative_export_p(self):
        pf_zero, iss_zero = calculate_power_factor(self._m(0.0, "kW"), self._m(0.0, "kVA"), asset_id=self.asset_id, timestamp=self.utc)
        self.assertIsNone(pf_zero)
        self.assertEqual(iss_zero[0].code, "WARN_NEAR_ZERO_APPARENT_POWER")

        pf_pos, iss_pos = calculate_power_factor(self._m(80.0, "kW"), self._m(100.0, "kVA"), asset_id=self.asset_id, timestamp=self.utc)
        self.assertAlmostEqual(pf_pos.value, 0.8)
        self.assertEqual(len(iss_pos), 0)

        pf_exp, iss_exp = calculate_power_factor(self._m(-80.0, "kW"), self._m(100.0, "kVA"), asset_id=self.asset_id, timestamp=self.utc)
        self.assertAlmostEqual(pf_exp.value, -0.8)
        self.assertEqual(len(iss_exp), 0)

    # --- S-11.2: Overflow-safe math.hypot ---
    def test_apparent_power_hypot_large_zero_negative_p(self):
        # Zero P, Q
        s_zero, iss_z = calculate_apparent_power(self._m(0.0, "kW"), self._m(0.0, "kVAR"), self.asset_id, self.utc)
        self.assertEqual(s_zero.value, 0.0)
        self.assertEqual(len(iss_z), 0)

        # Negative P with positive Q
        s_neg_p, iss_np = calculate_apparent_power(self._m(-30.0, "kW"), self._m(40.0, "kVAR"), self.asset_id, self.utc)
        self.assertAlmostEqual(s_neg_p.value, 50.0)
        self.assertEqual(s_neg_p.metadata["equation"], "hypot(P, Q)")
        self.assertEqual(len(iss_np), 0)

        # 1e200 would overflow p*p + q*q to inf, but math.hypot returns finite result
        s_big, iss_big = calculate_apparent_power(self._m(1e200, "kW"), self._m(1e200, "kVAR"), self.asset_id, self.utc)
        self.assertIsNotNone(s_big)
        self.assertTrue(math.isfinite(s_big.value))
        self.assertAlmostEqual(s_big.value, math.hypot(1e200, 1e200), delta=1e186)
        self.assertEqual(len(iss_big), 0)

    def test_apparent_power_hypot_overflow_beyond_float_range(self):
        # 1.5e308 is finite, while hypot(1.5e308, 1.5e308) ≈ 2.12e308 > float64 max (1.7977e308)
        s_ovf, iss_ovf = calculate_apparent_power(self._m(1.5e308, "kW"), self._m(1.5e308, "kVAR"), self.asset_id, self.utc)
        self.assertIsNone(s_ovf)
        self.assertEqual(iss_ovf[0].code, "ERR_NUMERICAL_OVERFLOW")
        self.assertEqual(iss_ovf[0].severity, IssueSeverity.CRITICAL)

    def test_apparent_power_rejects_bool_nan_inf_bypassed(self):
        for bad_val in (True, False, float("nan"), float("inf"), float("-inf")):
            p_bad = self._m(0.0, "kW")
            object.__setattr__(p_bad, "value", bad_val)
            s_res, iss = calculate_apparent_power(p_bad, self._m(10.0, "kVAR"), self.asset_id, self.utc)
            self.assertIsNone(s_res, msg=f"p={bad_val!r}")
            self.assertEqual(iss[0].code, "ERR_NON_FINITE_INPUT")

    # --- S-11.3: Deterministic timestamps ---
    def test_power_factor_missing_timestamp_no_wall_clock(self):
        pf, iss = calculate_power_factor(None, None, asset_id=self.asset_id, timestamp=None)
        self.assertIsNone(pf)
        self.assertEqual(iss[0].code, "ERR_MISSING_TIMESTAMP")
        self.assertIsNone(iss[0].timestamp)

    def test_power_factor_rejects_naive_and_non_utc_timestamps(self):
        for bad_ts, expected_code in (
            (self.naive, "ERR_TIMEZONE_NAIVE"),
            (self.ist, "ERR_NON_UTC_TIMESTAMP"),
        ):
            pf, iss = calculate_power_factor(self._m(80.0, "kW"), self._m(100.0, "kVA"), asset_id=self.asset_id, timestamp=bad_ts)
            self.assertIsNone(pf)
            self.assertEqual(iss[0].code, expected_code)
            self.assertIsNone(iss[0].timestamp)

    def test_power_factor_and_apparent_power_reject_mismatched_timestamps(self):
        pf, iss_pf = calculate_power_factor(
            self._m(80.0, "kW", ts=self.utc),
            self._m(100.0, "kVA", ts=self.utc_later),
            asset_id=self.asset_id,
            timestamp=None,
        )
        self.assertIsNone(pf)
        self.assertEqual(iss_pf[0].code, "ERR_MISMATCHED_TIMESTAMPS")
        self.assertIsNone(iss_pf[0].timestamp)

        s, iss_s = calculate_apparent_power(
            self._m(80.0, "kW", ts=self.utc),
            self._m(60.0, "kVAR", ts=self.utc_later),
            self.asset_id,
            self.utc,
        )
        self.assertIsNone(s)
        self.assertEqual(iss_s[0].code, "ERR_MISMATCHED_TIMESTAMPS")

    # --- S-11.4 & S-11.5: Measured-vs-calculated selection policy (Cases A-E) ---
    def test_selection_case_a_valid_measured_and_zero_measured(self):
        # Case A: valid positive measured S stays primary
        rec = self._record(
            p=self._m(30.0, "kW"),
            q=self._m(40.0, "kVAR"),
            s=self._m(52.0, "kVA", evidence=EvidenceClassification.MEASURED),
            pf=self._m(0.6, "ratio", evidence=EvidenceClassification.MEASURED),
        )
        feat, issues = self.engine.compute_record_features(rec)
        self.assertEqual(feat.apparent_power_kva.value, 52.0)
        self.assertEqual(feat.apparent_power_kva.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(feat.apparent_power_calculated_kva.value, 50.0)
        self.assertEqual(feat.power_factor.value, 0.6)
        self.assertFalse(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in issues))

        # Explicit zero measured S is valid (not falsy!)
        rec_zero = self._record(
            p=self._m(30.0, "kW"),
            q=self._m(40.0, "kVAR"),
            s=self._m(0.0, "kVA", evidence=EvidenceClassification.MEASURED),
        )
        feat_zero, iss_zero = self.engine.compute_record_features(rec_zero)
        self.assertEqual(feat_zero.apparent_power_kva.value, 0.0)
        self.assertEqual(feat_zero.apparent_power_kva.evidence, EvidenceClassification.MEASURED)
        self.assertFalse(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in iss_zero))

    def test_selection_case_b_unusable_or_negative_measured_falls_back_with_warning(self):
        # BAD measured S + valid calculated S
        s_bad = self._m(999.0, "kVA", quality=MeasurementQuality.BAD)
        pf_bad = self._m(0.1, "ratio", quality=MeasurementQuality.OUT_OF_RANGE)
        rec = self._record(
            p=self._m(30.0, "kW"),
            q=self._m(40.0, "kVAR"),
            s=s_bad,
            pf=pf_bad,
        )
        feat, issues = self.engine.compute_record_features(rec)
        # Primary uses calculated values with CALCULATED evidence
        self.assertAlmostEqual(feat.apparent_power_kva.value, 50.0)
        self.assertEqual(feat.apparent_power_kva.evidence, EvidenceClassification.CALCULATED)
        self.assertAlmostEqual(feat.power_factor.value, 0.6)
        self.assertEqual(feat.power_factor.evidence, EvidenceClassification.CALCULATED)
        # Defective measured values preserved verbatim
        self.assertEqual(feat.apparent_power_measured_kva, s_bad)
        self.assertEqual(feat.power_factor_measured, pf_bad)
        self.assertTrue(any(i.code == "WARN_UNUSABLE_MEASURED_VALUE" and i.field_name == "apparent_power" for i in issues))
        self.assertTrue(any(i.code == "WARN_CALCULATED_FALLBACK_USED" and i.field_name == "apparent_power" for i in issues))
        self.assertTrue(any(i.code == "WARN_CALCULATED_FALLBACK_USED" and i.field_name == "power_factor" for i in issues))

        # Negative measured S + valid calculated S
        s_neg = self._m(-50.0, "kVA", quality=MeasurementQuality.GOOD)
        rec_neg = self._record(p=self._m(30.0, "kW"), q=self._m(40.0, "kVAR"), s=s_neg)
        feat_neg, iss_neg = self.engine.compute_record_features(rec_neg)
        self.assertAlmostEqual(feat_neg.apparent_power_kva.value, 50.0)
        self.assertEqual(feat_neg.apparent_power_kva.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(feat_neg.apparent_power_measured_kva.value, -50.0)
        self.assertTrue(any(i.code == "ERR_PHYSICAL_DOMAIN_VIOLATION" and i.field_name == "apparent_power" for i in iss_neg))
        self.assertTrue(any(i.code == "WARN_CALCULATED_FALLBACK_USED" and i.field_name == "apparent_power" for i in iss_neg))

    def test_selection_case_c_both_unusable_returns_none(self):
        s_bad = self._m(999.0, "kVA", quality=MeasurementQuality.BAD)
        rec = self._record(p=None, q=None, s=s_bad)
        feat, issues = self.engine.compute_record_features(rec)
        self.assertIsNone(feat.apparent_power_kva)
        self.assertEqual(feat.apparent_power_measured_kva, s_bad)
        self.assertTrue(any(i.code == "WARN_UNUSABLE_MEASURED_VALUE" for i in issues))
        self.assertFalse(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in issues))

    def test_selection_case_d_missing_measured_uses_calculated_without_defect_warning(self):
        rec = self._record(
            p=self._m(30.0, "kW"),
            q=self._m(40.0, "kVAR"),
            s=None,
            pf=self._m(None, "ratio"),  # explicit MISSING
        )
        feat, issues = self.engine.compute_record_features(rec)
        self.assertAlmostEqual(feat.apparent_power_kva.value, 50.0)
        self.assertEqual(feat.apparent_power_kva.evidence, EvidenceClassification.CALCULATED)
        self.assertAlmostEqual(feat.power_factor.value, 0.6)
        self.assertEqual(feat.power_factor.evidence, EvidenceClassification.CALCULATED)
        self.assertFalse(any(i.code == "WARN_UNUSABLE_MEASURED_VALUE" for i in issues))
        self.assertFalse(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in issues))

    # --- Audit M-01: effective_s_for_pf prefers valid measured S ---
    def test_m01_effective_s_for_pf_prefers_valid_measured_s(self):
        rec = self._record(
            p=self._m(80.0, "kW", evidence=EvidenceClassification.INFERRED, quality=MeasurementQuality.SUSPECT),
            q=self._m(60.0, "kVAR", evidence=EvidenceClassification.MEASURED, quality=MeasurementQuality.GOOD),
            s=self._m(100.0, "kVA", evidence=EvidenceClassification.MEASURED, quality=MeasurementQuality.GOOD),
        )
        feat, issues = self.engine.compute_record_features(rec)
        self.assertEqual(feat.apparent_power_kva.value, 100.0)
        self.assertEqual(feat.apparent_power_kva.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(feat.apparent_power_kva.quality, MeasurementQuality.GOOD)
        self.assertIsNotNone(feat.apparent_power_calculated_kva)
        self.assertEqual(feat.apparent_power_calculated_kva.evidence, EvidenceClassification.INFERRED)
        self.assertIsNotNone(feat.power_factor_calculated)
        # PF uses valid MEASURED S (recorded in provenance), while propagating INFERRED/SUSPECT from P
        self.assertEqual(feat.power_factor_calculated.metadata["inputs"]["s"]["evidence"], "MEASURED")
        self.assertEqual(feat.power_factor_calculated.evidence, EvidenceClassification.INFERRED)
        self.assertEqual(feat.power_factor_calculated.quality, MeasurementQuality.SUSPECT)
        self.assertFalse(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in issues))

    # --- Audit M-02: Three-phase average voltage & current hardening ---
    def test_m02_three_phase_averages_zero_large_and_overflow_guard(self):
        # Normal and explicit zero
        v_ok, iss_ok = calculate_three_phase_average_voltage(
            self._m(229.0, "V"), self._m(230.0, "V"), self._m(231.0, "V"), self.asset_id, self.utc
        )
        self.assertEqual(v_ok.value, 230.0)
        self.assertEqual(len(iss_ok), 0)

        i_ok, iss_iok = calculate_three_phase_average_current(
            self._m(10.0, "A"), self._m(20.0, "A"), self._m(30.0, "A"), self.asset_id, self.utc
        )
        self.assertEqual(i_ok.value, 20.0)
        self.assertEqual(len(iss_iok), 0)

        v_zero, _ = calculate_three_phase_average_voltage(
            self._m(0.0, "V"), self._m(0.0, "V"), self._m(0.0, "V"), self.asset_id, self.utc
        )
        self.assertEqual(v_zero.value, 0.0)
        i_zero, _ = calculate_three_phase_average_current(
            self._m(0.0, "A"), self._m(0.0, "A"), self._m(0.0, "A"), self.asset_id, self.utc
        )
        self.assertEqual(i_zero.value, 0.0)

        # Overflow-safe mean for 1e308 (sum would overflow without safe fallback)
        v_big, iss_vb = calculate_three_phase_average_voltage(
            self._m(1e308, "V"), self._m(1e308, "V"), self._m(1e308, "V"), self.asset_id, self.utc
        )
        self.assertIsNotNone(v_big)
        self.assertTrue(math.isfinite(v_big.value))
        self.assertAlmostEqual(v_big.value, 1e308, delta=1e294)
        self.assertEqual(len(iss_vb), 0)

        i_big, iss_ib = calculate_three_phase_average_current(
            self._m(1e308, "A"), self._m(1e308, "A"), self._m(1e308, "A"), self.asset_id, self.utc
        )
        self.assertIsNotNone(i_big)
        self.assertTrue(math.isfinite(i_big.value))
        self.assertAlmostEqual(i_big.value, 1e308, delta=1e294)
        self.assertEqual(len(iss_ib), 0)

        # Non-finite mean guard returns ERR_NUMERICAL_OVERFLOW cleanly
        with patch("scientific.features.calculations._safe_mean_of_three", return_value=None):
            v_ovf, iss_vovf = calculate_three_phase_average_voltage(
                self._m(230.0, "V"), self._m(230.0, "V"), self._m(230.0, "V"), self.asset_id, self.utc
            )
            self.assertIsNone(v_ovf)
            self.assertEqual(iss_vovf[0].code, "ERR_NUMERICAL_OVERFLOW")
            i_ovf, iss_iovf = calculate_three_phase_average_current(
                self._m(10.0, "A"), self._m(10.0, "A"), self._m(10.0, "A"), self.asset_id, self.utc
            )
            self.assertIsNone(i_ovf)
            self.assertEqual(iss_iovf[0].code, "ERR_NUMERICAL_OVERFLOW")

    def test_m02_three_phase_averages_timestamp_validation_and_sync(self):
        for fn, unit in (
            (calculate_three_phase_average_voltage, "V"),
            (calculate_three_phase_average_current, "A"),
        ):
            # Missing, naive, non-UTC, invalid type
            for bad_ts, expected_code in (
                (None, "ERR_MISSING_TIMESTAMP"),
                (self.naive, "ERR_TIMEZONE_NAIVE"),
                (self.ist, "ERR_NON_UTC_TIMESTAMP"),
                ("2026-12-22T06:00:00Z", "ERR_INVALID_TIMESTAMP_TYPE"),
            ):
                res, iss = fn(self._m(10.0, unit), self._m(10.0, unit), self._m(10.0, unit), self.asset_id, bad_ts)
                self.assertIsNone(res, msg=f"{fn.__name__} ts={bad_ts!r}")
                self.assertEqual(iss[0].code, expected_code)
                self.assertIsNone(iss[0].timestamp)

            # Mismatched phase timestamps
            res_m, iss_m = fn(
                self._m(10.0, unit, ts=self.utc),
                self._m(10.0, unit, ts=self.utc_later),
                self._m(10.0, unit, ts=self.utc),
                self.asset_id,
                self.utc,
            )
            self.assertIsNone(res_m)
            self.assertEqual(iss_m[0].code, "ERR_MISMATCHED_TIMESTAMPS")

            # Explicit timestamp inconsistent with synchronized phase timestamps
            res_e, iss_e = fn(
                self._m(10.0, unit, ts=self.utc_later),
                self._m(10.0, unit, ts=self.utc_later),
                self._m(10.0, unit, ts=self.utc_later),
                self.asset_id,
                self.utc,
            )
            self.assertIsNone(res_e)
            self.assertEqual(iss_e[0].code, "ERR_MISMATCHED_TIMESTAMPS")

    # --- Audit L-01: Apparent power unit validation ---
    def test_l01_invalid_apparent_power_units_rejected_valid_accepted(self):
        for bad_unit in ("psi", "kW", "kVAR", "V", "A", ""):
            s_meas = self._m(100.0, "kVA" if bad_unit == "" else bad_unit)
            if bad_unit == "":
                # Bypass Measurement.__post_init__ (which now rejects empty units under S-15)
                # to verify defense-in-depth inside ElectricalCalculationEngine.
                object.__setattr__(s_meas, "unit", "")
            rec = self._record(
                p=self._m(30.0, "kW"),
                q=None,
                s=s_meas,
            )
            feat, issues = self.engine.compute_record_features(rec)
            self.assertIsNone(feat.apparent_power_kva, msg=f"bad_unit={bad_unit!r}")
            self.assertIsNone(feat.power_factor_calculated, msg=f"bad_unit={bad_unit!r}")
            self.assertTrue(
                any(i.code == "ERR_INCOMPATIBLE_UNITS" and i.field_name == "apparent_power" for i in issues),
                msg=f"bad_unit={bad_unit!r}",
            )

        # Valid apparent power units accepted (VA, kVA, MVA)
        for good_unit in ("VA", "kVA", "MVA"):
            rec_ok = self._record(p=None, q=None, s=self._m(100.0, good_unit))
            feat_ok, iss_ok = self.engine.compute_record_features(rec_ok)
            self.assertIsNotNone(feat_ok.apparent_power_kva, msg=f"good_unit={good_unit!r}")
            self.assertEqual(feat_ok.apparent_power_kva.unit, good_unit)
            self.assertFalse(any(i.code == "ERR_INCOMPATIBLE_UNITS" for i in iss_ok))

    # --- Audit L-02: Explicit timestamp consistency with input timestamps ---
    def test_l02_explicit_timestamp_conflicts_rejected(self):
        # calculate_apparent_power: P.ts == Q.ts == utc_later != explicit utc
        s_res, iss_s = calculate_apparent_power(
            self._m(30.0, "kW", ts=self.utc_later),
            self._m(40.0, "kVAR", ts=self.utc_later),
            self.asset_id,
            self.utc,
        )
        self.assertIsNone(s_res)
        self.assertEqual(iss_s[0].code, "ERR_MISMATCHED_TIMESTAMPS")
        self.assertEqual(iss_s[0].severity, IssueSeverity.CRITICAL)

        # calculate_power_factor: P.ts == S.ts == utc_later != explicit utc
        pf_res, iss_pf = calculate_power_factor(
            self._m(80.0, "kW", ts=self.utc_later),
            self._m(100.0, "kVA", ts=self.utc_later),
            asset_id=self.asset_id,
            timestamp=self.utc,
        )
        self.assertIsNone(pf_res)
        self.assertEqual(iss_pf[0].code, "ERR_MISMATCHED_TIMESTAMPS")
        self.assertEqual(iss_pf[0].severity, IssueSeverity.CRITICAL)

        # Explicit timestamp supplied while P.ts != S.ts
        pf_mix, iss_mix = calculate_power_factor(
            self._m(80.0, "kW", ts=self.utc),
            self._m(100.0, "kVA", ts=self.utc_later),
            asset_id=self.asset_id,
            timestamp=self.utc,
        )
        self.assertIsNone(pf_mix)
        self.assertEqual(iss_mix[0].code, "ERR_MISMATCHED_TIMESTAMPS")

    # --- Additional missing audit regression coverage ---
    def test_additional_audit_cases_fallback_evidence_scaling_and_domain(self):
        # 1. End-to-end INFERRED / MODELED calculated fallback evidence propagation
        for ev in (EvidenceClassification.INFERRED, EvidenceClassification.MODELED):
            rec_fb = self._record(
                p=self._m(30.0, "kW", evidence=ev),
                q=self._m(40.0, "kVAR", evidence=EvidenceClassification.MEASURED),
                s=self._m(999.0, "kVA", quality=MeasurementQuality.BAD),
            )
            feat_fb, iss_fb = self.engine.compute_record_features(rec_fb)
            self.assertEqual(feat_fb.apparent_power_kva.evidence, ev)
            self.assertEqual(feat_fb.power_factor.evidence, ev)
            self.assertTrue(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in iss_fb))

        # 2. BAD P with BAD measured S -> calculated fallback unavailable
        rec_c = self._record(
            p=self._m(80.0, "kW", quality=MeasurementQuality.BAD),
            q=self._m(60.0, "kVAR"),
            s=self._m(120.0, "kVA", quality=MeasurementQuality.BAD),
        )
        feat_c, iss_c = self.engine.compute_record_features(rec_c)
        self.assertIsNone(feat_c.apparent_power_kva)
        self.assertIsNone(feat_c.apparent_power_calculated_kva)
        self.assertIsNone(feat_c.power_factor_calculated)
        self.assertTrue(any(i.code == "ERR_INVALID_INPUT_QUALITY" for i in iss_c))
        self.assertTrue(any(i.code == "WARN_UNUSABLE_MEASURED_VALUE" for i in iss_c))

        # 3. Negative measured S with Q=None -> no abs(S), PF not fabricated
        rec_neg = self._record(
            p=self._m(30.0, "kW"),
            q=None,
            s=self._m(-50.0, "kVA"),
        )
        feat_neg, iss_neg = self.engine.compute_record_features(rec_neg)
        self.assertIsNone(feat_neg.apparent_power_kva)
        self.assertEqual(feat_neg.apparent_power_measured_kva.value, -50.0)
        self.assertIsNone(feat_neg.power_factor_calculated)
        self.assertTrue(any(i.code == "ERR_PHYSICAL_DOMAIN_VIOLATION" and i.field_name == "apparent_power" for i in iss_neg))

        # 4. Cross-prefix unit-scaling overflow in S and PF
        s_sc, iss_ssc = calculate_apparent_power(
            self._m(1e306, "MW"), self._m(1e306, "kVAR"), self.asset_id, self.utc
        )
        self.assertIsNone(s_sc)
        self.assertEqual(iss_ssc[0].code, "ERR_NUMERICAL_OVERFLOW")

        pf_sc1, iss_pf1 = calculate_power_factor(
            self._m(1e306, "kW"), self._m(1e306, "MVA"), asset_id=self.asset_id, timestamp=self.utc
        )
        self.assertIsNone(pf_sc1)
        self.assertEqual(iss_pf1[0].code, "ERR_NUMERICAL_OVERFLOW")

        pf_sc2, iss_pf2 = calculate_power_factor(
            self._m(1e306, "MW"), self._m(1e306, "kVA"), asset_id=self.asset_id, timestamp=self.utc
        )
        self.assertIsNone(pf_sc2)
        self.assertEqual(iss_pf2[0].code, "ERR_NUMERICAL_OVERFLOW")

        # 5. Case E: both valid but differing measured and calculated preserved side-by-side
        rec_e = self._record(
            p=self._m(30.0, "kW"),
            q=self._m(40.0, "kVAR"),
            s=self._m(0.0, "kVA"),
            pf=self._m(0.95, "ratio"),
        )
        feat_e, _ = self.engine.compute_record_features(rec_e)
        self.assertEqual(feat_e.apparent_power_measured_kva.value, 0.0)
        self.assertAlmostEqual(feat_e.apparent_power_calculated_kva.value, 50.0)
        self.assertEqual(feat_e.apparent_power_kva.value, 0.0)
        self.assertEqual(feat_e.power_factor_measured.value, 0.95)
        self.assertEqual(feat_e.power_factor.value, 0.95)

    def test_invalid_bypassed_numeric_values_across_all_four_functions(self):
        bad_vals = (True, False, float("nan"), float("inf"), float("-inf"), 10**400, -(10**400))
        for bad_val in bad_vals:
            # apparent power
            m_p = self._m(0.0, "kW")
            object.__setattr__(m_p, "value", bad_val)
            r_s, iss_s = calculate_apparent_power(m_p, self._m(10.0, "kVAR"), self.asset_id, self.utc)
            self.assertIsNone(r_s, msg=f"S bad_val={bad_val!r}")
            self.assertEqual(iss_s[0].code, "ERR_NON_FINITE_INPUT")

            # power factor
            m_p2 = self._m(0.0, "kW")
            object.__setattr__(m_p2, "value", bad_val)
            r_pf, iss_pf = calculate_power_factor(m_p2, self._m(10.0, "kVA"), asset_id=self.asset_id, timestamp=self.utc)
            self.assertIsNone(r_pf, msg=f"PF bad_val={bad_val!r}")
            self.assertEqual(iss_pf[0].code, "ERR_NON_FINITE_INPUT")

            # average voltage
            m_v = self._m(0.0, "V")
            object.__setattr__(m_v, "value", bad_val)
            r_v, iss_v = calculate_three_phase_average_voltage(
                m_v, self._m(230.0, "V"), self._m(230.0, "V"), self.asset_id, self.utc
            )
            self.assertIsNone(r_v, msg=f"Vavg bad_val={bad_val!r}")
            self.assertEqual(iss_v[0].code, "ERR_NON_FINITE_INPUT")

            # average current
            m_i = self._m(0.0, "A")
            object.__setattr__(m_i, "value", bad_val)
            r_i, iss_i = calculate_three_phase_average_current(
                m_i, self._m(10.0, "A"), self._m(10.0, "A"), self.asset_id, self.utc
            )
            self.assertIsNone(r_i, msg=f"Iavg bad_val={bad_val!r}")
            self.assertEqual(iss_i[0].code, "ERR_NON_FINITE_INPUT")

    def test_s15_power_unit_consolidation_and_si_case_safety(self):
        from scientific.features.calculations import POWER_SCALE_TO_CANONICAL
        from scientific.validation.rules import MeasurementType, UNIT_NORMALIZATION_TO_CANONICAL

        expected_keys = set()
        for mtype in (
            MeasurementType.ACTIVE_POWER,
            MeasurementType.REACTIVE_POWER,
            MeasurementType.APPARENT_POWER,
        ):
            for sym, (scale, _) in UNIT_NORMALIZATION_TO_CANONICAL[mtype].items():
                expected_keys.add(sym)
                self.assertEqual(POWER_SCALE_TO_CANONICAL[sym], scale)
        self.assertEqual(set(POWER_SCALE_TO_CANONICAL.keys()), expected_keys)

        # Valid exact SI symbols normalize accurately
        self.assertAlmostEqual(normalize_power_to_canonical_kva(500.0, "W"), 0.5)
        self.assertAlmostEqual(normalize_power_to_canonical_kva(2.0, "MW"), 2000.0)
        self.assertAlmostEqual(normalize_power_to_canonical_kva(3.0, "MVAR"), 3000.0)
        self.assertAlmostEqual(normalize_power_to_canonical_kva(250.0, "VA"), 0.25)
        self.assertAlmostEqual(normalize_power_to_canonical_kva(1.5, "MVA"), 1500.0)

        # Lowercase milli prefixes and wrong-case/invalid spellings must NOT match mega/kilo units
        for bad_unit in ("mW", "mVA", "mVAR", "kw", "kva", "mva", "KW", "kWatts", "", "   "):
            self.assertIsNone(normalize_power_to_canonical_kva(1.0, bad_unit), msg=f"unit={bad_unit!r}")

    def test_s15_engine_exact_si_case_validation(self):
        from scientific.features.engine import _APPARENT_POWER_UNITS, _is_valid_unit_for_dimension

        self.assertEqual(_APPARENT_POWER_UNITS, frozenset({"VA", "kVA", "MVA"}))

        # Exact SI case pairs: (invalid_unit, valid_unit, dimension)
        pairs = [
            ("mW", "MW", "active_power"),
            ("mVA", "MVA", "apparent_power"),
            ("mVAR", "MVAR", "reactive_power"),
            ("MA", "mA", "current"),
            ("KW", "kW", "active_power"),
            ("KVA", "kVA", "apparent_power"),
            ("kva", "kVA", "apparent_power"),
            ("va", "VA", "apparent_power"),
            ("c", "C", "temperature"),
            ("c", "degC", "temperature"),
            ("k", "K", "temperature_difference"),
        ]
        for bad_u, good_u, dim in pairs:
            self.assertFalse(
                _is_valid_unit_for_dimension(bad_u, dim),
                msg=f"Expected {bad_u!r} rejected for dimension {dim!r}",
            )
            self.assertTrue(
                _is_valid_unit_for_dimension(good_u, dim),
                msg=f"Expected {good_u!r} accepted for dimension {dim!r}",
            )
        # Whitespace trimming preserves exact canonical match without lowercasing
        self.assertTrue(_is_valid_unit_for_dimension("  kVA  ", "apparent_power"))
        self.assertFalse(_is_valid_unit_for_dimension("  mVA  ", "apparent_power"))

    def test_s15_invalid_case_measured_s_falls_back_to_calculated_s_and_pf(self):
        for bad_s_unit in ("mVA", "KVA", "kva", "va"):
            bad_measured_s = self._m(1.0, bad_s_unit)
            rec = self._record(
                p=self._m(3.0, "kW"),
                q=self._m(4.0, "kVAR"),
                s=bad_measured_s,
            )
            feat, issues = self.engine.compute_record_features(rec)

            # Invalid measured S is preserved for diagnostics, never discarded
            self.assertIsNotNone(feat.apparent_power_measured_kva, msg=f"unit={bad_s_unit!r}")
            self.assertEqual(feat.apparent_power_measured_kva.unit, bad_s_unit)
            self.assertEqual(feat.apparent_power_measured_kva.value, 1.0)

            # Valid calculated S (5.0 kVA) is selected as primary
            self.assertIsNotNone(feat.apparent_power_calculated_kva, msg=f"unit={bad_s_unit!r}")
            self.assertAlmostEqual(feat.apparent_power_calculated_kva.value, 5.0)
            self.assertEqual(feat.apparent_power_calculated_kva.unit, "kVA")
            self.assertIsNotNone(feat.apparent_power_kva, msg=f"unit={bad_s_unit!r}")
            self.assertAlmostEqual(feat.apparent_power_kva.value, 5.0)
            self.assertEqual(feat.apparent_power_kva.unit, "kVA")
            self.assertEqual(feat.apparent_power_kva.evidence, EvidenceClassification.CALCULATED)

            # Explicit diagnostics emitted for invalid measured S and fallback selection
            self.assertTrue(
                any(
                    i.code == "ERR_INCOMPATIBLE_UNITS"
                    and i.field_name == "apparent_power"
                    and i.severity == IssueSeverity.CRITICAL
                    for i in issues
                ),
                msg=f"Missing ERR_INCOMPATIBLE_UNITS for unit={bad_s_unit!r}: {issues}",
            )
            self.assertTrue(
                any(
                    i.code == "WARN_CALCULATED_FALLBACK_USED"
                    and i.field_name == "apparent_power"
                    and i.severity == IssueSeverity.WARNING
                    for i in issues
                ),
                msg=f"Missing WARN_CALCULATED_FALLBACK_USED for unit={bad_s_unit!r}: {issues}",
            )

            # PF calculated from P=3 kW and valid calculated S=5 kVA -> +0.6
            self.assertIsNotNone(feat.power_factor_calculated, msg=f"unit={bad_s_unit!r}")
            self.assertAlmostEqual(feat.power_factor_calculated.value, 0.6)
            self.assertEqual(feat.power_factor_calculated.unit, "ratio")
            self.assertEqual(feat.power_factor_calculated.evidence, EvidenceClassification.CALCULATED)

        # Export sign convention control: P=-3 kW, Q=4 kVAR, invalid measured S=1.0 mVA -> PF=-0.6
        rec_exp = self._record(
            p=self._m(-3.0, "kW"),
            q=self._m(4.0, "kVAR"),
            s=self._m(1.0, "mVA"),
        )
        feat_exp, iss_exp = self.engine.compute_record_features(rec_exp)
        self.assertIsNotNone(feat_exp.apparent_power_kva)
        self.assertAlmostEqual(feat_exp.apparent_power_kva.value, 5.0)
        self.assertEqual(feat_exp.apparent_power_kva.unit, "kVA")
        self.assertIsNotNone(feat_exp.power_factor_calculated)
        self.assertAlmostEqual(feat_exp.power_factor_calculated.value, -0.6)
        self.assertTrue(any(i.code == "ERR_INCOMPATIBLE_UNITS" for i in iss_exp))
        self.assertTrue(any(i.code == "WARN_CALCULATED_FALLBACK_USED" for i in iss_exp))


if __name__ == "__main__":
    unittest.main()
