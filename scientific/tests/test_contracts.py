"""
GridPulse — Phase 2 Step 1 Scientific Architecture Contract Tests
Validates the structural integrity, invariants, and boundary conditions of
shared scientific contracts.
"""

from dataclasses import fields
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import unittest

from scientific.contracts.enums import (
    AgingStandardPreference,
    CoolingType,
    EvidenceClassification,
    InsulationClass,
    InsulationSystemType,
    IssueSeverity,
    MeasurementQuality,
    ParameterSourceClass,
    PhaseSequence,
    ThermalModelStandard,
    WindingMaterial,
)
from scientific.contracts.standards import StandardReference
from scientific.contracts.measurement import (
    CANONICAL_UNITS,
    Measurement,
    UnitMetadata,
)
from scientific.contracts.asset import (
    OperationalLimits,
    TransformerAssetSpec,
)
from scientific.contracts.provenance import (
    EngineeringAssumption,
    ProvenanceMetadata,
    compute_telemetry_digest,
)
from scientific.contracts.issues import (
    AssetSpecError,
    ContractViolationError,
    InsufficientTelemetryError,
    PhysicalBoundaryError,
    ProcessingIssue,
    ScientificEngineError,
    TelemetryValidationError,
)
from scientific.contracts.results import (
    AnomalyAssessmentResult,
    AssetDecisionResult,
    ElectricalFeaturesResult,
    PhaseImbalanceResult,
    ScientificRunResult,
    ThermalStateResult,
    TransformerLoadingResult,
    ValidationSummary,
    _to_json_compatible,
)

# Test importability of module-specific contracts
from scientific.ingestion.contracts import RawTelemetryBatch, RawTelemetryReading, RawTelemetryRecord
from scientific.validation.contracts import PhysicalBoundaryRule, ValidatedTelemetryBatch, ValidatedTelemetryRecord
from scientific.features.contracts import ElectricalCalculationInput, TransformerLoadingInput
from scientific.thermal.contracts import ProvenancedParameter, ThermalAnalysisInput, ThermalModelParameters
from scientific.thermal.engine import ThermalCalculationEngine
from scientific.imbalance.contracts import PhaseImbalanceInput, ThreePhaseQuantity
from scientific.imbalance.engine import PhaseImbalanceEngine
from scientific.anomaly.contracts import AnomalyBaselineSpec, AnomalyDetectionInput
from scientific.decisions.contracts import DecisionIntelligenceInput, DecisionRuleCriteria


class TestEvidenceClassification(unittest.TestCase):
    """Validates the locked 5-level scientific evidence classification."""

    def test_locked_evidence_values(self):
        expected = {"MEASURED", "CALCULATED", "MODELED", "INFERRED", "UNKNOWN"}
        actual = {e.value for e in EvidenceClassification}
        self.assertEqual(expected, actual)

    def test_evidence_is_str_subclass(self):
        self.assertEqual(EvidenceClassification.MEASURED, "MEASURED")
        self.assertEqual(EvidenceClassification.CALCULATED, "CALCULATED")
        self.assertEqual(EvidenceClassification.MODELED, "MODELED")
        self.assertEqual(EvidenceClassification.INFERRED, "INFERRED")
        self.assertEqual(EvidenceClassification.UNKNOWN, "UNKNOWN")


class TestMeasurementQuality(unittest.TestCase):
    """Validates standardized telemetry data quality states."""

    def test_quality_values(self):
        expected = {"GOOD", "SUSPECT", "BAD", "MISSING", "OUT_OF_RANGE", "CALIBRATION_EXPIRED"}
        actual = {q.value for q in MeasurementQuality}
        self.assertEqual(expected, actual)


class TestMeasurementRepresentation(unittest.TestCase):
    """Validates Measurement[T] contracts and invariants."""

    def test_valid_measurement_creation(self):
        now_utc = datetime.now(timezone.utc)
        m = Measurement(
            value=230.5,
            unit="V",
            evidence=EvidenceClassification.MEASURED,
            quality=MeasurementQuality.GOOD,
            timestamp=now_utc,
            sensor_id="PT-A01",
        )
        self.assertEqual(m.value, 230.5)
        self.assertEqual(m.unit, "V")
        self.assertEqual(m.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(m.quality, MeasurementQuality.GOOD)
        self.assertEqual(m.sensor_id, "PT-A01")

    def test_timezone_naive_rejected(self):
        naive_dt = datetime(2026, 9, 23, 12, 0, 0)  # No tzinfo
        with self.assertRaises(ValueError) as ctx:
            Measurement(
                value=230.5,
                unit="V",
                evidence=EvidenceClassification.MEASURED,
                quality=MeasurementQuality.GOOD,
                timestamp=naive_dt,
            )
        self.assertIn("timezone-aware", str(ctx.exception))

    def test_missing_data_invariant_enforced(self):
        """Missing telemetry must be explicitly None value with UNKNOWN evidence."""
        now_utc = datetime.now(timezone.utc)

        # Illegal: Missing quality with non-None value
        with self.assertRaises(ValueError) as ctx:
            Measurement(
                value=100.0,
                unit="A",
                evidence=EvidenceClassification.UNKNOWN,
                quality=MeasurementQuality.MISSING,
                timestamp=now_utc,
            )
        self.assertIn("value=None", str(ctx.exception))

        # Illegal: Missing quality with non-UNKNOWN evidence
        with self.assertRaises(ValueError) as ctx:
            Measurement(
                value=None,
                unit="A",
                evidence=EvidenceClassification.CALCULATED,
                quality=MeasurementQuality.MISSING,
                timestamp=now_utc,
            )
        self.assertIn("must carry evidence=UNKNOWN", str(ctx.exception))

        # Illegal: None value with GOOD quality
        with self.assertRaises(ValueError) as ctx:
            Measurement(
                value=None,
                unit="A",
                evidence=EvidenceClassification.UNKNOWN,
                quality=MeasurementQuality.GOOD,
                timestamp=now_utc,
            )
        self.assertIn("quality MISSING or BAD", str(ctx.exception))

    def test_create_missing_factory(self):
        now_utc = datetime.now(timezone.utc)
        m = Measurement.create_missing("degC", now_utc, sensor_id="TEMP-01", reason="Sensor offline")
        self.assertIsNone(m.value)
        self.assertEqual(m.quality, MeasurementQuality.MISSING)
        self.assertEqual(m.evidence, EvidenceClassification.UNKNOWN)
        self.assertEqual(m.unit, "degC")
        self.assertEqual(m.metadata.get("missing_reason"), "Sensor offline")


class TestUnitMetadata(unittest.TestCase):
    """Validates basic unit metadata catalog."""

    def test_canonical_units_catalog(self):
        expected_canonical = {
            "V": ("voltage", "V"),
            "kV": ("voltage", "V"),
            "A": ("current", "A"),
            "mA": ("current", "A"),
            "kA": ("current", "A"),
            "W": ("active_power", "kW"),
            "kW": ("active_power", "kW"),
            "MW": ("active_power", "kW"),
            "VAR": ("reactive_power", "kVAR"),
            "kVAR": ("reactive_power", "kVAR"),
            "MVAR": ("reactive_power", "kVAR"),
            "VA": ("apparent_power", "kVA"),
            "kVA": ("apparent_power", "kVA"),
            "MVA": ("apparent_power", "kVA"),
            "degC": ("temperature", "degC"),
            "C": ("temperature", "degC"),
            "°C": ("temperature", "degC"),
            "K": ("temperature_difference", "K"),
            "Hz": ("frequency", "Hz"),
            "pu": ("dimensionless", "pu"),
            "percent": ("dimensionless", "percent"),
            "%": ("dimensionless", "percent"),
            "ratio": ("dimensionless", "ratio"),
            "hours": ("time", "hours"),
            "h": ("time", "hours"),
            "seconds": ("time", "seconds"),
            "degrees": ("angle", "degrees"),
            "deg": ("angle", "degrees"),
            "degree": ("angle", "degrees"),
            "°": ("angle", "degrees"),
        }
        for symbol, (dim, canon) in expected_canonical.items():
            self.assertIn(symbol, CANONICAL_UNITS, msg=f"Missing {symbol!r} in CANONICAL_UNITS")
            meta = CANONICAL_UNITS[symbol]
            self.assertEqual(meta.dimension, dim, msg=f"Wrong dimension for {symbol!r}")
            self.assertEqual(meta.canonical_unit, canon, msg=f"Wrong canonical unit for {symbol!r}")

    def test_measurement_rejects_empty_whitespace_and_non_string_units(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        for bad_unit in ("", " ", "   \t\n", None, 123):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for unit={bad_unit!r}"):
                Measurement(
                    value=10.0,
                    unit=bad_unit,  # type: ignore[arg-type]
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=ts,
                )
            with self.assertRaises(ValueError, msg=f"Expected ValueError in create_missing for unit={bad_unit!r}"):
                Measurement.create_missing(unit=bad_unit, timestamp=ts)  # type: ignore[arg-type]


class TestTransformerAssetSpec(unittest.TestCase):
    """Validates transformer asset specifications and boundary rules."""

    def setUp(self):
        self.valid_spec = TransformerAssetSpec(
            asset_id="TX-SUB01-DT04",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=433.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
            vector_group="Dyn11",
            impedance_percent=4.5,
        )

    def test_valid_spec_creation(self):
        self.assertEqual(self.valid_spec.asset_id, "TX-SUB01-DT04")
        self.assertEqual(self.valid_spec.rated_power_kva, 500.0)
        self.assertEqual(self.valid_spec.phases, 3)

    def test_spec_invalid_rated_power(self):
        with self.assertRaises(ValueError):
            TransformerAssetSpec(
                asset_id="TX-INVALID",
                rated_power_kva=-10.0,  # Negative
                primary_voltage_v=11000.0,
                secondary_voltage_v=433.0,
                rated_frequency_hz=50.0,
                phases=3,
                cooling_type=CoolingType.ONAN,
                winding_material=WindingMaterial.COPPER,
                insulation_class=InsulationClass.CLASS_A_105,
            )

    def test_spec_invalid_frequency(self):
        with self.assertRaises(ValueError):
            TransformerAssetSpec(
                asset_id="TX-INVALID",
                rated_power_kva=500.0,
                primary_voltage_v=11000.0,
                secondary_voltage_v=433.0,
                rated_frequency_hz=45.0,  # Non-standard
                phases=3,
                cooling_type=CoolingType.ONAN,
                winding_material=WindingMaterial.COPPER,
                insulation_class=InsulationClass.CLASS_A_105,
            )


class TestStandardReferenceAndAssumptions(unittest.TestCase):
    """Validates standards reference representation and explicit assumptions."""

    def test_standard_reference_structure(self):
        std = StandardReference(
            standard_id="IEEE C57.91",
            edition_year="2011",
            purpose_context="Guide for Loading Mineral-Oil-Immersed Transformers",
            associated_target="Thermal state model differential equations",
        )
        self.assertEqual(std.standard_id, "IEEE C57.91")
        self.assertEqual(std.edition_year, "2011")
        self.assertIsNotNone(std.purpose_context)

    def test_engineering_assumption_structure(self):
        std = StandardReference(
            standard_id="IEC 60076-7",
            edition_year="2018",
            purpose_context="Loading guide for mineral-oil-immersed power transformers",
        )
        assumption = EngineeringAssumption(
            parameter_name="ambient_temperature_c",
            assumed_value=30.0,
            unit="degC",
            rationale="Local ambient sensor unmetered; applied IEC standard yearly average",
            standard_reference=std,
            sensitivity_impact="HIGH",
        )
        self.assertEqual(assumption.parameter_name, "ambient_temperature_c")
        self.assertEqual(assumption.assumed_value, 30.0)
        self.assertEqual(assumption.sensitivity_impact, "HIGH")

    def test_provenance_digest_computation(self):
        raw_payload = b'{"asset_id": "TX-01", "timestamp": "2026-09-23T12:00:00Z", "va": 230.1}'
        digest = compute_telemetry_digest(raw_payload)
        expected = hashlib.sha256(raw_payload).hexdigest()
        self.assertEqual(digest, expected)
        self.assertEqual(len(digest), 64)

        now_utc = datetime.now(timezone.utc)
        prov = ProvenanceMetadata(
            pipeline_version="0.2.0-step1",
            execution_timestamp=now_utc,
            telemetry_digest=digest,
            asset_id="TX-01",
        )
        self.assertEqual(prov.telemetry_digest, digest)


class TestScientificRunResultStructure(unittest.TestCase):
    """Validates top-level ScientificRunResult container and serialization."""

    def test_result_structure_and_serialization(self):
        now_utc = datetime.now(timezone.utc)
        raw_bytes = b"telemetry_stream_data_test"
        digest = compute_telemetry_digest(raw_bytes)

        provenance = ProvenanceMetadata(
            pipeline_version="0.2.0-step1",
            execution_timestamp=now_utc,
            telemetry_digest=digest,
            asset_id="TX-SUB02-DT007",
            evidence_tally={"MEASURED": 6, "CALCULATED": 0, "MODELED": 0, "INFERRED": 0, "UNKNOWN": 1},
        )
        summary = ValidationSummary(
            total_records=100,
            valid_records=98,
            suspect_records=1,
            bad_records=1,
            missing_records=0,
            dropped_records=0,
        )

        run_result = ScientificRunResult(
            run_id="test-run-uuid-001",
            asset_id="TX-SUB02-DT007",
            time_window_start=now_utc,
            time_window_end=now_utc,
            pipeline_version="0.2.0-step1",
            provenance=provenance,
            validation_summary=summary,
            electrical_features=ElectricalFeaturesResult(is_computed=False),
            transformer_loading=TransformerLoadingResult(is_computed=False),
            thermal_state=ThermalStateResult(is_computed=False),
            phase_imbalance=PhaseImbalanceResult(is_computed=False),
            anomaly_assessment=AnomalyAssessmentResult(is_computed=False),
            decision_intelligence=AssetDecisionResult(is_computed=False),
        )

        d = run_result.to_dict()
        self.assertEqual(d["run_id"], "test-run-uuid-001")
        self.assertEqual(d["asset_id"], "TX-SUB02-DT007")
        self.assertEqual(d["validation_summary"]["valid_records"], 98)
        self.assertFalse(d["electrical_features"]["is_computed"])
        self.assertFalse(d["thermal_state"]["is_computed"])
        self.assertFalse(d["decision_intelligence"]["is_computed"])


class TestNoAlgorithmsInStep1(unittest.TestCase):
    """
    Verifies that Step 1 result contracts do not execute algorithms,
    formulas, or model calculations.
    """

    def test_results_remain_uncomputed(self):
        ef = ElectricalFeaturesResult()
        self.assertFalse(ef.is_computed)
        self.assertIsNone(ef.active_power_kw)

        tl = TransformerLoadingResult()
        self.assertFalse(tl.is_computed)
        self.assertIsNone(tl.loading_ratio_pu)

        ts = ThermalStateResult()
        self.assertFalse(ts.is_computed)
        self.assertIsNone(ts.hot_spot_temp_c)

        pi = PhaseImbalanceResult()
        self.assertFalse(pi.is_computed)
        self.assertIsNone(pi.voltage_unbalance_factor_vuf)

        aa = AnomalyAssessmentResult()
        self.assertFalse(aa.is_computed)
        self.assertIsNone(aa.anomaly_score)

        di = AssetDecisionResult()
        self.assertFalse(di.is_computed)
        self.assertIsNone(di.health_index)


class TestTransformerLoadingContracts(unittest.TestCase):
    """
    Validates Phase 2 Step 4 transformer loading contracts.
    Enforces that TransformerLoadingResult has NO per-phase loading fields.
    """

    def test_no_phase_loading_fields_in_contract(self):
        tl = TransformerLoadingResult()
        self.assertFalse(hasattr(tl, "phase_a_loading_pu"))
        self.assertFalse(hasattr(tl, "phase_b_loading_pu"))
        self.assertFalse(hasattr(tl, "phase_c_loading_pu"))

    def test_serialization_contains_no_phase_fields(self):
        now_utc = datetime.now(timezone.utc)
        provenance = ProvenanceMetadata(
            pipeline_version="0.2.0-step4",
            execution_timestamp=now_utc,
            telemetry_digest="a" * 64,
            asset_id="TX-01",
        )
        summary = ValidationSummary(
            total_records=1, valid_records=1, suspect_records=0, bad_records=0, missing_records=0, dropped_records=0
        )
        run_res = ScientificRunResult(
            run_id="run-loading-001",
            asset_id="TX-01",
            time_window_start=now_utc,
            time_window_end=now_utc,
            pipeline_version="0.2.0-step4",
            provenance=provenance,
            validation_summary=summary,
            transformer_loading=TransformerLoadingResult(is_computed=False),
        )
        d = run_res.to_dict()
        tl_dict = d["transformer_loading"]
        self.assertIsNotNone(tl_dict)
        self.assertNotIn("phase_a_loading_pu", tl_dict)
        self.assertNotIn("phase_b_loading_pu", tl_dict)
        self.assertNotIn("phase_c_loading_pu", tl_dict)


class TestPhase2Step5ThermalContracts(unittest.TestCase):
    """Validates Phase 2 Step 5 thermal contracts, enums, and serialization."""

    def test_thermal_enums_members(self):
        from scientific.contracts.enums import (
            ThermalModelStandard,
            AgingStandardPreference,
            InsulationSystemType,
            ParameterSourceClass,
        )
        self.assertEqual({s.value for s in ThermalModelStandard}, {"IEEE", "IEC"})
        self.assertEqual({s.value for s in AgingStandardPreference}, {"IEEE", "IEC"})
        self.assertEqual(
            {s.value for s in InsulationSystemType},
            {"THERMALLY_UPGRADED_PAPER", "NON_THERMALLY_UPGRADED_PAPER"},
        )
        self.assertEqual(
            {s.value for s in ParameterSourceClass},
            {
                "FACTORY_TEST",
                "MANUFACTURER_DOCUMENT",
                "ASSET_VERIFIED",
                "ENGINEERING_ASSUMPTION",
                "UNKNOWN",
            },
        )

    def test_provenanced_parameter_approval(self):
        from scientific.thermal.contracts import ProvenancedParameter
        from scientific.contracts.enums import ParameterSourceClass

        param_approved = ProvenancedParameter(
            parameter_name="rated_top_oil_rise_k",
            value=55.0,
            unit="K",
            source_class=ParameterSourceClass.FACTORY_TEST,
            reference_document="FAT-001.pdf",
            is_verified=True,
            applicable_asset_id="TX-01",
        )
        self.assertTrue(param_approved.is_approved_for_high_consequence())

        param_assumption = ProvenancedParameter(
            parameter_name="rated_top_oil_rise_k",
            value=55.0,
            unit="K",
            source_class=ParameterSourceClass.ENGINEERING_ASSUMPTION,
            reference_document="Typical",
            is_verified=True,
            applicable_asset_id="TX-01",
        )
        self.assertFalse(param_assumption.is_approved_for_high_consequence())

        param_unverified = ProvenancedParameter(
            parameter_name="rated_top_oil_rise_k",
            value=55.0,
            unit="K",
            source_class=ParameterSourceClass.FACTORY_TEST,
            reference_document="FAT-001.pdf",
            is_verified=False,
            applicable_asset_id="TX-01",
        )
        self.assertFalse(param_unverified.is_approved_for_high_consequence())

    def test_thermal_state_result_serialization(self):
        from scientific.contracts.results import ThermalIntervalResult, ThermalStateResult, ScientificRunResult
        from scientific.contracts.enums import ThermalModelStandard, AgingStandardPreference

        now_utc = datetime.now(timezone.utc)
        ts = ThermalStateResult(
            is_computed=True,
            timestamp=now_utc,
            asset_id="TX-01",
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
        )
        self.assertTrue(ts.is_computed)
        self.assertEqual(ts.thermal_model_standard, ThermalModelStandard.IEEE)

        run_res = ScientificRunResult(
            run_id="run-thermal-001",
            asset_id="TX-01",
            time_window_start=now_utc,
            time_window_end=now_utc,
            pipeline_version="0.2.0-step5",
            provenance=ProvenanceMetadata(
                pipeline_version="0.2.0-step5",
                execution_timestamp=now_utc,
                telemetry_digest="b" * 64,
                asset_id="TX-01",
            ),
            validation_summary=ValidationSummary(1, 1, 0, 0, 0, 0),
            thermal_state=ts,
        )
        d = run_res.to_dict()
        self.assertIsNotNone(d["thermal_state"])
        self.assertEqual(d["thermal_state"]["thermal_model_standard"], "IEEE")
        self.assertEqual(d["thermal_state"]["aging_standard"], "IEEE")


class TestStep31CoreContractHardening(unittest.TestCase):
    """Regression tests for Stage 3 Step 3.1 (S-09 strict contracts + S-16 nullable issue timestamp)."""

    def setUp(self):
        self.utc = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.ist = datetime(2026, 12, 22, 11, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        self.naive = datetime(2026, 12, 22, 6, 0, 0)

    def _valid_spec_kwargs(self, **overrides):
        base = dict(
            asset_id="TX-S31-01",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=433.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )
        base.update(overrides)
        return base

    # --- Task A: Measurement ---
    def test_s09_measurement_valid_numeric_and_zero_and_non_numeric(self):
        for val in (230, 230.5, 0, 0.0, -12.5):
            m = Measurement(
                value=val,
                unit="V",
                evidence=EvidenceClassification.MEASURED,
                quality=MeasurementQuality.GOOD,
                timestamp=self.utc,
            )
            self.assertEqual(m.value, val)

        # Generic non-numeric Measurement[str] remains supported
        m_str = Measurement(
            value="OK",
            unit="status",
            evidence=EvidenceClassification.MEASURED,
            quality=MeasurementQuality.GOOD,
            timestamp=self.utc,
        )
        self.assertEqual(m_str.value, "OK")

    def test_s09_measurement_rejects_bool_and_non_finite(self):
        for bad_val in (True, False, float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                Measurement(
                    value=bad_val,
                    unit="V",
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=self.utc,
                )

    def test_s09_measurement_strict_utc_timestamp(self):
        for bad_ts in (self.naive, self.ist, "2026-12-22T06:00:00Z"):
            with self.assertRaises(ValueError):
                Measurement(
                    value=230.0,
                    unit="V",
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=bad_ts,
                )

    def test_s09_create_missing_strict_utc_timestamp(self):
        m_ok = Measurement.create_missing("V", self.utc, sensor_id="PT-1", reason="Absent")
        self.assertIsNone(m_ok.value)
        self.assertEqual(m_ok.quality, MeasurementQuality.MISSING)
        self.assertEqual(m_ok.evidence, EvidenceClassification.UNKNOWN)
        self.assertEqual(m_ok.timestamp, self.utc)
        self.assertEqual(m_ok.metadata.get("missing_reason"), "Absent")

        for bad_ts in (self.naive, self.ist, "2026-12-22T06:00:00Z"):
            with self.assertRaises(ValueError):
                Measurement.create_missing("V", bad_ts)

    # --- Task B: TransformerAssetSpec & OperationalLimits ---
    def test_s09_asset_spec_valid_and_optional_zero_losses(self):
        spec_none = TransformerAssetSpec(**self._valid_spec_kwargs())
        self.assertIsNone(spec_none.no_load_loss_kw)
        self.assertIsNone(spec_none.full_load_loss_kw)

        spec_zero = TransformerAssetSpec(**self._valid_spec_kwargs(no_load_loss_kw=0.0, full_load_loss_kw=0.0))
        self.assertEqual(spec_zero.no_load_loss_kw, 0.0)
        self.assertEqual(spec_zero.full_load_loss_kw, 0.0)

        spec_pos = TransformerAssetSpec(
            **self._valid_spec_kwargs(impedance_percent=4.5, no_load_loss_kw=1.2, full_load_loss_kw=6.8)
        )
        self.assertEqual(spec_pos.impedance_percent, 4.5)
        self.assertEqual(spec_pos.no_load_loss_kw, 1.2)
        self.assertEqual(spec_pos.full_load_loss_kw, 6.8)

    def test_s09_asset_spec_rejects_invalid_numeric_fields(self):
        bad_mandatory = (0.0, -5.0, float("nan"), float("inf"), float("-inf"), True, False)
        for field_name in ("rated_power_kva", "primary_voltage_v", "secondary_voltage_v", "impedance_percent"):
            for bad_val in bad_mandatory:
                with self.assertRaises(ValueError, msg=f"{field_name}={bad_val!r}"):
                    TransformerAssetSpec(**self._valid_spec_kwargs(**{field_name: bad_val}))

        bad_losses = (-0.1, float("nan"), float("inf"), float("-inf"), True, False)
        for field_name in ("no_load_loss_kw", "full_load_loss_kw"):
            for bad_val in bad_losses:
                with self.assertRaises(ValueError, msg=f"{field_name}={bad_val!r}"):
                    TransformerAssetSpec(**self._valid_spec_kwargs(**{field_name: bad_val}))

        for bad_phases in (True, False, 0, 2, 4):
            with self.assertRaises(ValueError):
                TransformerAssetSpec(**self._valid_spec_kwargs(phases=bad_phases))

        for bad_freq in (True, False, float("nan"), float("inf"), 45.0):
            with self.assertRaises(ValueError):
                TransformerAssetSpec(**self._valid_spec_kwargs(rated_frequency_hz=bad_freq))

    def test_s09_operational_limits_validation(self):
        # Legitimate zeros allowed where meaningful
        limits_zero = OperationalLimits(
            max_continuous_loading_pu=0.0,
            emergency_loading_pu=0.0,
            max_top_oil_temp_c=0.0,
            max_hot_spot_temp_c=10.0,
            voltage_tolerance_lower_pu=0.0,
            voltage_tolerance_upper_pu=0.0,
            max_voltage_unbalance_percent=0.0,
            max_current_unbalance_percent=0.0,
        )
        self.assertEqual(limits_zero.max_voltage_unbalance_percent, 0.0)

        # Negative values rejected for non-negative fields
        for field_name in (
            "max_continuous_loading_pu",
            "emergency_loading_pu",
            "voltage_tolerance_lower_pu",
            "voltage_tolerance_upper_pu",
            "max_voltage_unbalance_percent",
            "max_current_unbalance_percent",
        ):
            with self.assertRaises(ValueError, msg=f"{field_name}=-0.1"):
                OperationalLimits(**{field_name: -0.1})

        # Bool and non-finite rejected across all numeric fields
        all_fields = (
            "max_continuous_loading_pu",
            "emergency_loading_pu",
            "max_hot_spot_temp_c",
            "max_top_oil_temp_c",
            "voltage_tolerance_lower_pu",
            "voltage_tolerance_upper_pu",
            "max_voltage_unbalance_percent",
            "max_current_unbalance_percent",
        )
        for field_name in all_fields:
            for bad_val in (True, False, float("nan"), float("inf"), float("-inf")):
                with self.assertRaises(ValueError, msg=f"{field_name}={bad_val!r}"):
                    OperationalLimits(**{field_name: bad_val})

        # Existing temperature ordering invariant preserved
        with self.assertRaises(ValueError):
            OperationalLimits(max_top_oil_temp_c=105.0, max_hot_spot_temp_c=105.0)

    # --- Task C: ProvenanceMetadata ---
    def test_s09_provenance_digest_and_timestamp(self):
        for good_digest in ("a" * 64, "A" * 64, "0123456789abcdefABCDEF" * 2 + "0123456789abcdefabcd"):
            prov = ProvenanceMetadata(
                pipeline_version="0.2.0",
                execution_timestamp=self.utc,
                telemetry_digest=good_digest,
                asset_id="TX-S31-01",
            )
            self.assertEqual(prov.telemetry_digest, good_digest)

        bad_digests = ("", "a" * 63, "a" * 65, "z" * 64, "g" + "0" * 63, "a" * 64 + "\n", None)
        for bad_digest in bad_digests:
            with self.assertRaises(ValueError, msg=f"digest={bad_digest!r}"):
                ProvenanceMetadata(
                    pipeline_version="0.2.0",
                    execution_timestamp=self.utc,
                    telemetry_digest=bad_digest,
                    asset_id="TX-S31-01",
                )

        for bad_ts in (self.naive, self.ist, "2026-12-22T06:00:00Z"):
            with self.assertRaises(ValueError, msg=f"ts={bad_ts!r}"):
                ProvenanceMetadata(
                    pipeline_version="0.2.0",
                    execution_timestamp=bad_ts,
                    telemetry_digest="a" * 64,
                    asset_id="TX-S31-01",
                )

    # --- Task D: ProcessingIssue.timestamp (S-16) ---
    def test_s16_processing_issue_nullable_and_strict_utc(self):
        iss_omitted = ProcessingIssue(stage="test", severity=IssueSeverity.WARNING, code="W_TEST", message="m")
        self.assertIsNone(iss_omitted.timestamp)

        iss_none = ProcessingIssue(
            stage="test", severity=IssueSeverity.WARNING, code="W_TEST", message="m", timestamp=None
        )
        self.assertIsNone(iss_none.timestamp)

        iss_utc = ProcessingIssue(
            stage="test", severity=IssueSeverity.WARNING, code="W_TEST", message="m", timestamp=self.utc
        )
        self.assertEqual(iss_utc.timestamp, self.utc)

        for bad_ts in (self.naive, self.ist, "2026-12-22T06:00:00Z"):
            with self.assertRaises(ValueError, msg=f"ts={bad_ts!r}"):
                ProcessingIssue(
                    stage="test", severity=IssueSeverity.WARNING, code="W_TEST", message="m", timestamp=bad_ts
                )

    def test_s16_scientific_run_result_to_dict_handles_none_issue_timestamp(self):
        iss_none = ProcessingIssue(
            stage="test", severity=IssueSeverity.WARNING, code="W_NONE_TS", message="no timestamp"
        )
        iss_utc = ProcessingIssue(
            stage="test", severity=IssueSeverity.INFO, code="I_UTC_TS", message="with utc", timestamp=self.utc
        )
        run = ScientificRunResult(
            run_id="run-s16-001",
            asset_id="TX-S31-01",
            time_window_start=self.utc,
            time_window_end=self.utc,
            pipeline_version="0.2.0",
            provenance=ProvenanceMetadata(
                pipeline_version="0.2.0",
                execution_timestamp=self.utc,
                telemetry_digest="0" * 64,
                asset_id="TX-S31-01",
            ),
            validation_summary=ValidationSummary(1, 1, 0, 0, 0, 0),
            issues=[iss_none, iss_utc],
        )
        d = run.to_dict()
        self.assertIsNone(d["issues"][0]["timestamp"])
        self.assertEqual(d["issues"][1]["timestamp"], self.utc.isoformat())

    def test_i01_measurement_rejects_oversized_integers_and_booleans_with_value_error(self):
        # Oversized positive and negative integers raise ValueError (never uncaught OverflowError)
        for bad_val in (10**400, -(10**400), True, False, float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError, msg=f"Measurement value={type(bad_val).__name__}"):
                Measurement(
                    value=bad_val,
                    unit="kW",
                    evidence=EvidenceClassification.MEASURED,
                    quality=MeasurementQuality.GOOD,
                    timestamp=self.utc,
                )

        # Valid ordinary integer and float values remain accepted unchanged
        for good_val in (0, 42, -10, 0.0, 123.45, 1e308):
            m = Measurement(
                value=good_val,
                unit="kW",
                evidence=EvidenceClassification.MEASURED,
                quality=MeasurementQuality.GOOD,
                timestamp=self.utc,
            )
            self.assertEqual(m.value, good_val)


class TestStage352LosslessSerialization(unittest.TestCase):
    """Regression tests for Stage 3.5.2 (S-13 lossless, strict JSON-compatible serialization)."""

    def setUp(self):
        self.t0 = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.asset_id = "TX-S352-01"
        self.spec = TransformerAssetSpec(
            asset_id=self.asset_id,
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=433.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )

    def _make_run(self, **overrides):
        base = dict(
            run_id="run-s352-001",
            asset_id=self.asset_id,
            time_window_start=self.t0,
            time_window_end=self.t1,
            pipeline_version="0.2.0-s352",
            provenance=ProvenanceMetadata(
                pipeline_version="0.2.0-s352",
                execution_timestamp=self.t1,
                telemetry_digest="a" * 64,
                asset_id=self.asset_id,
                standards_referenced=[
                    StandardReference("IEEE C57.91", "2011", "Thermal modeling", associated_target="thermal_state"),
                ],
                assumptions_applied=[
                    EngineeringAssumption(
                        parameter_name="ambient_proxy",
                        assumed_value=(30.0, float("nan"), complex(1.0, float("inf"))),
                        unit="degC",
                        rationale="Unit test complex/non-finite assumption serialization",
                        standard_reference=StandardReference(
                            "IEC 60076-7", "2018", "Ambient reference", associated_target="ambient_temp_c"
                        ),
                        sensitivity_impact="LOW",
                    )
                ],
                evidence_tally={"MEASURED": 4, "CALCULATED": 2},
            ),
            validation_summary=ValidationSummary(2, 2, 0, 0, 0, 0),
        )
        base.update(overrides)
        return ScientificRunResult(**base)

    def _make_real_thermal_result(self):
        def pp(name, val, unit):
            return ProvenancedParameter(
                parameter_name=name,
                value=val,
                unit=unit,
                source_class=ParameterSourceClass.FACTORY_TEST,
                reference_document="FAT-S352",
                is_verified=True,
                applicable_asset_id=self.asset_id,
            )

        params = ThermalModelParameters(
            rated_top_oil_rise_k=pp("rated_top_oil_rise_k", 55.0, "K"),
            rated_hot_spot_rise_k=pp("rated_hot_spot_rise_k", 25.0, "K"),
            loss_ratio_r=pp("loss_ratio_r", 5.0, ""),
            oil_exponent_x=pp("oil_exponent_x", 0.8, ""),
            winding_exponent_y=pp("winding_exponent_y", 0.8, ""),
            time_constant_oil_hours=pp("time_constant_oil_hours", 3.0, "h"),
            time_constant_winding_hours=pp("time_constant_winding_hours", 0.1, "h"),
            reference_life_hours=pp("reference_life_hours", 180000.0, "h"),
        )
        lrs = [
            TransformerLoadingResult(
                is_computed=True,
                loading_ratio_pu=Measurement(0.9, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t0),
                loading_percent=Measurement(90.0, "%", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t0),
            ),
            TransformerLoadingResult(
                is_computed=True,
                loading_ratio_pu=Measurement(1.0, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t1),
                loading_percent=Measurement(100.0, "%", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t1),
            ),
        ]
        # Intentionally include trailing non-finite entries to verify RFC 8259 strict JSON safety
        inp = ThermalAnalysisInput(
            asset_id=self.asset_id,
            loading_results=lrs,
            thermal_parameters=params,
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0, float("nan"), float("inf"), float("-inf")],
            measured_top_oil_series=[85.0, 85.0],
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, _ = ThermalCalculationEngine().analyze_batch(inp)
        return res[0]

    def _make_real_imbalance_result(self):
        v_tp = ThreePhaseQuantity.from_phasors(
            Measurement(230.0, "V", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(0.0, "deg", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(226.0, "V", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(-121.0, "deg", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(234.0, "V", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(119.5, "deg", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            asset_id=self.asset_id,
            timestamp=self.t0,
            phase_sequence=PhaseSequence.ABC,
        )
        i_tp = ThreePhaseQuantity.from_phasors(
            Measurement(100.0, "A", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(-10.0, "deg", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(112.0, "A", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(-130.0, "deg", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(95.0, "A", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            Measurement(110.0, "deg", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, self.t0),
            asset_id=self.asset_id,
            timestamp=self.t0,
            phase_sequence=PhaseSequence.ABC,
        )
        features = ElectricalFeaturesResult(
            is_computed=True,
            v_a_rms=v_tp.phase_a.magnitude,
            v_b_rms=v_tp.phase_b.magnitude,
            v_c_rms=v_tp.phase_c.magnitude,
            i_a_rms=i_tp.phase_a.magnitude,
            i_b_rms=i_tp.phase_b.magnitude,
            i_c_rms=i_tp.phase_c.magnitude,
        )
        loading = TransformerLoadingResult(
            is_computed=True,
            loading_ratio_pu=Measurement(0.8, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t0),
        )
        inp = PhaseImbalanceInput(
            features=features,
            loading=loading,
            asset_spec=self.spec,
            voltage_three_phase=v_tp,
            current_three_phase=i_tp,
        )
        res, _ = PhaseImbalanceEngine().compute_imbalance(inp)
        return res

    def test_full_real_step5_and_step6_serialization_is_lossless_and_strict_json(self):
        thermal_res = self._make_real_thermal_result()
        imb_res = self._make_real_imbalance_result()
        run_issue_none_ts = ProcessingIssue(
            stage="pipeline", severity=IssueSeverity.INFO, code="I_RUN", message="no ts", timestamp=None
        )
        meta_meas = Measurement(
            value=10.0,
            unit="kW",
            evidence=EvidenceClassification.MEASURED,
            quality=MeasurementQuality.GOOD,
            timestamp=self.t0,
            metadata={"ts": self.t0, "ev": EvidenceClassification.INFERRED, "pair": (1, 2), "z": complex(3.0, -4.0)},
        )
        features = ElectricalFeaturesResult(
            is_computed=True,
            active_power_kw=meta_meas,
            calculation_provenance={"note_tuple": ("a", EvidenceClassification.CALCULATED)},
        )
        run = self._make_run(
            electrical_features=features,
            thermal_state=thermal_res,
            phase_imbalance=imb_res,
            issues=[run_issue_none_ts],
        )

        d = run.to_dict()
        # Strict RFC 8259 JSON encoding MUST succeed (allow_nan=False)
        encoded = json.dumps(d, allow_nan=False)
        round_tripped = json.loads(encoded)
        self.assertEqual(round_tripped["asset_id"], self.asset_id)

        # 1. All 31 ThermalStateResult fields survive (26 baseline + 5 Stage 4.4 modeled-reference fields)
        ts_fields = {f.name for f in fields(ThermalStateResult)}
        self.assertEqual(len(ts_fields), 31)
        self.assertEqual(set(d["thermal_state"].keys()), ts_fields)
        self.assertEqual(d["thermal_state"]["timestamp"], self.t0.isoformat())
        self.assertEqual(d["thermal_state"]["asset_id"], self.asset_id)
        self.assertEqual(d["thermal_state"]["insulation_system"], "THERMALLY_UPGRADED_PAPER")
        self.assertEqual(d["thermal_state"]["thermal_model_standard"], "IEEE")
        self.assertEqual(d["thermal_state"]["aging_standard"], "IEEE")
        self.assertEqual(d["thermal_state"]["faa_reference_temperature_c"], 110.0)
        self.assertEqual(d["thermal_state"]["v_reference_temperature_c"], 110.0)
        self.assertIsNotNone(d["thermal_state"]["cumulative_aging_hours"])
        fwd = d["thermal_state"]["forward_interval_result"]
        self.assertEqual(
            set(fwd.keys()),
            {"timestamp_start", "timestamp_end", "duration_hours", "equivalent_aging_hours", "is_continuity_break", "is_quarantined"},
        )
        self.assertEqual(fwd["timestamp_start"], self.t0.isoformat())
        self.assertEqual(fwd["timestamp_end"], self.t1.isoformat())
        # Thermal issues preserve nullable timestamp
        self.assertTrue(len(d["thermal_state"]["issues"]) >= 1)
        self.assertTrue(any(i["timestamp"] is None for i in d["thermal_state"]["issues"]))
        # Non-finite unmatched trailing entries encoded using tagged objects
        trailing = d["thermal_state"]["calculation_provenance"]["series_length_mismatches"]["ambient_temperature_series"]["unmatched_trailing_entries"]
        self.assertEqual(
            trailing,
            [{"$number": "NaN"}, {"$number": "Infinity"}, {"$number": "-Infinity"}],
        )

        # 2. All 15 PhaseImbalanceResult fields survive
        pi_fields = {f.name for f in fields(PhaseImbalanceResult)}
        self.assertEqual(len(pi_fields), 15)
        self.assertEqual(set(d["phase_imbalance"].keys()), pi_fields)
        self.assertEqual(d["phase_imbalance"]["timestamp"], self.t0.isoformat())
        self.assertEqual(d["phase_imbalance"]["asset_id"], self.asset_id)
        self.assertIsNotNone(d["phase_imbalance"]["calculation_provenance"])
        # Nested imbalance dataclasses
        v_mag = d["phase_imbalance"]["voltage_magnitude_imbalance"]
        self.assertEqual(v_mag["quantity_type"], "VOLTAGE")
        self.assertIn("A", v_mag["deviations_signed"])
        v_sym = d["phase_imbalance"]["voltage_symmetrical_components"]
        self.assertEqual(v_sym["phase_sequence"], "ABC")
        self.assertEqual(v_sym["evidence"], "CALCULATED")
        self.assertIn("real", v_sym["positive_sequence"])
        self.assertEqual(v_sym["positive_sequence"]["angle_convention"], "COSINE_REFERENCE")
        i_sym = d["phase_imbalance"]["current_symmetrical_components"]
        self.assertIsNotNone(i_sym["neutral_current"])
        der = d["phase_imbalance"]["derating_assessment"]
        self.assertIsInstance(der["method_applied"], str)
        self.assertIn("status", der)
        self.assertIsInstance(d["phase_imbalance"]["issues"], list)

        # 3. Provenance associated_target preserved on assumptions_applied
        self.assertEqual(
            d["provenance"]["assumptions_applied"][0]["standard_reference"]["associated_target"],
            "ambient_temp_c",
        )
        self.assertEqual(
            d["provenance"]["assumptions_applied"][0]["assumed_value"],
            [30.0, {"$number": "NaN"}, {"real": 1.0, "imag": {"$number": "Infinity"}}],
        )

        # 4. Run-level issue & nested metadata/provenance conversions
        self.assertIsNone(d["issues"][0]["timestamp"])
        meta = d["electrical_features"]["active_power_kw"]["metadata"]
        self.assertEqual(meta["ts"], self.t0.isoformat())
        self.assertEqual(meta["ev"], "INFERRED")
        self.assertEqual(meta["pair"], [1, 2])
        self.assertEqual(meta["z"], {"real": 3.0, "imag": -4.0})
        self.assertEqual(
            d["electrical_features"]["calculation_provenance"]["note_tuple"],
            ["a", "CALCULATED"],
        )

        # 5. Returned mutable containers do not alias source objects
        d["electrical_features"]["active_power_kw"]["metadata"]["pair"].append(999)
        self.assertEqual(meta_meas.metadata["pair"], (1, 2))
        d["provenance"]["evidence_tally"]["MEASURED"] = 999
        self.assertEqual(run.provenance.evidence_tally["MEASURED"], 4)
        d["phase_imbalance"]["calculation_provenance"]["mutated"] = True
        self.assertNotIn("mutated", imb_res.calculation_provenance)

    def test_optional_none_subresults_and_nullable_timestamps(self):
        run = self._make_run(
            thermal_state=ThermalStateResult(is_computed=False, timestamp=None, asset_id=None),
            phase_imbalance=PhaseImbalanceResult(is_computed=False, timestamp=None, asset_id=None),
        )
        d = run.to_dict()
        self.assertIsNone(d["electrical_features"])
        self.assertIsNone(d["transformer_loading"])
        self.assertIsNone(d["anomaly_assessment"])
        self.assertIsNone(d["decision_intelligence"])
        self.assertIsNone(d["thermal_state"]["timestamp"])
        self.assertIsNone(d["thermal_state"]["forward_interval_result"])
        self.assertIsNone(d["phase_imbalance"]["timestamp"])
        self.assertIsNone(d["phase_imbalance"]["derating_assessment"])
        json.dumps(d, allow_nan=False)

    def test_serialization_rejects_unsupported_types_non_str_keys_and_cycles(self):
        class CustomObject:
            pass

        with self.assertRaises(TypeError):
            _to_json_compatible(CustomObject())

        with self.assertRaises(TypeError):
            _to_json_compatible({1: "non-string-key"})

        with self.assertRaises(TypeError):
            _to_json_compatible({EvidenceClassification.MEASURED: 1})

        plain_out = _to_json_compatible({"ok_key": 42})
        self.assertEqual(plain_out, {"ok_key": 42})
        self.assertIs(type(next(iter(plain_out.keys()))), str)

        cyc_dict = {}
        cyc_dict["self"] = cyc_dict
        with self.assertRaises(ValueError):
            _to_json_compatible(cyc_dict)

        cyc_list = []
        cyc_list.append(cyc_list)
        with self.assertRaises(ValueError):
            _to_json_compatible(cyc_list)

        # Shared non-circular DAG reference MUST succeed without aliasing
        shared = {"k": 1}
        out = _to_json_compatible({"a": shared, "b": shared})
        out["a"]["k"] = 2
        self.assertEqual(out["b"]["k"], 1)

    def test_stage3532_serializes_features_asset_id_and_overload_cycle_lineage(self):
        from scientific.contracts.enums import OverloadSeverity
        from scientific.contracts.results import OverloadCycle

        cycle_populated = OverloadCycle(
            cycle_id="OLC-S3532-001",
            start_time=self.t0,
            end_time=self.t1,
            duration_seconds=3600.0,
            peak_loading_ratio_pu=1.25,
            peak_apparent_power_kva=625.0,
            severity=OverloadSeverity.CONTINUOUS_OVERLOAD,
            continuity_break_detected=False,
            quality=MeasurementQuality.SUSPECT,
            evidence=EvidenceClassification.INFERRED,
        )
        cycle_legacy = OverloadCycle(
            cycle_id="OLC-S3532-002",
            start_time=self.t0,
            end_time=self.t1,
            duration_seconds=3600.0,
            peak_loading_ratio_pu=1.1,
            peak_apparent_power_kva=550.0,
            severity=OverloadSeverity.CONTINUOUS_OVERLOAD,
        )
        run = self._make_run(
            electrical_features=ElectricalFeaturesResult(is_computed=True, asset_id=self.asset_id),
            transformer_loading=TransformerLoadingResult(
                is_computed=True,
                overload_cycles=[cycle_populated, cycle_legacy],
            ),
        )
        d = run.to_dict()
        json.dumps(d, allow_nan=False)

        ef_fields = {f.name for f in fields(ElectricalFeaturesResult)}
        self.assertEqual(set(d["electrical_features"].keys()), ef_fields)
        self.assertEqual(d["electrical_features"]["asset_id"], self.asset_id)

        oc_fields = {f.name for f in fields(OverloadCycle)}
        c0, c1 = d["transformer_loading"]["overload_cycles"]
        self.assertEqual(set(c0.keys()), oc_fields)
        self.assertEqual(c0["quality"], "SUSPECT")
        self.assertEqual(c0["evidence"], "INFERRED")
        self.assertEqual(set(c1.keys()), oc_fields)
        self.assertIsNone(c1["quality"])
        self.assertIsNone(c1["evidence"])

    def test_stage41_scientific_run_result_enforces_strict_utc(self):
        utc_ts = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
        ist = timezone(timedelta(hours=5, minutes=30))
        ist_ts = datetime(2026, 12, 25, 15, 30, 0, tzinfo=ist)
        naive_ts = datetime(2026, 12, 25, 10, 0, 0)
        prov = ProvenanceMetadata(
            pipeline_version="0.2.0-step1",
            execution_timestamp=utc_ts,
            telemetry_digest="0" * 64,
            asset_id=self.asset_id,
        )
        ok = ScientificRunResult(
            run_id="run-utc-ok",
            asset_id=self.asset_id,
            time_window_start=utc_ts,
            time_window_end=utc_ts,
            pipeline_version="0.2.0-step1",
            provenance=prov,
            validation_summary=ValidationSummary(0, 0, 0, 0, 0, 0),
        )
        self.assertEqual(ok.time_window_start, utc_ts)
        for bad_start, bad_end in (
            (naive_ts, utc_ts),
            (utc_ts, naive_ts),
            (ist_ts, utc_ts),
            (utc_ts, ist_ts),
            ("2026-12-25T10:00:00Z", utc_ts),
            (utc_ts, None),
        ):
            with self.assertRaises(ValueError, msg=f"start={bad_start!r}, end={bad_end!r}"):
                ScientificRunResult(
                    run_id="run-utc-bad",
                    asset_id=self.asset_id,
                    time_window_start=bad_start,  # type: ignore[arg-type]
                    time_window_end=bad_end,  # type: ignore[arg-type]
                    pipeline_version="0.2.0-step1",
                    provenance=prov,
                    validation_summary=ValidationSummary(0, 0, 0, 0, 0, 0),
                )


if __name__ == "__main__":
    unittest.main()
