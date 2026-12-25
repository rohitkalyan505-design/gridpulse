"""
GridPulse — Phase 2 Step 5 Thermal Analysis & Insulation Degradation Tests
Comprehensive Unit and Regression Test Suite for IEEE/IEC Thermal Modeling.

Covers all 9 mandated test groups:
1. Standards and Configuration (IEEE vs IEC preference, no defaults, independent rates)
2. Thermal Model Equations (IEEE K^(2y) vs IEC K^y, exponent range validation)
3. Initial State Behavior (Quarantine on missing state, no zero/rated rise assumptions)
4. Continuity Break Recovery (Telemetry gaps, independent sensor recovery, no speculative bridging)
5. Forward-Interval Integration (Sample k governs [t_k, t_{k+1}), final sample 0 duration, cumulative completeness)
6. Evidence Propagation (MEASURED -> CALCULATED vs MODELED -> MODELED)
7. Parameter Provenance & Physical Integrity (Rejection of generic assumptions, anomalous sensor preservation)
8. Numerical Safety (Absolute zero guard, float overflow, reference temperature fidelity)
9. Regression Baseline (Zero regressions on previous steps)
"""

from datetime import datetime, timedelta, timezone
import math
import unittest
import uuid

from scientific.contracts.enums import (
    AgingStandardPreference,
    EvidenceClassification,
    InsulationSystemType,
    IssueSeverity,
    LoadingState,
    MeasurementQuality,
    ParameterSourceClass,
    ThermalModelStandard,
)
from scientific.contracts.issues import (
    ERR_INVALID_EXPONENT_RANGE,
    ERR_INVALID_PARAMETER_VALUE,
    ERR_UNESTABLISHED_INITIAL_THERMAL_STATE,
    ERR_UNSAFE_ARRHENIUS_EVALUATION,
    ERR_UNSPECIFIED_AGING_STANDARD,
    ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD,
    ERR_UNVALIDATED_THERMAL_PARAMETERS,
    ProcessingIssue,
    WARN_ANOMALOUS_MEASURED_GRADIENT,
    WARN_INCOMPLETE_INTEGRATION_WINDOW,
    WARN_NON_MONOTONIC_TIMESTAMPS,
    WARN_TELEMETRY_GAP,
    WARN_UNCONFIGURED_REFERENCE_LIFE,
)
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import (
    ThermalIntervalResult,
    ThermalStateResult,
    TransformerLoadingResult,
)
from scientific.thermal.contracts import (
    ProvenancedParameter,
    ThermalAnalysisInput,
    ThermalModelParameters,
    validate_continuity_tolerance_seconds,
)
from scientific.thermal.engine import (
    ERR_INVALID_ASSET_ID,
    ERR_INVALID_CONTINUITY_TOLERANCE,
    ERR_THERMAL_NUMERICAL_OVERFLOW,
    ThermalCalculationEngine,
    WARN_THERMAL_SERIES_LENGTH_MISMATCH,
)
from scientific.thermal.solver import (
    calculate_iec_relative_ageing_rate,
    calculate_iec_ultimate_hot_spot_rise,
    calculate_iec_ultimate_top_oil_rise,
    calculate_ieee_aging_acceleration_factor,
    calculate_ieee_ultimate_hot_spot_rise,
    calculate_ieee_ultimate_top_oil_rise,
    solve_exponential_recurrence,
)


def make_provenanced_param(
    name: str,
    val: float,
    unit: str,
    source: ParameterSourceClass = ParameterSourceClass.FACTORY_TEST,
    verified: bool = True,
    asset_id: str = "TX-TEST-01",
) -> ProvenancedParameter:
    return ProvenancedParameter(
        parameter_name=name,
        value=val,
        unit=unit,
        source_class=source,
        reference_document="FAT-Report-2024-001.pdf",
        is_verified=verified,
        applicable_asset_id=asset_id,
    )


def make_valid_ieee_params(asset_id: str = "TX-TEST-01") -> ThermalModelParameters:
    return ThermalModelParameters(
        rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id=asset_id),
        rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id=asset_id),
        loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id=asset_id),
        oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, "", asset_id=asset_id),
        winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, "", asset_id=asset_id),
        time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id=asset_id),
        time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id=asset_id),
        reference_life_hours=make_provenanced_param("reference_life_hours", 180000.0, "h", asset_id=asset_id),
    )


def make_valid_iec_params(asset_id: str = "TX-TEST-01") -> ThermalModelParameters:
    return ThermalModelParameters(
        rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id=asset_id),
        rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id=asset_id),
        loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id=asset_id),
        oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, "", asset_id=asset_id),
        winding_exponent_y=make_provenanced_param("winding_exponent_y", 1.3, "", asset_id=asset_id),
        time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id=asset_id),
        time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id=asset_id),
        reference_life_hours=make_provenanced_param("reference_life_hours", 150000.0, "h", asset_id=asset_id),
    )


def make_loading_record(
    loading_pu: float,
    ts: datetime,
) -> TransformerLoadingResult:
    return TransformerLoadingResult(
        is_computed=True,
        loading_ratio_pu=Measurement(
            value=loading_pu,
            unit="pu",
            evidence=EvidenceClassification.CALCULATED,
            quality=MeasurementQuality.GOOD,
            timestamp=ts,
        ),
        peak_loading_timestamp=ts,
    )


class TestGroup1StandardsAndConfiguration(unittest.TestCase):
    """Group 1: Explicit standard selection, refusal on missing/invalid, independent rates."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.loading = [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]

    def test_ieee_preference_integrates_faa(self):
        """Valid AgingStandardPreference.IEEE integrates F_AA across intervals."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0],
            measured_top_oil_series=[85.0, 85.0],
            ambient_temperature_series=[30.0, 30.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 2)
        # At 110°C thermally upgraded, F_AA = 1.0. Duration = 1.0 h.
        # Interval loss of life for interval 0 should be 1.0 * 1.0 = 1.0 h.
        self.assertIsNotNone(res[0].forward_interval_result)
        self.assertIsNotNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertAlmostEqual(res[0].forward_interval_result.equivalent_aging_hours.value, 1.0, places=4)
        # Cumulative should be 1.0 h
        self.assertIsNotNone(res[0].cumulative_aging_hours)
        self.assertAlmostEqual(res[0].cumulative_aging_hours.value, 1.0, places=4)
        # Provenance records IEEE
        self.assertEqual(res[0].aging_standard, AgingStandardPreference.IEEE)

    def test_iec_preference_integrates_v(self):
        """Valid AgingStandardPreference.IEC integrates V across intervals."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_iec_params("TX-01"),
            insulation_system=InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEC,
            aging_standard=AgingStandardPreference.IEC,
            measured_hot_spot_series=[104.0, 104.0],  # V = 2^((104-98)/6) = 2.0
            measured_top_oil_series=[85.0, 85.0],
            ambient_temperature_series=[30.0, 30.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 2)
        # V = 2.0. Duration = 1.0 h. L_OL = 2.0 h.
        self.assertIsNotNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertAlmostEqual(res[0].forward_interval_result.equivalent_aging_hours.value, 2.0, places=4)
        self.assertEqual(res[0].aging_standard, AgingStandardPreference.IEC)

    def test_missing_aging_standard_blocks_integration_without_fallback(self):
        """Missing aging_standard emits ERR_UNSPECIFIED_AGING_STANDARD, returns UNKNOWN L_OL, and no silent fallback."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=None,  # Missing!
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == ERR_UNSPECIFIED_AGING_STANDARD for i in issues))
        # Equivalent aging hours must be None (UNKNOWN)
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertFalse(res[0].is_integration_complete)

    def test_invalid_aging_standard_blocks_integration(self):
        """Invalid aging_standard preference emits ERR_UNSPECIFIED_AGING_STANDARD."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard="CUSTOM_INVALID",  # Invalid!
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == ERR_UNSPECIFIED_AGING_STANDARD for i in issues))
        self.assertIsNone(res[0].cumulative_aging_hours)

    def test_independent_faa_and_v_calculated_when_integration_blocked(self):
        """F_AA and V are independently calculated even when aging_standard is None."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=None,
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        # Both rates are calculated from valid measured hot spot!
        self.assertIsNotNone(res[0].aging_acceleration_factor_faa)
        self.assertIsNotNone(res[0].relative_ageing_rate_v)
        self.assertAlmostEqual(res[0].aging_acceleration_factor_faa.value, 1.0, places=4)
        self.assertAlmostEqual(res[0].relative_ageing_rate_v.value, 1.0, places=4)
        # But loss-of-life remains UNKNOWN
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)

    def test_missing_thermal_model_standard_blocks_modeled_calculations(self):
        """Missing thermal_model_standard emits ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=None,  # Missing!
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD for i in issues))


class TestGroup2ThermalModelEquations(unittest.TestCase):
    """Group 2: IEEE K^(2y) vs IEC K^y reconciliation and exponent validation."""

    def test_ieee_vs_iec_analytical_divergence(self):
        """Independent reference calculation proving IEEE K^(2y) differs from IEC K^y."""
        k = 1.2
        r = 5.0
        x = 0.8
        rated_oil = 55.0
        rated_hs = 25.0

        # IEEE: y_ieee = 0.8 -> exponent = 2 * 0.8 = 1.6
        # 1.2^1.6 = 1.338721; 25.0 * 1.338721 = 33.4680 K
        ieee_oil = calculate_ieee_ultimate_top_oil_rise(k, rated_oil, r, x)
        ieee_hs = calculate_ieee_ultimate_hot_spot_rise(k, rated_hs, 0.8)
        self.assertAlmostEqual(ieee_hs, 25.0 * (1.2 ** 1.6), places=4)
        self.assertAlmostEqual(ieee_hs, 33.468, places=3)

        # IEC: y_iec = 1.3 -> exponent = 1.3
        # 1.2^1.3 = 1.267468; 25.0 * 1.267468 = 31.6867 K
        iec_oil = calculate_iec_ultimate_top_oil_rise(k, rated_oil, r, x)
        iec_hs = calculate_iec_ultimate_hot_spot_rise(k, rated_hs, 1.3)
        self.assertAlmostEqual(iec_hs, 25.0 * (1.2 ** 1.3), places=4)
        self.assertAlmostEqual(iec_hs, 31.6867, places=3)

        # Oil rises are identical formulations, hot spot rises differ substantially
        self.assertAlmostEqual(ieee_oil, iec_oil, places=5)
        self.assertNotEqual(round(ieee_hs, 2), round(iec_hs, 2))

    def test_cross_standard_exponent_validation(self):
        """Winding exponent y=1.3 is rejected under IEEE (range [0.5, 1.2]) and admitted under IEC."""
        params_ieee_invalid = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K"),
            rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, ""),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, ""),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 1.3, ""),  # IEC exponent given to IEEE!
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h"),
        )
        issues = params_ieee_invalid.validate_for_high_consequence(ThermalModelStandard.IEEE)
        self.assertTrue(any(i.code == ERR_INVALID_EXPONENT_RANGE for i in issues))

        # Under IEC, y=1.3 is completely valid
        issues_iec = params_ieee_invalid.validate_for_high_consequence(ThermalModelStandard.IEC)
        self.assertFalse(any(i.code == ERR_INVALID_EXPONENT_RANGE for i in issues_iec))

    def test_exponential_recurrence_exactness(self):
        """Analytical exponential recurrence matches exact ODE solution."""
        prior = 20.0
        ultimate = 50.0
        tau = 3.0
        dt = 1.5
        # Expected: 20 * exp(-0.5) + 50 * (1 - exp(-0.5))
        # exp(-0.5) = 0.60653066
        # 20 * 0.60653066 + 50 * 0.39346934 = 12.1306 + 19.6735 = 31.8041 K
        sol = solve_exponential_recurrence(prior, ultimate, dt, tau)
        expected = 20.0 * math.exp(-0.5) + 50.0 * (1.0 - math.exp(-0.5))
        self.assertAlmostEqual(sol, expected, places=5)
        self.assertAlmostEqual(sol, 31.8041, places=3)


class TestGroup3InitialStates(unittest.TestCase):
    """Group 3: No zero-rise or steady-state assumptions, quarantine on missing state."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.loading = [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]

    def test_no_sensors_and_no_prior_quarantines_initial_state(self):
        """Telemetry starting with no sensors and no prior state emits ERR_UNESTABLISHED_INITIAL_THERMAL_STATE."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            # No sensors!
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertIsNone(res[0].top_oil_temp_c)

    def test_top_oil_and_ambient_sensors_do_not_establish_hot_spot(self):
        """Top-oil and ambient sensors establish oil rise but hot spot remains UNKNOWN without sensor/prior."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            measured_top_oil_series=[75.0, 75.0],
            # No hot-spot sensor!
        )
        res, issues = self.engine.analyze_batch(inp)
        # Oil is established
        self.assertIsNotNone(res[0].top_oil_temp_c)
        self.assertEqual(res[0].top_oil_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertAlmostEqual(res[0].top_oil_rise_k.value, 45.0, places=2)
        # Hot-spot rise is NOT assumed to be zero or steady-state!
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))

    def test_direct_hot_spot_sensor_supports_independent_rates(self):
        """Direct hot-spot sensor supports aging calculation even when oil/ambient are missing."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0],
            # Ambient and top-oil missing!
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertIsNotNone(res[0].hot_spot_temp_c)
        self.assertEqual(res[0].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertIsNotNone(res[0].aging_acceleration_factor_faa)
        self.assertEqual(res[0].aging_acceleration_factor_faa.evidence, EvidenceClassification.CALCULATED)
        self.assertIsNone(res[0].top_oil_temp_c)


class TestGroup4ContinuityRecovery(unittest.TestCase):
    """Group 4: Telemetry gaps sever state, independent sensor recovery."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.t2 = self.t1 + timedelta(hours=5)  # 5-hour gap > 900s tolerance!
        self.t3 = self.t2 + timedelta(hours=1)
        self.loading = [
            make_loading_record(1.0, self.t0),
            make_loading_record(1.0, self.t1),
            make_loading_record(1.0, self.t2),
            make_loading_record(1.0, self.t3),
        ]

    def test_gap_severs_state_and_emits_warning(self):
        """Gap exceeding tolerance severs state and emits WARN_TELEMETRY_GAP."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0, 110.0, 110.0],
            continuity_tolerance_seconds=900.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == WARN_TELEMETRY_GAP for i in issues))
        self.assertTrue(res[1].forward_interval_result.is_continuity_break)
        # Gap interval cannot contribute to loss of life
        self.assertIsNone(res[1].forward_interval_result.equivalent_aging_hours)
        # Full window cumulative is UNKNOWN because of the gap
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertTrue(any(i.code == WARN_INCOMPLETE_INTEGRATION_WINDOW for i in issues))

    def test_post_gap_recovery_hot_spot_only(self):
        """Hot-spot sensor available post-gap recovers hot spot as MEASURED without inventing oil."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0, 110.0, 110.0],
            measured_top_oil_series=[85.0, 85.0, None, None],  # Oil lost post-gap
            continuity_tolerance_seconds=900.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        # At sample 2 (post-gap), hot spot is MEASURED, top oil is UNKNOWN
        self.assertIsNotNone(res[2].hot_spot_temp_c)
        self.assertEqual(res[2].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertIsNone(res[2].top_oil_temp_c)


class TestGroup5ForwardIntervalIntegration(unittest.TestCase):
    """Group 5: Sample k governs [t_k, t_{k+1}), final sample duration=0, cumulative completeness."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=0.5)  # 30 min
        self.t2 = self.t1 + timedelta(hours=1.5)  # 90 min
        self.loading = [
            make_loading_record(1.0, self.t0),
            make_loading_record(1.0, self.t1),
            make_loading_record(1.0, self.t2),
        ]

    def test_forward_interval_durations_and_final_sample_zero(self):
        """Sample k governs [t_k, t_{k+1}); final sample has 0.0 duration."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0, 110.0],  # F_AA = 1.0 everywhere
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 3)

        # Interval 0: [t0, t1) -> duration 0.5 h, L_OL = 1.0 * 0.5 = 0.5 h
        self.assertAlmostEqual(res[0].forward_interval_result.duration_hours, 0.5, places=4)
        self.assertAlmostEqual(res[0].forward_interval_result.equivalent_aging_hours.value, 0.5, places=4)

        # Interval 1: [t1, t2) -> duration 1.5 h, L_OL = 1.0 * 1.5 = 1.5 h
        self.assertAlmostEqual(res[1].forward_interval_result.duration_hours, 1.5, places=4)
        self.assertAlmostEqual(res[1].forward_interval_result.equivalent_aging_hours.value, 1.5, places=4)

        # Interval 2: final sample -> duration 0.0 h, L_OL = 0.0 h
        self.assertAlmostEqual(res[2].forward_interval_result.duration_hours, 0.0, places=4)
        self.assertAlmostEqual(res[2].forward_interval_result.equivalent_aging_hours.value, 0.0, places=4)

        # Cumulative total = 0.5 + 1.5 + 0.0 = 2.0 h
        self.assertAlmostEqual(res[0].cumulative_aging_hours.value, 2.0, places=4)

        # Percent loss of life with 180,000 h reference: (2.0 / 180,000) * 100% = 0.001111%
        expected_pct = (2.0 / 180000.0) * 100.0
        self.assertIsNotNone(res[0].loss_of_life_percent)
        self.assertAlmostEqual(res[0].loss_of_life_percent.value, expected_pct, places=6)


class TestGroup6EvidencePropagation(unittest.TestCase):
    """Group 6: MEASURED hot spot -> CALCULATED aging/lol vs MODELED -> MODELED."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.loading = [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]

    def test_measured_hot_spot_yields_calculated_aging_and_lol(self):
        """Direct fiber sensor hot spot yields CALCULATED aging rate and CALCULATED loss of life."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(res[0].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(res[0].aging_acceleration_factor_faa.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(res[0].forward_interval_result.equivalent_aging_hours.evidence, EvidenceClassification.CALCULATED)
        self.assertEqual(res[0].cumulative_aging_hours.evidence, EvidenceClassification.CALCULATED)

    def test_modeled_hot_spot_yields_modeled_aging_and_lol(self):
        """Modeled hot spot yields MODELED aging rate and MODELED loss of life."""
        prior = ThermalStateResult(
            is_computed=True,
            top_oil_rise_k=Measurement(55.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
            hot_spot_rise_k=Measurement(25.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
            timestamp=self.t0 - timedelta(minutes=5),
            asset_id="TX-01",
        )
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            initial_prior_thermal_state=prior,
            continuity_tolerance_seconds=7200.0,
            # No direct sensors! Hot spot is MODELED.
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(res[0].hot_spot_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertEqual(res[0].aging_acceleration_factor_faa.evidence, EvidenceClassification.MODELED)
        self.assertEqual(res[0].forward_interval_result.equivalent_aging_hours.evidence, EvidenceClassification.MODELED)
        self.assertEqual(res[0].cumulative_aging_hours.evidence, EvidenceClassification.MODELED)


class TestGroup7ParameterProvenanceAndAnomalies(unittest.TestCase):
    """Group 7: Parameter provenance checks, sensor inversion preservation, missing ambient."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.loading = [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]

    def test_engineering_assumptions_rejected_for_high_consequence(self):
        """Parameters with source ENGINEERING_ASSUMPTION emit ERR_UNVALIDATED_THERMAL_PARAMETERS."""
        params_with_assumption = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", ParameterSourceClass.ENGINEERING_ASSUMPTION),
            rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, ""),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, ""),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, ""),
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h"),
        )
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=params_with_assumption,
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == ERR_UNVALIDATED_THERMAL_PARAMETERS for i in issues))

    def test_sensor_inversion_preserved_with_warning(self):
        """When measured hot spot < top oil, preserve raw value and emit WARN_ANOMALOUS_MEASURED_GRADIENT."""
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_top_oil_series=[85.0, 85.0],
            measured_hot_spot_series=[80.0, 80.0],  # Inverted! 80 < 85
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == WARN_ANOMALOUS_MEASURED_GRADIENT for i in issues))
        # Raw value 80.0 preserved without clamping
        self.assertEqual(res[0].hot_spot_temp_c.value, 80.0)
        self.assertEqual(res[0].hot_spot_rise_k.value, -5.0)

    def test_no_universal_180k_life_fallback(self):
        """Without validated reference_life_hours, loss_of_life_percent is UNKNOWN; no 180k fallback."""
        params_no_ref_life = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K"),
            rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, ""),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, ""),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, ""),
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h"),
            reference_life_hours=None,  # Not configured!
        )
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=self.loading,
            thermal_parameters=params_no_ref_life,
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertIsNotNone(res[0].cumulative_aging_hours)
        self.assertIsNone(res[0].loss_of_life_percent)
        self.assertTrue(any(i.code == WARN_UNCONFIGURED_REFERENCE_LIFE for i in issues))


class TestGroup8NumericalSafety(unittest.TestCase):
    """Group 8: Absolute zero guard, float overflow protection, reference temperatures."""

    def test_absolute_zero_violation(self):
        """Hot spot <= -273.15 C emits ERR_UNSAFE_ARRHENIUS_EVALUATION."""
        f_aa, issue, ref_t = calculate_ieee_aging_acceleration_factor(
            -274.0,
            InsulationSystemType.THERMALLY_UPGRADED_PAPER,
        )
        self.assertIsNone(f_aa)
        self.assertIsNotNone(issue)
        self.assertEqual(issue.code, ERR_UNSAFE_ARRHENIUS_EVALUATION)

    def test_overflow_protection_extreme_temperature(self):
        """Extreme temperature causing numerical overflow safely returns None with issue."""
        # IEC relative aging rate at 7000 C: 2^((7000-98)/6) = 2^1150 overflows IEEE 754 float
        v, issue, _ = calculate_iec_relative_ageing_rate(
            7000.0,
            InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
        )
        self.assertIsNone(v)
        self.assertIsNotNone(issue)
        self.assertEqual(issue.code, ERR_UNSAFE_ARRHENIUS_EVALUATION)

        # Non-finite IEEE temperature (inf / nan)
        f_aa_inf, issue_inf, _ = calculate_ieee_aging_acceleration_factor(
            float('inf'),
            InsulationSystemType.THERMALLY_UPGRADED_PAPER,
        )
        self.assertIsNone(f_aa_inf)
        self.assertIsNotNone(issue_inf)
        self.assertEqual(issue_inf.code, ERR_UNSAFE_ARRHENIUS_EVALUATION)

    def test_reference_temperature_fidelity(self):
        """Aging factors evaluate to exactly 1.0 at standard reference temperatures."""
        # IEEE Upgraded at 110 C -> 1.0
        f_aa_up, _, _ = calculate_ieee_aging_acceleration_factor(110.0, InsulationSystemType.THERMALLY_UPGRADED_PAPER)
        self.assertAlmostEqual(f_aa_up, 1.0, places=6)

        # IEEE Non-upgraded at 95 C -> 1.0
        f_aa_non, _, _ = calculate_ieee_aging_acceleration_factor(95.0, InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER)
        self.assertAlmostEqual(f_aa_non, 1.0, places=6)

        # IEC Upgraded at 110 C -> 1.0
        v_up, _, _ = calculate_iec_relative_ageing_rate(110.0, InsulationSystemType.THERMALLY_UPGRADED_PAPER)
        self.assertAlmostEqual(v_up, 1.0, places=6)

        # IEC Non-upgraded at 98 C -> 1.0
        v_non, _, _ = calculate_iec_relative_ageing_rate(98.0, InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER)
        self.assertAlmostEqual(v_non, 1.0, places=6)


class TestGroup10TargetedAuditRegression(unittest.TestCase):
    """Group 10: Targeted audit regressions for F-01 (timestamp precedence) and F-02 (chronology integrity)."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)

    def test_loading_result_with_only_loading_ratio_timestamp(self):
        """F-01 Regression: TransformerLoadingResult with only loading_ratio_pu.timestamp preserves deterministic timestamp."""
        lr0 = TransformerLoadingResult(
            is_computed=True,
            loading_ratio_pu=Measurement(
                value=1.0,
                unit="pu",
                evidence=EvidenceClassification.CALCULATED,
                quality=MeasurementQuality.GOOD,
                timestamp=self.t0,
            ),
            peak_loading_timestamp=None,  # Not provided!
            calculation_provenance={},    # No provenance timestamp!
        )
        lr1 = TransformerLoadingResult(
            is_computed=True,
            loading_ratio_pu=Measurement(
                value=1.0,
                unit="pu",
                evidence=EvidenceClassification.CALCULATED,
                quality=MeasurementQuality.GOOD,
                timestamp=self.t1,
            ),
            peak_loading_timestamp=None,  # Not provided!
            calculation_provenance={},    # No provenance timestamp!
        )

        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=[lr0, lr1],
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 2)
        # Must strictly use loading_ratio_pu.timestamp (t0 and t1), not datetime.now()!
        self.assertEqual(res[0].timestamp, self.t0)
        self.assertEqual(res[1].timestamp, self.t1)
        self.assertAlmostEqual(res[0].forward_interval_result.duration_hours, 1.0, places=4)
        self.assertAlmostEqual(res[0].forward_interval_result.equivalent_aging_hours.value, 1.0, places=4)
        self.assertAlmostEqual(res[0].cumulative_aging_hours.value, 1.0, places=4)
        self.assertTrue(res[0].is_integration_complete)

    def test_duplicate_timestamps_mark_interval_unknown_and_prevent_cumulative_completeness(self):
        """F-02 Regression: Duplicate timestamps mark interval unknown and cumulative window incomplete."""
        # [t0, t0, t0 + 1h]: duplicate between sample 0 and sample 1
        records = [
            make_loading_record(1.0, self.t0),
            make_loading_record(1.0, self.t0),  # Duplicate timestamp!
            make_loading_record(1.0, self.t1),
        ]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=records,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 3)

        # Issues must contain WARN_NON_MONOTONIC_TIMESTAMPS and WARN_INCOMPLETE_INTEGRATION_WINDOW
        self.assertTrue(any(i.code == WARN_NON_MONOTONIC_TIMESTAMPS for i in issues))
        self.assertTrue(any(i.code == WARN_INCOMPLETE_INTEGRATION_WINDOW for i in issues))

        # Interval 0 [t0, t0): duplicate duration 0.0, marked as continuity break, equivalent aging UNKNOWN (None)
        self.assertEqual(res[0].forward_interval_result.duration_hours, 0.0)
        self.assertTrue(res[0].forward_interval_result.is_continuity_break)
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)

        # Cumulative window must be UNKNOWN and incomplete
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertIsNone(res[0].loss_of_life_percent)
        self.assertFalse(res[0].is_integration_complete)

    def test_out_of_order_timestamps_mark_interval_unknown_and_prevent_cumulative_completeness(self):
        """F-02 Regression: Out-of-order timestamps mark interval unknown and cumulative window incomplete."""
        # [t0, t0 + 2h, t0 + 1h]: sample 2 precedes sample 1!
        t2_out_of_order = self.t0 + timedelta(hours=2)
        records = [
            make_loading_record(1.0, self.t0),
            make_loading_record(1.0, t2_out_of_order),
            make_loading_record(1.0, self.t1),  # Earlier than preceding sample!
        ]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=records,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 3)

        self.assertTrue(any(i.code == WARN_NON_MONOTONIC_TIMESTAMPS for i in issues))
        self.assertTrue(any(i.code == WARN_INCOMPLETE_INTEGRATION_WINDOW for i in issues))

        # Interval 1 [t2, t1) has time reversal: duration clamped to 0.0, marked break, equivalent aging UNKNOWN
        self.assertEqual(res[1].forward_interval_result.duration_hours, 0.0)
        self.assertTrue(res[1].forward_interval_result.is_continuity_break)
        self.assertIsNone(res[1].forward_interval_result.equivalent_aging_hours)

        # Cumulative window must be UNKNOWN and incomplete
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertIsNone(res[0].loss_of_life_percent)
        self.assertFalse(res[0].is_integration_complete)

    def test_valid_prior_intervals_preserved_for_audit_while_cumulative_remains_unknown(self):
        """F-02 Regression: Valid intervals before a chronology break are preserved for audit, but cumulative is UNKNOWN."""
        t2 = self.t1 + timedelta(hours=1)
        # [t0, t1, t1, t2]: interval 0 is valid [t0, t1), interval 1 is duplicate [t1, t1), interval 2 is valid [t1, t2)
        records = [
            make_loading_record(1.0, self.t0),
            make_loading_record(1.0, self.t1),
            make_loading_record(1.0, self.t1),  # Duplicate
            make_loading_record(1.0, t2),
        ]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=records,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            measured_hot_spot_series=[110.0, 110.0, 110.0, 110.0],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(len(res), 4)

        # Interval 0 [t0, t1): 1.0 h duration, valid 1.0 h equivalent aging preserved
        self.assertIsNotNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertAlmostEqual(res[0].forward_interval_result.equivalent_aging_hours.value, 1.0, places=4)
        self.assertFalse(res[0].forward_interval_result.is_continuity_break)

        # Interval 1 [t1, t1): duplicate, equivalent aging UNKNOWN
        self.assertIsNone(res[1].forward_interval_result.equivalent_aging_hours)
        self.assertTrue(res[1].forward_interval_result.is_continuity_break)

        # Cumulative across batch must be UNKNOWN due to chronological flaw
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertFalse(res[0].is_integration_complete)


class TestStage2ThermalHardening(unittest.TestCase):
    """Stage 2 regression tests for S-01 (missing loading != 0) and S-07 (asset/domain/gap validation)."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.t2 = self.t1 + timedelta(hours=1)
        self.t3 = self.t2 + timedelta(hours=1)

    def test_s01_missing_loading_after_valid_observation_halts_propagation(self):
        lrs = [
            make_loading_record(1.0, self.t0),
            TransformerLoadingResult(
                is_computed=True,
                loading_ratio_pu=Measurement.create_missing("pu", self.t1),
                peak_loading_timestamp=self.t1,
            ),
            make_loading_record(1.0, self.t2),
        ]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0, 30.0],
            measured_top_oil_series=[85.0, None, None],
            measured_hot_spot_series=[110.0, None, None],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))
        # Step 1 has missing load -> cannot propagate to Step 2
        self.assertTrue(res[1].is_continuity_break)
        self.assertIsNone(res[1].forward_interval_result.equivalent_aging_hours)
        self.assertIsNone(res[2].hot_spot_temp_c)
        self.assertTrue(res[2].is_thermal_quarantined)
        self.assertFalse(res[0].is_integration_complete)

    def test_s01_explicit_zero_load_accepted_and_distinct_from_missing(self):
        lrs = [make_loading_record(0.0, self.t0), make_loading_record(0.0, self.t1)]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            measured_top_oil_series=[55.0, None],
            measured_hot_spot_series=[60.0, None],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertFalse(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))
        self.assertIsNotNone(res[1].hot_spot_temp_c)
        self.assertEqual(res[1].hot_spot_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertTrue(res[0].is_integration_complete)

    def test_s01_recovery_after_missing_loading_when_sensors_resume(self):
        lrs = [
            TransformerLoadingResult(
                is_computed=True,
                loading_ratio_pu=Measurement.create_missing("pu", self.t0),
                peak_loading_timestamp=self.t0,
            ),
            make_loading_record(1.0, self.t1),
            make_loading_record(1.0, self.t2),
        ]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0, 30.0],
            measured_top_oil_series=[None, 85.0, None],
            measured_hot_spot_series=[None, 110.0, None],
            continuity_tolerance_seconds=7200.0,
        )
        res, _ = self.engine.analyze_batch(inp)
        self.assertTrue(res[0].is_thermal_quarantined)
        # Step 1 recovers from direct sensors; Step 2 propagates cleanly
        self.assertEqual(res[1].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertIsNotNone(res[2].hot_spot_temp_c)
        self.assertEqual(res[2].hot_spot_temp_c.evidence, EvidenceClassification.MODELED)

    def test_s07_mismatched_and_missing_asset_id_rejected(self):
        lrs = [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]
        inp_wrong = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params("TX-OTHER"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            measured_top_oil_series=[85.0, None],
            measured_hot_spot_series=[110.0, None],
            continuity_tolerance_seconds=7200.0,
        )
        res_w, issues_w = self.engine.analyze_batch(inp_wrong)
        self.assertTrue(any(i.code == "ERR_ASSET_ID_MISMATCH" for i in issues_w))
        self.assertIsNone(res_w[1].hot_spot_temp_c)

        inp_missing = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params(""),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            continuity_tolerance_seconds=7200.0,
        )
        _, issues_m = self.engine.analyze_batch(inp_missing)
        self.assertTrue(any(i.code == "ERR_ASSET_ID_MISMATCH" for i in issues_m))

    def test_s07_non_finite_and_invalid_domain_parameters_rejected(self):
        for bad_val in (float("nan"), float("inf"), float("-inf")):
            params = ThermalModelParameters(
                rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", bad_val, "K", asset_id="TX-01"),
                rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
                loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
                oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, "", asset_id="TX-01"),
                winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, "", asset_id="TX-01"),
                time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
                time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
            )
            issues = params.validate_for_high_consequence(ThermalModelStandard.IEEE, expected_asset_id="TX-01")
            self.assertTrue(any(i.code == ERR_INVALID_PARAMETER_VALUE for i in issues))

        # Deferred oil_exponent_x domain bound (Option A): positive finite values are accepted;
        # tau_w >= tau_o physical constraint remains enforced.
        for accepted_x in (1.3, 5.0):
            params_x = ThermalModelParameters(
                rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
                rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
                loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
                oil_exponent_x=make_provenanced_param("oil_exponent_x", accepted_x, "", asset_id="TX-01"),
                winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, "", asset_id="TX-01"),
                time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
                time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
            )
            x_issues = params_x.validate_for_high_consequence(ThermalModelStandard.IEEE, expected_asset_id="TX-01")
            self.assertFalse(any(i.field_name == "oil_exponent_x" for i in x_issues))

        for bad_x in (0.0, -0.8, float("nan"), float("inf"), float("-inf"), True):
            params_bad_x = ThermalModelParameters(
                rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
                rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
                loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
                oil_exponent_x=make_provenanced_param("oil_exponent_x", bad_x, "", asset_id="TX-01"),
                winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, "", asset_id="TX-01"),
                time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
                time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
            )
            bad_x_issues = params_bad_x.validate_for_high_consequence(ThermalModelStandard.IEEE, expected_asset_id="TX-01")
            self.assertTrue(
                any(i.code == ERR_INVALID_PARAMETER_VALUE and i.field_name == "oil_exponent_x" for i in bad_x_issues),
                f"Expected ERR_INVALID_PARAMETER_VALUE for oil_exponent_x={bad_x!r}",
            )

        # tau_w >= tau_o physical constraint remains enforced
        params_dom = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
            rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, "", asset_id="TX-01"),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, "", asset_id="TX-01"),
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 0.5, "h", asset_id="TX-01"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 1.0, "h", asset_id="TX-01"),
        )
        dom_issues = params_dom.validate_for_high_consequence(ThermalModelStandard.IEEE, expected_asset_id="TX-01")
        codes = {i.code for i in dom_issues}
        self.assertIn(ERR_INVALID_PARAMETER_VALUE, codes)

    def test_s07_invalid_loading_quality_halts_and_post_gap_emits_error(self):
        t_gap = self.t1 + timedelta(hours=5)
        lrs = [
            TransformerLoadingResult(
                is_computed=True,
                loading_ratio_pu=Measurement(1.0, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.BAD, self.t0),
                peak_loading_timestamp=self.t0,
            ),
            make_loading_record(1.0, self.t1),
            make_loading_record(1.0, t_gap),
            make_loading_record(1.0, t_gap + timedelta(hours=1)),
        ]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0, 30.0, 30.0],
            measured_top_oil_series=[85.0, 85.0, None, None],
            measured_hot_spot_series=[110.0, 110.0, None, None],
            continuity_tolerance_seconds=900.0,
        )
        res, issues = self.engine.analyze_batch(inp)
        self.assertTrue(any(i.code == "ERR_INVALID_LOADING_QUALITY" for i in issues))
        # Post-gap step (index 2) has neither sensor -> must emit ERR_UNESTABLISHED_INITIAL_THERMAL_STATE
        self.assertTrue(res[2].is_thermal_quarantined)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in res[2].issues))


class TestStage2TargetedThermalFixes(unittest.TestCase):
    """Targeted correction pass regression tests for S-07 prior state and S-01 single-sample completeness."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)

    def _run_with_prior(self, prior, loading=None, hs_series=None, oil_series=None, amb_series=None):
        lrs = loading if loading is not None else [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=lrs,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=amb_series if amb_series is not None else [30.0, 30.0],
            measured_top_oil_series=oil_series,
            measured_hot_spot_series=hs_series,
            initial_prior_thermal_state=prior,
            continuity_tolerance_seconds=7200.0,
        )
        return self.engine.analyze_batch(inp)

    def _make_prior(
        self,
        ts=None,
        oil_rise=55.0,
        hs_rise=25.0,
        oil_temp=None,
        hs_temp=None,
        quality=MeasurementQuality.GOOD,
        evidence=EvidenceClassification.MODELED,
    ):
        pts = ts if ts is not None else (self.t0 - timedelta(minutes=5))
        return ThermalStateResult(
            is_computed=True,
            top_oil_temp_c=Measurement(oil_temp, "°C", evidence, quality, pts) if oil_temp is not None else None,
            hot_spot_temp_c=Measurement(hs_temp, "°C", evidence, quality, pts) if hs_temp is not None else None,
            top_oil_rise_k=Measurement(oil_rise, "K", evidence, quality, pts),
            hot_spot_rise_k=Measurement(hs_rise, "K", evidence, quality, pts),
            timestamp=pts,
            asset_id="TX-01",
        )

    def test_prior_nan_top_oil_rise_quarantined_without_crash(self):
        # Bypass Measurement.__post_init__ (which now rejects NaN/Inf under S-09)
        # to verify defense-in-depth inside ThermalCalculationEngine.analyze_batch.
        prior = self._make_prior(oil_rise=0.0)
        object.__setattr__(prior.top_oil_rise_k, "value", float("nan"))
        res, issues = self._run_with_prior(prior)
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))

    def test_prior_infinite_temperature_rejected(self):
        prior = self._make_prior(hs_temp=0.0)
        object.__setattr__(prior.hot_spot_temp_c, "value", float("inf"))
        res, issues = self._run_with_prior(prior)
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))

    def test_prior_bad_finite_rejected(self):
        res, issues = self._run_with_prior(self._make_prior(quality=MeasurementQuality.BAD))
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))

    def test_prior_out_of_range_rejected(self):
        res, issues = self._run_with_prior(self._make_prior(quality=MeasurementQuality.OUT_OF_RANGE))
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))

    def test_prior_unknown_evidence_rejected(self):
        res, issues = self._run_with_prior(self._make_prior(evidence=EvidenceClassification.UNKNOWN))
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in issues))

    def test_prior_future_timestamp_rejected(self):
        future_ts = self.t0 + timedelta(hours=1)
        res, issues = self._run_with_prior(self._make_prior(ts=future_ts))
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertTrue(any(i.code == WARN_NON_MONOTONIC_TIMESTAMPS for i in issues))

    def test_prior_valid_historical_and_suspect_quality_propagated(self):
        res_good, issues_good = self._run_with_prior(self._make_prior())
        self.assertFalse(res_good[0].is_thermal_quarantined)
        self.assertAlmostEqual(res_good[0].hot_spot_temp_c.value, 110.0)
        self.assertEqual(res_good[0].hot_spot_temp_c.quality, MeasurementQuality.GOOD)
        self.assertEqual(res_good[0].hot_spot_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertFalse(any(i.severity == IssueSeverity.CRITICAL for i in issues_good))

        res_sus, _ = self._run_with_prior(self._make_prior(quality=MeasurementQuality.SUSPECT))
        self.assertEqual(res_sus[0].hot_spot_temp_c.quality, MeasurementQuality.SUSPECT)
        self.assertEqual(res_sus[0].cumulative_aging_hours.quality, MeasurementQuality.SUSPECT)

    def test_prior_inferred_evidence_propagated_across_batch(self):
        prior_inf = self._make_prior(evidence=EvidenceClassification.INFERRED)
        t2 = self.t1 + timedelta(hours=1)
        lrs = [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1), make_loading_record(1.0, t2)]
        res, issues = self._run_with_prior(prior_inf, loading=lrs, amb_series=[30.0, 30.0, 30.0])
        self.assertFalse(any(i.severity == IssueSeverity.CRITICAL for i in issues))
        for step in res:
            self.assertEqual(step.top_oil_rise_k.evidence, EvidenceClassification.INFERRED)
            self.assertEqual(step.top_oil_temp_c.evidence, EvidenceClassification.INFERRED)
            self.assertEqual(step.hot_spot_rise_k.evidence, EvidenceClassification.INFERRED)
            self.assertEqual(step.hot_spot_temp_c.evidence, EvidenceClassification.INFERRED)
            self.assertEqual(step.aging_acceleration_factor_faa.evidence, EvidenceClassification.INFERRED)
            self.assertEqual(step.relative_ageing_rate_v.evidence, EvidenceClassification.INFERRED)
            self.assertEqual(step.forward_interval_result.equivalent_aging_hours.evidence, EvidenceClassification.INFERRED)
        self.assertEqual(res[0].cumulative_aging_hours.evidence, EvidenceClassification.INFERRED)
        self.assertEqual(res[0].loss_of_life_percent.evidence, EvidenceClassification.INFERRED)

    def test_s01_single_sample_missing_loading_with_hs_sensor_incomplete(self):
        lr_miss = TransformerLoadingResult(
            is_computed=False,
            loading_ratio_pu=Measurement.create_missing("pu", self.t0),
            peak_loading_timestamp=self.t0,
        )
        res, issues = self._run_with_prior(
            None,
            loading=[lr_miss],
            hs_series=[110.0],
            amb_series=[30.0],
        )
        # Direct measured hot spot is preserved
        self.assertEqual(res[0].hot_spot_temp_c.value, 110.0)
        self.assertEqual(res[0].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        # Derived integration MUST be incomplete and aging output None
        self.assertFalse(res[0].is_integration_complete)
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertTrue(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))
        self.assertTrue(any(i.code == WARN_INCOMPLETE_INTEGRATION_WINDOW for i in issues))

    def test_s01_single_sample_explicit_zero_loading_complete(self):
        res, issues = self._run_with_prior(
            None,
            loading=[make_loading_record(0.0, self.t0)],
            hs_series=[60.0],
            amb_series=[30.0],
        )
        self.assertTrue(res[0].is_integration_complete)
        self.assertIsNotNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertAlmostEqual(res[0].forward_interval_result.equivalent_aging_hours.value, 0.0)
        self.assertFalse(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))

    def test_s01_single_sample_missing_loading_no_sensor_quarantined(self):
        lr_miss = TransformerLoadingResult(
            is_computed=False,
            loading_ratio_pu=Measurement.create_missing("pu", self.t0),
            peak_loading_timestamp=self.t0,
        )
        res, issues = self._run_with_prior(None, loading=[lr_miss], amb_series=[30.0])
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertFalse(res[0].is_integration_complete)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertTrue(any(i.code == "ERR_INSUFFICIENT_TELEMETRY" for i in issues))


class TestStage341ThermalTimestampDeterminism(unittest.TestCase):
    """Regression tests for Stage 3.4.1 (S-12a, N-03, N-05 strict thermal timestamp determinism)."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.t2 = self.t1 + timedelta(hours=1)
        self.naive = datetime(2026, 12, 22, 6, 0, 0)
        self.ist = datetime(2026, 12, 22, 11, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))

    def _run(self, loading, *, amb=None, oil=None, hs=None, prior=None, tol=7200.0):
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=loading,
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=amb,
            measured_top_oil_series=oil,
            measured_hot_spot_series=hs,
            initial_prior_thermal_state=prior,
            continuity_tolerance_seconds=tol,
        )
        return self.engine.analyze_batch(inp)

    def _bypass_ts_loading(self, bad_ts, val=1.0):
        meas = Measurement(val, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t0)
        object.__setattr__(meas, "timestamp", bad_ts)
        return TransformerLoadingResult(is_computed=True, loading_ratio_pu=meas, peak_loading_timestamp=self.t0)

    def test_01_valid_authoritative_loading_timestamp(self):
        res, issues = self._run(
            [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)],
            amb=[30.0, 30.0],
            oil=[85.0, None],
            hs=[110.0, None],
        )
        self.assertEqual(res[0].timestamp, self.t0)
        self.assertEqual(res[1].timestamp, self.t1)
        self.assertTrue(res[0].is_integration_complete)
        self.assertAlmostEqual(res[0].forward_interval_result.duration_hours, 1.0)
        self.assertAlmostEqual(res[0].cumulative_aging_hours.value, 1.0)
        self.assertFalse(any(i.severity == IssueSeverity.CRITICAL for i in issues))

    def test_02_loading_timestamp_wins_over_different_peak_loading_timestamp(self):
        other_peak = self.t0 - timedelta(minutes=30)
        lr0 = TransformerLoadingResult(
            is_computed=True,
            loading_ratio_pu=Measurement(1.0, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t0),
            peak_loading_timestamp=other_peak,
        )
        lr1 = TransformerLoadingResult(
            is_computed=True,
            loading_ratio_pu=Measurement(1.0, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t1),
            peak_loading_timestamp=self.t0,
        )
        res, _ = self._run([lr0, lr1], amb=[30.0, 30.0], oil=[85.0, None], hs=[110.0, None])
        self.assertEqual(res[0].timestamp, self.t0)
        self.assertEqual(res[1].timestamp, self.t1)
        self.assertAlmostEqual(res[0].forward_interval_result.duration_hours, 1.0)
        self.assertTrue(res[0].is_integration_complete)

    def test_03_missing_loading_timestamp_quarantined_despite_valid_peak_timestamp(self):
        lr = TransformerLoadingResult(is_computed=False, loading_ratio_pu=None, peak_loading_timestamp=self.t0)
        res, issues = self._run([lr], amb=[30.0], oil=[85.0], hs=[110.0])
        self.assertIsNone(res[0].timestamp)
        self.assertIsNone(res[0].forward_interval_result)
        self.assertIsNone(res[0].hot_spot_temp_c)
        self.assertFalse(res[0].is_computed)
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertTrue(res[0].is_continuity_break)
        self.assertFalse(res[0].is_integration_complete)
        self.assertIsNone(res[0].cumulative_aging_hours)
        codes = {i.code for i in issues}
        self.assertIn("ERR_MISSING_TIMESTAMP", codes)
        self.assertIn("ERR_INSUFFICIENT_TELEMETRY", codes)

    def test_04_missing_loading_timestamp_quarantined_despite_provenance_timestamps(self):
        lr = TransformerLoadingResult(
            is_computed=False,
            loading_ratio_pu=None,
            peak_loading_timestamp=None,
            calculation_provenance={
                "calculation_timestamp": self.t0.isoformat(),
                "timestamp": self.t0.isoformat(),
            },
        )
        res, issues = self._run([lr], amb=[30.0], hs=[110.0])
        self.assertIsNone(res[0].timestamp)
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertFalse(res[0].is_integration_complete)
        self.assertTrue(any(i.code == "ERR_MISSING_TIMESTAMP" and i.timestamp is None for i in issues))

    def test_05_06_07_08_invalid_sample_timestamps_quarantined_without_exception(self):
        cases = (
            (self.naive, "ERR_TIMEZONE_NAIVE"),
            (self.ist, "ERR_NON_UTC_TIMESTAMP"),
            ("NOT_A_DATE", "ERR_MALFORMED_TIMESTAMP"),
            (self.t0.isoformat(), "ERR_MALFORMED_TIMESTAMP"),
            (12345, "ERR_INVALID_TIMESTAMP_TYPE"),
            (True, "ERR_INVALID_TIMESTAMP_TYPE"),
        )
        for bad_ts, expected_code in cases:
            lr_bad = self._bypass_ts_loading(bad_ts)
            res, issues = self._run([lr_bad], amb=[30.0], oil=[85.0], hs=[110.0])
            self.assertIsNone(res[0].timestamp, msg=f"bad_ts={bad_ts!r}")
            self.assertIsNone(res[0].forward_interval_result, msg=f"bad_ts={bad_ts!r}")
            self.assertTrue(res[0].is_thermal_quarantined, msg=f"bad_ts={bad_ts!r}")
            self.assertFalse(res[0].is_integration_complete, msg=f"bad_ts={bad_ts!r}")
            self.assertIsNone(res[0].cumulative_aging_hours, msg=f"bad_ts={bad_ts!r}")
            self.assertTrue(
                any(i.code == expected_code and i.timestamp is None for i in issues),
                msg=f"bad_ts={bad_ts!r}, got {[i.code for i in issues]}",
            )

    def test_09_prior_state_non_utc_and_invalid_timestamp_rejected(self):
        for bad_ts, expected_code in (
            (self.naive, "ERR_TIMEZONE_NAIVE"),
            (self.ist, "ERR_NON_UTC_TIMESTAMP"),
            ("NOT_A_DATE", "ERR_MALFORMED_TIMESTAMP"),
            (999, "ERR_INVALID_TIMESTAMP_TYPE"),
        ):
            prior = ThermalStateResult(
                is_computed=True,
                timestamp=bad_ts,
                asset_id="TX-01",
                top_oil_rise_k=Measurement(55.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
                hot_spot_rise_k=Measurement(25.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
            )
            res, issues = self._run([make_loading_record(1.0, self.t0)], amb=[30.0], prior=prior)
            self.assertTrue(res[0].is_thermal_quarantined, msg=f"prior bad_ts={bad_ts!r}")
            self.assertIsNone(res[0].hot_spot_temp_c, msg=f"prior bad_ts={bad_ts!r}")
            self.assertTrue(
                any(i.code == expected_code and i.field_name == "initial_prior_thermal_state" for i in issues),
                msg=f"prior bad_ts={bad_ts!r}, got {[(i.code, i.field_name) for i in issues]}",
            )

    def test_10_no_wall_clock_fallback_in_repeated_runs(self):
        lr_empty = TransformerLoadingResult(is_computed=False, loading_ratio_pu=None, peak_loading_timestamp=None)
        res1, iss1 = self._run([lr_empty], amb=[30.0])
        res2, iss2 = self._run([lr_empty], amb=[30.0])
        self.assertIsNone(res1[0].timestamp)
        self.assertIsNone(res2[0].timestamp)
        self.assertTrue(all(i.timestamp is None for i in iss1))
        self.assertTrue(all(i.timestamp is None for i in iss2))

    def test_11_invalid_sample_followed_by_valid_keeps_integration_incomplete(self):
        # [valid t0, invalid middle, valid t1, valid t2]
        lrs = [
            make_loading_record(1.0, self.t0),
            self._bypass_ts_loading(self.ist),
            make_loading_record(1.0, self.t1),
            make_loading_record(1.0, self.t2),
        ]
        res, issues = self._run(
            lrs,
            amb=[30.0, 30.0, 30.0, 30.0],
            oil=[85.0, None, 85.0, None],
            hs=[110.0, None, 110.0, None],
        )
        # Step 0 cannot integrate across invalid step 1
        self.assertTrue(res[0].is_continuity_break)
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertEqual(res[0].forward_interval_result.duration_hours, 0.0)
        # Step 1 quarantined
        self.assertIsNone(res[1].timestamp)
        self.assertTrue(res[1].is_thermal_quarantined)
        self.assertIsNone(res[1].forward_interval_result)
        # Later valid samples still execute independently using direct sensors
        self.assertEqual(res[2].timestamp, self.t1)
        self.assertEqual(res[2].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(res[3].timestamp, self.t2)
        self.assertEqual(res[3].hot_spot_temp_c.evidence, EvidenceClassification.MODELED)
        # Cumulative integration MUST remain incomplete across the whole batch
        for step in res:
            self.assertFalse(step.is_integration_complete)
            self.assertIsNone(step.cumulative_aging_hours)
        self.assertTrue(any(i.code == "ERR_NON_UTC_TIMESTAMP" for i in issues))
        self.assertTrue(any(i.code == WARN_INCOMPLETE_INTEGRATION_WINDOW for i in issues))

    def test_12_valid_sample_after_invalid_without_sensors_remains_quarantined(self):
        # Ensures prior state from step 0 is completely severed across invalid step 1
        lrs = [
            make_loading_record(1.0, self.t0),
            TransformerLoadingResult(is_computed=False, loading_ratio_pu=None, peak_loading_timestamp=self.t1),
            make_loading_record(1.0, self.t2),
        ]
        res, _ = self._run(
            lrs,
            amb=[30.0, 30.0, 30.0],
            oil=[85.0, None, None],
            hs=[110.0, None, None],
        )
        self.assertTrue(res[1].is_thermal_quarantined)
        self.assertTrue(res[2].is_thermal_quarantined)
        self.assertIsNone(res[2].hot_spot_temp_c)
        self.assertFalse(res[2].is_integration_complete)


class TestStage342ThermalInputHardening(unittest.TestCase):
    """Regression tests for Stage 3.4.2 (N-02 tolerance, N-06 series lengths, N-08 asset_id)."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.t2 = self.t1 + timedelta(hours=1)
        self.params = make_valid_ieee_params("TX-01")

    def _make_input(
        self,
        *,
        asset_id="TX-01",
        loading=None,
        params="DEFAULT",
        amb=None,
        oil=None,
        hs=None,
        prior=None,
        tol=7200.0,
    ):
        return ThermalAnalysisInput(
            asset_id=asset_id,
            loading_results=(
                [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)]
                if loading is None
                else loading
            ),
            thermal_parameters=self.params if params == "DEFAULT" else params,
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=amb,
            measured_top_oil_series=oil,
            measured_hot_spot_series=hs,
            initial_prior_thermal_state=prior,
            continuity_tolerance_seconds=tol,
        )

    def _bypass_field(self, inp, field_name, value):
        object.__setattr__(inp, field_name, value)
        return inp

    # --- N-02: continuity_tolerance_seconds ---

    def test_n02_accepts_zero_and_positive_finite_tolerances(self):
        for valid_tol in (0, 0.0, 900.0, 7200.0, 5e-324, 1e308):
            inp = self._make_input(amb=[30.0, 30.0], oil=[85.0, 85.0], hs=[110.0, 110.0], tol=valid_tol)
            self.assertEqual(inp.continuity_tolerance_seconds, valid_tol)
            res, issues = self.engine.analyze_batch(inp)
            self.assertEqual(len(res), 2)
            self.assertFalse(any(i.code == ERR_INVALID_CONTINUITY_TOLERANCE for i in issues))

    def test_n02_zero_tolerance_enforces_strict_continuity(self):
        # Consecutive samples 1 hour apart MUST trigger a gap under tol=0.0
        inp_gap = self._make_input(amb=[30.0, 30.0], oil=[85.0, 85.0], hs=[110.0, 110.0], tol=0.0)
        res_gap, issues_gap = self.engine.analyze_batch(inp_gap)
        self.assertTrue(res_gap[0].is_continuity_break)
        self.assertFalse(res_gap[0].is_integration_complete)
        self.assertTrue(any(i.code == WARN_TELEMETRY_GAP for i in issues_gap))

        # Simultaneous boundary handoff prior (elapsed == 0.0) remains accepted under tol=0.0
        prior_same = ThermalStateResult(
            is_computed=True,
            timestamp=self.t0,
            asset_id="TX-01",
            top_oil_rise_k=Measurement(55.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
            hot_spot_rise_k=Measurement(25.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
        )
        res_same, iss_same = self.engine.analyze_batch(
            self._make_input(loading=[make_loading_record(1.0, self.t0)], amb=[30.0], prior=prior_same, tol=0.0)
        )
        self.assertFalse(res_same[0].is_thermal_quarantined)
        self.assertFalse(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in iss_same))

        # Any strictly older prior (elapsed > 0.0) MUST be rejected under tol=0.0
        t_prev = self.t0 - timedelta(seconds=1)
        prior_old = ThermalStateResult(
            is_computed=True,
            timestamp=t_prev,
            asset_id="TX-01",
            top_oil_rise_k=Measurement(55.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, t_prev),
            hot_spot_rise_k=Measurement(25.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, t_prev),
        )
        res_old, iss_old = self.engine.analyze_batch(
            self._make_input(loading=[make_loading_record(1.0, self.t0)], amb=[30.0], prior=prior_old, tol=0.0)
        )
        self.assertTrue(res_old[0].is_thermal_quarantined)
        self.assertTrue(any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE for i in iss_old))

    def test_n02_rejects_invalid_tolerances_in_constructor(self):
        invalid_values = [
            -0.001,
            -10.0,
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "900",
            "",
            None,
            [900.0],
            object(),
        ]
        for bad_tol in invalid_values:
            with self.assertRaises(ValueError, msg=f"Should reject tol={bad_tol!r}"):
                self._make_input(tol=bad_tol)

    def test_n02_rejects_huge_integers_with_chained_overflow_value_error(self):
        for huge in (10**400, -(10**400)):
            with self.assertRaises(ValueError, msg=f"Should reject huge tol") as ctx:
                self._make_input(tol=huge)
            self.assertIsInstance(ctx.exception.__cause__, OverflowError)

    def test_n02_runtime_guard_blocks_bypassed_tolerance_including_empty_loading(self):
        bypass_cases = [
            float("nan"),
            float("inf"),
            float("-inf"),
            -10.0,
            True,
            False,
            "900",
            None,
            10**400,
            -(10**400),
        ]
        for loading in ([make_loading_record(1.0, self.t0)], []):
            for bad_tol in bypass_cases:
                inp = self._make_input(loading=loading, tol=7200.0)
                self._bypass_field(inp, "continuity_tolerance_seconds", bad_tol)
                res, issues = self.engine.analyze_batch(inp)
                self.assertEqual(res, [])
                self.assertEqual(len(issues), 1)
                self.assertEqual(issues[0].code, ERR_INVALID_CONTINUITY_TOLERANCE)
                self.assertEqual(issues[0].severity, IssueSeverity.CRITICAL)
                self.assertEqual(issues[0].field_name, "continuity_tolerance_seconds")
                self.assertIsNone(issues[0].timestamp)

    # --- N-06: auxiliary thermal-series length diagnostics ---

    def test_n06_equal_lengths_and_none_produce_no_mismatch_warning(self):
        inp_eq = self._make_input(amb=[30.0, 30.0], oil=[85.0, 85.0], hs=[110.0, 110.0])
        res_eq, iss_eq = self.engine.analyze_batch(inp_eq)
        self.assertFalse(any(i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH for i in iss_eq))
        self.assertEqual(res_eq[1].top_oil_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(res_eq[1].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)

        inp_none = self._make_input(amb=None, oil=None, hs=None)
        res_none, iss_none = self.engine.analyze_batch(inp_none)
        self.assertFalse(any(i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH for i in iss_none))
        self.assertIsNone(res_none[0].ambient_temp_c)
        self.assertIsNone(res_none[0].top_oil_temp_c)
        self.assertIsNone(res_none[0].hot_spot_temp_c)

    def test_n06_short_and_long_ambient_series(self):
        # Short ambient: missing index 1 stays None, no fabricated value
        res_s, iss_s = self.engine.analyze_batch(
            self._make_input(amb=[30.0], oil=[85.0, 85.0], hs=[110.0, 110.0])
        )
        mismatches = [i for i in iss_s if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0].severity, IssueSeverity.WARNING)
        self.assertEqual(mismatches[0].field_name, "ambient_temperature_series")
        self.assertIsNone(mismatches[0].timestamp)
        self.assertIn("expected 2", mismatches[0].message)
        self.assertIn("actual 1", mismatches[0].message)
        self.assertIn("unmatched entries=1", mismatches[0].message)
        self.assertEqual(res_s[0].ambient_temp_c.value, 30.0)
        self.assertIsNone(res_s[1].ambient_temp_c)
        self.assertFalse(res_s[1].calculation_provenance["ambient_temperature_supplied"])
        self.assertTrue(any(i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH for i in res_s[1].issues))

        # Long ambient: extra trailing entry preserved in diagnostics & provenance
        res_l, iss_l = self.engine.analyze_batch(
            self._make_input(amb=[30.0, 31.0, 99.5], oil=[85.0, 85.0], hs=[110.0, 110.0])
        )
        mismatches_l = [i for i in iss_l if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH]
        self.assertEqual(len(mismatches_l), 1)
        self.assertIn("99.5", mismatches_l[0].message)
        self.assertIn("expected 2", mismatches_l[0].message)
        self.assertIn("actual 3", mismatches_l[0].message)
        self.assertEqual(
            res_l[0].calculation_provenance["series_length_mismatches"]["ambient_temperature_series"]["unmatched_trailing_entries"],
            [99.5],
        )

    def test_n06_short_and_long_top_oil_series_with_explicit_fallback_warning(self):
        # Short top-oil causes modeled fallback at index 1 — must be visibly warned & recorded
        res_s, iss_s = self.engine.analyze_batch(
            self._make_input(amb=[30.0, 30.0], oil=[85.0], hs=[110.0, 110.0])
        )
        self.assertEqual(res_s[0].top_oil_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(res_s[1].top_oil_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertFalse(res_s[1].calculation_provenance["measured_top_oil_supplied"])
        self.assertIn("top_oil_temp_c", res_s[1].calculation_provenance["short_series_modeled_fallbacks"])
        oil_warns = [i for i in iss_s if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH and i.field_name == "measured_top_oil_series"]
        self.assertEqual(len(oil_warns), 2)  # 1 batch mismatch + 1 step fallback warning
        self.assertTrue(any(i.timestamp is None and "expected 2" in i.message for i in oil_warns))
        self.assertTrue(any(i.timestamp == self.t1 and "MODELED" in i.message for i in oil_warns))

        # Long top-oil preserves unmatched trailing entry
        res_l, iss_l = self.engine.analyze_batch(
            self._make_input(amb=[30.0, 30.0], oil=[85.0, 86.0, 91.2], hs=[110.0, 110.0])
        )
        self.assertEqual(
            res_l[1].calculation_provenance["series_length_mismatches"]["measured_top_oil_series"]["unmatched_trailing_entries"],
            [91.2],
        )
        self.assertTrue(any("91.2" in i.message for i in iss_l if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH))

    def test_n06_short_and_long_hot_spot_series_with_explicit_fallback_warning(self):
        res_s, iss_s = self.engine.analyze_batch(
            self._make_input(amb=[30.0, 30.0], oil=[85.0, 85.0], hs=[110.0])
        )
        self.assertEqual(res_s[0].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(res_s[1].hot_spot_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertFalse(res_s[1].calculation_provenance["measured_hot_spot_supplied"])
        self.assertIn("hot_spot_temp_c", res_s[1].calculation_provenance["short_series_modeled_fallbacks"])
        hs_warns = [i for i in iss_s if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH and i.field_name == "measured_hot_spot_series"]
        self.assertEqual(len(hs_warns), 2)
        self.assertTrue(any(i.timestamp == self.t1 and "MODELED" in i.message for i in hs_warns))

        res_l, iss_l = self.engine.analyze_batch(
            self._make_input(amb=[30.0, 30.0], oil=[85.0, 85.0], hs=[110.0, 111.0, 125.0])
        )
        self.assertEqual(
            res_l[0].calculation_provenance["series_length_mismatches"]["measured_hot_spot_series"]["unmatched_trailing_entries"],
            [125.0],
        )
        self.assertTrue(any("125.0" in i.message for i in iss_l if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH))

    def test_n06_explicit_empty_series_distinct_from_none(self):
        res, issues = self.engine.analyze_batch(
            self._make_input(amb=[], oil=[], hs=[])
        )
        batch_warns = [
            i for i in issues
            if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH and i.timestamp is None
        ]
        self.assertEqual(len(batch_warns), 3)
        self.assertEqual(
            {i.field_name for i in batch_warns},
            {"ambient_temperature_series", "measured_top_oil_series", "measured_hot_spot_series"},
        )
        for w in batch_warns:
            self.assertIn("expected 2", w.message)
            self.assertIn("actual 0", w.message)
            self.assertIn("unmatched entries=2", w.message)
        for sr in res:
            self.assertIsNone(sr.ambient_temp_c)
            self.assertIsNone(sr.top_oil_temp_c)
            self.assertIsNone(sr.hot_spot_temp_c)
            self.assertFalse(sr.is_integration_complete)

    def test_n06_multiple_mismatched_series_with_empty_loading_results(self):
        res, issues = self.engine.analyze_batch(
            self._make_input(loading=[], amb=[30.0], oil=[85.0, 86.0], hs=[])
        )
        self.assertEqual(res, [])
        mismatches = [i for i in issues if i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH]
        self.assertEqual(len(mismatches), 2)
        self.assertEqual(
            {i.field_name for i in mismatches},
            {"ambient_temperature_series", "measured_top_oil_series"},
        )
        for m in mismatches:
            self.assertIn("expected 0", m.message)
            self.assertIsNone(m.timestamp)

    # --- N-08: asset_id validation ---

    def test_n08_rejects_invalid_asset_ids_in_constructor(self):
        invalid_ids = ["", "   ", "\t\n", " TX-01", "TX-01 ", " TX-01 ", "TX-01\n", None, 123, 1.5, True, False]
        for bad_id in invalid_ids:
            with self.assertRaises(ValueError, msg=f"Should reject asset_id={bad_id!r}"):
                self._make_input(asset_id=bad_id)

    def test_n08_runtime_guard_blocks_bypassed_asset_id_and_cannot_bypass_param_check(self):
        bypass_ids = ["", "   ", " TX-01 ", None, 123, True]
        for params in (self.params, None):
            for bad_id in bypass_ids:
                inp = self._make_input(asset_id="TX-01", params=params, loading=[make_loading_record(1.0, self.t0)])
                self._bypass_field(inp, "asset_id", bad_id)
                res, issues = self.engine.analyze_batch(inp)
                self.assertEqual(res, [])
                self.assertEqual(len(issues), 1)
                self.assertEqual(issues[0].code, ERR_INVALID_ASSET_ID)
                self.assertEqual(issues[0].severity, IssueSeverity.CRITICAL)
                self.assertEqual(issues[0].field_name, "asset_id")
                self.assertIsNone(issues[0].timestamp)

    def test_n08_combined_bypass_reports_both_critical_issues(self):
        inp = self._make_input(asset_id="TX-01", tol=7200.0)
        self._bypass_field(inp, "asset_id", None)
        self._bypass_field(inp, "continuity_tolerance_seconds", float("nan"))
        res, issues = self.engine.analyze_batch(inp)
        self.assertEqual(res, [])
        self.assertEqual(
            {i.code for i in issues},
            {ERR_INVALID_ASSET_ID, ERR_INVALID_CONTINUITY_TOLERANCE},
        )

    def test_n08_validate_for_high_consequence_default_remains_compatible(self):
        issues = self.params.validate_for_high_consequence(ThermalModelStandard.IEEE)
        self.assertFalse(any(i.severity == IssueSeverity.CRITICAL for i in issues))

    def test_stage342_preserves_stage341_timestamp_quarantine_and_series_diagnostics(self):
        naive_ts = datetime(2026, 12, 22, 7, 0, 0)
        bad_meas = Measurement(1.0, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t1)
        object.__setattr__(bad_meas, "timestamp", naive_ts)
        bad_lr = TransformerLoadingResult(is_computed=True, loading_ratio_pu=bad_meas, peak_loading_timestamp=self.t1)

        res, issues = self.engine.analyze_batch(
            self._make_input(
                loading=[make_loading_record(1.0, self.t0), bad_lr],
                amb=[30.0, 30.0, 42.0],
                oil=[85.0, None],
                hs=[110.0, None],
            )
        )
        self.assertEqual(res[0].timestamp, self.t0)
        self.assertIsNone(res[1].timestamp)
        self.assertTrue(res[1].is_thermal_quarantined)
        self.assertFalse(res[0].is_integration_complete)
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertIn("ambient_temperature_series", res[1].calculation_provenance["series_length_mismatches"])
        self.assertTrue(any(i.code == "ERR_TIMEZONE_NAIVE" for i in issues))
        self.assertTrue(any(i.code == WARN_THERMAL_SERIES_LENGTH_MISMATCH for i in res[1].issues))

    # --- L-01: *_supplied vs *_usable provenance semantics ---

    def test_l01_supplied_vs_usable_flags_in_normal_provenance(self):
        # Test None, valid finite, NaN, +inf, -inf, invalid types (bool, str, complex, huge int)
        cases = [
            (None, False, False),
            (30.0, True, True),
            (0, True, True),
            (float("nan"), True, False),
            (float("inf"), True, False),
            (float("-inf"), True, False),
            (True, True, False),
            ("30.0", True, False),
            (complex(30.0, 0.0), True, False),
            (10**400, True, False),
        ]
        for raw_val, exp_supplied, exp_usable in cases:
            res, _ = self.engine.analyze_batch(
                self._make_input(
                    loading=[make_loading_record(1.0, self.t0)],
                    amb=[raw_val],
                    oil=[raw_val],
                    hs=[raw_val],
                )
            )
            prov = res[0].calculation_provenance
            self.assertEqual(prov["ambient_temperature_supplied"], exp_supplied, msg=f"amb {raw_val!r}")
            self.assertEqual(prov["ambient_temperature_usable"], exp_usable, msg=f"amb {raw_val!r}")
            self.assertEqual(prov["measured_top_oil_supplied"], exp_supplied, msg=f"oil {raw_val!r}")
            self.assertEqual(prov["measured_top_oil_usable"], exp_usable, msg=f"oil {raw_val!r}")
            self.assertEqual(prov["measured_hot_spot_supplied"], exp_supplied, msg=f"hs {raw_val!r}")
            self.assertEqual(prov["measured_hot_spot_usable"], exp_usable, msg=f"hs {raw_val!r}")
            if not exp_usable:
                self.assertIsNone(res[0].ambient_temp_c, msg=f"amb {raw_val!r}")
                self.assertIsNone(res[0].top_oil_temp_c, msg=f"oil {raw_val!r}")
                self.assertIsNone(res[0].hot_spot_temp_c, msg=f"hs {raw_val!r}")

    def test_l01_supplied_vs_usable_flags_in_quarantined_provenance(self):
        naive_ts = datetime(2026, 12, 22, 7, 0, 0)
        bad_meas = Measurement(1.0, "pu", EvidenceClassification.CALCULATED, MeasurementQuality.GOOD, self.t0)
        object.__setattr__(bad_meas, "timestamp", naive_ts)
        bad_lr = TransformerLoadingResult(is_computed=True, loading_ratio_pu=bad_meas, peak_loading_timestamp=self.t0)

        res, _ = self.engine.analyze_batch(
            self._make_input(
                loading=[bad_lr],
                amb=[None],
                oil=[float("nan")],
                hs=[85.0],
            )
        )
        q_prov = res[0].calculation_provenance
        self.assertEqual(q_prov["status"], "QUARANTINED_INVALID_TIMESTAMP")
        self.assertFalse(q_prov["ambient_temperature_supplied"])
        self.assertFalse(q_prov["ambient_temperature_usable"])
        self.assertTrue(q_prov["measured_top_oil_supplied"])
        self.assertFalse(q_prov["measured_top_oil_usable"])
        self.assertTrue(q_prov["measured_hot_spot_supplied"])
        self.assertTrue(q_prov["measured_hot_spot_usable"])

    def test_l01_invalid_supplied_sensors_preserve_inferred_and_modeled_fallback_evidence(self):
        for prior_ev in (EvidenceClassification.INFERRED, EvidenceClassification.MODELED):
            prior = ThermalStateResult(
                is_computed=True,
                timestamp=self.t0,
                asset_id="TX-01",
                top_oil_rise_k=Measurement(55.0, "K", prior_ev, MeasurementQuality.GOOD, self.t0),
                hot_spot_rise_k=Measurement(25.0, "K", prior_ev, MeasurementQuality.GOOD, self.t0),
            )
            res, _ = self.engine.analyze_batch(
                self._make_input(
                    loading=[make_loading_record(1.0, self.t0)],
                    amb=[30.0],
                    oil=[float("nan")],
                    hs=["bad"],
                    prior=prior,
                )
            )
            prov = res[0].calculation_provenance
            self.assertTrue(prov["measured_top_oil_supplied"])
            self.assertFalse(prov["measured_top_oil_usable"])
            self.assertTrue(prov["measured_hot_spot_supplied"])
            self.assertFalse(prov["measured_hot_spot_usable"])
            self.assertEqual(res[0].top_oil_temp_c.evidence, prior_ev)
            self.assertEqual(res[0].hot_spot_temp_c.evidence, prior_ev)

    # --- L-02: canonical positive zero ---

    def test_l02_negative_zero_canonicalizes_to_positive_zero(self):
        for raw_zero in (0, 0.0, -0.0):
            normalized = validate_continuity_tolerance_seconds(raw_zero)
            self.assertEqual(normalized, 0.0)
            self.assertGreater(math.copysign(1.0, normalized), 0.0, msg=f"Expected +0.0 for {raw_zero!r}")

        res, issues = self.engine.analyze_batch(
            self._make_input(
                loading=[make_loading_record(1.0, self.t0)],
                amb=[30.0],
                oil=[85.0],
                hs=[110.0],
                tol=-0.0,
            )
        )
        self.assertFalse(any(i.code == ERR_INVALID_CONTINUITY_TOLERANCE for i in issues))
        prov_tol = res[0].calculation_provenance["continuity_tolerance_seconds"]
        self.assertEqual(prov_tol, 0.0)
        self.assertGreater(math.copysign(1.0, prov_tol), 0.0)


class TestStage343SolverNumericalSafety(unittest.TestCase):
    """Regression tests for Stage 3.4.3 (N-01 overflow safety, N-04 bool aging, N-07 direct domains)."""

    def setUp(self):
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.t2 = self.t1 + timedelta(hours=1)

    # --- N-04: Boolean and non-numeric rejection in both aging functions ---

    def test_n04_rejects_booleans_and_non_finite_in_both_aging_functions(self):
        bad_temps = [True, False, float("nan"), float("inf"), float("-inf"), "110.0", None, complex(110.0, 0.0), 10**400]
        systems = [
            InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
        ]
        for ins_sys in systems:
            for fn in (calculate_ieee_aging_acceleration_factor, calculate_iec_relative_ageing_rate):
                for bad in bad_temps:
                    val, issue, _ = fn(bad, ins_sys)
                    self.assertIsNone(val, msg=f"{fn.__name__}({bad!r}, {ins_sys}) should return None")
                    self.assertIsNotNone(issue, msg=f"{fn.__name__}({bad!r}, {ins_sys}) should emit issue")
                    self.assertEqual(issue.severity, IssueSeverity.CRITICAL)
                    self.assertEqual(issue.code, ERR_UNSAFE_ARRHENIUS_EVALUATION)

    def test_n04_accepts_valid_int_and_float_temperatures(self):
        f_int, err1, _ = calculate_ieee_aging_acceleration_factor(110, InsulationSystemType.THERMALLY_UPGRADED_PAPER)
        f_flt, err2, _ = calculate_ieee_aging_acceleration_factor(110.0, InsulationSystemType.THERMALLY_UPGRADED_PAPER)
        self.assertIsNone(err1)
        self.assertIsNone(err2)
        self.assertAlmostEqual(f_int, 1.0, places=9)
        self.assertEqual(f_int, f_flt)

        v_int, err3, _ = calculate_iec_relative_ageing_rate(98, InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER)
        v_flt, err4, _ = calculate_iec_relative_ageing_rate(98.0, InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER)
        self.assertIsNone(err3)
        self.assertIsNone(err4)
        self.assertAlmostEqual(v_int, 1.0, places=9)
        self.assertEqual(v_int, v_flt)

    # --- N-07: Physical-domain validation in direct solver calls ---

    def test_n07_top_oil_solvers_enforce_physical_domains(self):
        for fn in (calculate_ieee_ultimate_top_oil_rise, calculate_iec_ultimate_top_oil_rise):
            # Valid boundaries: k=0.0, r=0.0, large oil_exponent_x (no arbitrary upper limit)
            self.assertAlmostEqual(fn(0.0, 55.0, 0.0, 0.8), 55.0, places=9)
            self.assertAlmostEqual(fn(1.0, 55.0, 5.0, 5.0), 55.0, places=9)
            self.assertAlmostEqual(fn(0.0, 55.0, 5.0, 0.8), 55.0 * ((1.0 / 6.0) ** 0.8), places=9)

            # Negative loss ratio rejected (including previously allowed -0.5)
            for bad_r in (-0.0001, -0.5, -1.0, -5.0, True, False, float("nan"), float("inf"), 10**400):
                with self.assertRaises(ValueError, msg=f"{fn.__name__} r={bad_r!r}"):
                    fn(1.0, 55.0, bad_r, 0.8)

            # Zero and negative rated rise rejected
            for bad_rise in (0.0, -55.0, True, False, float("nan"), float("inf"), "55"):
                with self.assertRaises(ValueError, msg=f"{fn.__name__} rise={bad_rise!r}"):
                    fn(1.0, bad_rise, 5.0, 0.8)

            # Zero and negative oil exponent rejected
            for bad_x in (0.0, -0.8, True, False, float("nan"), float("inf"), None):
                with self.assertRaises(ValueError, msg=f"{fn.__name__} x={bad_x!r}"):
                    fn(1.0, 55.0, 5.0, bad_x)

            # Negative / bool / non-finite loading rejected
            for bad_k in (-0.1, True, False, float("nan"), float("inf"), 10**400):
                with self.assertRaises(ValueError, msg=f"{fn.__name__} k={bad_k!r}"):
                    fn(bad_k, 55.0, 5.0, 0.8)

    def test_n07_hot_spot_solvers_enforce_physical_domains_and_exponent_bounds(self):
        # IEEE bounds: [0.5, 1.2]
        self.assertEqual(calculate_ieee_ultimate_hot_spot_rise(0.0, 25.0, 0.5), 0.0)
        self.assertAlmostEqual(calculate_ieee_ultimate_hot_spot_rise(1.2, 25.0, 1.2), 25.0 * (1.2 ** 2.4), places=9)
        for bad_y in (0.0, -0.8, 0.49, 1.21, True, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError, msg=f"IEEE y={bad_y!r}"):
                calculate_ieee_ultimate_hot_spot_rise(1.0, 25.0, bad_y)
            # Validation MUST NOT be bypassed when k == 0.0
            with self.assertRaises(ValueError, msg=f"IEEE k=0 y={bad_y!r}"):
                calculate_ieee_ultimate_hot_spot_rise(0.0, 25.0, bad_y)
        for bad_rise in (0.0, -25.0, True, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError, msg=f"IEEE k=0 rise={bad_rise!r}"):
                calculate_ieee_ultimate_hot_spot_rise(0.0, bad_rise, 0.8)

        # IEC bounds: [1.0, 2.2]
        self.assertEqual(calculate_iec_ultimate_hot_spot_rise(0.0, 25.0, 1.0), 0.0)
        self.assertAlmostEqual(calculate_iec_ultimate_hot_spot_rise(1.2, 25.0, 2.2), 25.0 * (1.2 ** 2.2), places=9)
        for bad_y in (0.0, -1.3, 0.99, 2.21, True, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError, msg=f"IEC y={bad_y!r}"):
                calculate_iec_ultimate_hot_spot_rise(1.0, 25.0, bad_y)
            with self.assertRaises(ValueError, msg=f"IEC k=0 y={bad_y!r}"):
                calculate_iec_ultimate_hot_spot_rise(0.0, 25.0, bad_y)
        for bad_rise in (0.0, -25.0, True, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError, msg=f"IEC k=0 rise={bad_rise!r}"):
                calculate_iec_ultimate_hot_spot_rise(0.0, bad_rise, 1.3)

    def test_n07_exponential_recurrence_domains_and_valid_boundaries(self):
        # Valid boundaries: dt=0, zero rise, negative anomalous rise, zero ultimate
        self.assertEqual(solve_exponential_recurrence(20.0, 50.0, 0.0, 3.0), 20.0)
        self.assertAlmostEqual(solve_exponential_recurrence(0.0, 0.0, 1.0, 3.0), 0.0, places=9)
        self.assertTrue(math.isfinite(solve_exponential_recurrence(-5.0, 50.0, 1.0, 3.0)))
        # Reject invalid domains / bool / non-finite / huge int
        for bad in (
            (True, 50.0, 1.0, 3.0),
            (20.0, False, 1.0, 3.0),
            (20.0, 50.0, -0.1, 3.0),
            (20.0, 50.0, True, 3.0),
            (20.0, 50.0, 1.0, 0.0),
            (20.0, 50.0, 1.0, -3.0),
            (20.0, 50.0, 1.0, False),
            (float("nan"), 50.0, 1.0, 3.0),
            (20.0, float("inf"), 1.0, 3.0),
            (10**400, 50.0, 1.0, 3.0),
        ):
            with self.assertRaises(ValueError, msg=f"recurrence args={bad!r}"):
                solve_exponential_recurrence(*bad)

    # --- N-01: Overflow and non-finite numerical safety ---

    def test_n01_direct_solver_overflow_raises_overflow_error(self):
        with self.assertRaises(OverflowError):
            calculate_ieee_ultimate_top_oil_rise(1e200, 55.0, 5.0, 0.8)
        with self.assertRaises(OverflowError):
            calculate_ieee_ultimate_top_oil_rise(2.0, 55.0, 5.0, 5000.0)
        with self.assertRaises(OverflowError):
            calculate_iec_ultimate_top_oil_rise(1e200, 55.0, 5.0, 0.8)
        with self.assertRaises(OverflowError):
            calculate_ieee_ultimate_hot_spot_rise(1e200, 25.0, 0.8)
        with self.assertRaises(OverflowError):
            calculate_iec_ultimate_hot_spot_rise(1e250, 25.0, 1.3)
        with self.assertRaises(OverflowError):
            calculate_ieee_ultimate_hot_spot_rise(2.0, 1e308, 0.8)

    def test_n01_engine_quarantines_overflow_step_and_severs_state(self):
        # Step 0 triggers overflow in propagation (k=1e200); Step 1 has NO direct sensors -> must stay quarantined
        inp_no_sensor = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=[make_loading_record(1e200, self.t0), make_loading_record(1.0, self.t1)],
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            measured_top_oil_series=[85.0, None],
            measured_hot_spot_series=[110.0, None],
            continuity_tolerance_seconds=7200.0,
        )
        res, issues = self.engine.analyze_batch(inp_no_sensor)
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertTrue(res[0].is_continuity_break)
        self.assertIsNone(res[0].forward_interval_result.equivalent_aging_hours)
        self.assertTrue(res[0].forward_interval_result.is_quarantined)
        # Valid direct sensor readings on step 0 are preserved
        self.assertEqual(res[0].top_oil_temp_c.value, 85.0)
        self.assertEqual(res[0].hot_spot_temp_c.value, 110.0)
        # Step 1 does NOT inherit contaminated state
        self.assertTrue(res[1].is_thermal_quarantined)
        self.assertIsNone(res[1].hot_spot_temp_c)
        self.assertFalse(res[0].is_integration_complete)
        self.assertIsNone(res[0].cumulative_aging_hours)
        ov = [i for i in issues if i.code == ERR_THERMAL_NUMERICAL_OVERFLOW]
        self.assertEqual(len(ov), 1)
        self.assertEqual(ov[0].severity, IssueSeverity.CRITICAL)
        self.assertEqual(ov[0].timestamp, self.t0)

        # Same overflow on step 0 followed by valid direct sensors on step 1 -> step 1 computes independently
        inp_recovered = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=[make_loading_record(1e200, self.t0), make_loading_record(1.0, self.t1)],
            thermal_parameters=make_valid_ieee_params("TX-01"),
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=[30.0, 30.0],
            measured_top_oil_series=[85.0, 86.0],
            measured_hot_spot_series=[110.0, 111.0],
            continuity_tolerance_seconds=7200.0,
        )
        res_rec, _ = self.engine.analyze_batch(inp_recovered)
        self.assertTrue(res_rec[0].is_thermal_quarantined)
        self.assertFalse(res_rec[1].is_thermal_quarantined)
        self.assertEqual(res_rec[1].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertFalse(res_rec[1].is_integration_complete)
        self.assertIsNone(res_rec[1].cumulative_aging_hours)

    def test_n01_engine_handles_large_oil_exponent_overflow_without_arbitrary_bound(self):
        # Founder Option A: oil_exponent_x=5000.0 passes parameter validation, safely quarantines on solver overflow
        params_big_x = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
            rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 5000.0, "", asset_id="TX-01"),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 0.8, "", asset_id="TX-01"),
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
        )
        res, issues = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[make_loading_record(2.0, self.t0), make_loading_record(1.0, self.t1)],
                thermal_parameters=params_big_x,
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                ambient_temperature_series=[30.0, 30.0],
                measured_top_oil_series=[85.0, None],
                measured_hot_spot_series=[110.0, None],
                continuity_tolerance_seconds=7200.0,
            )
        )
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertTrue(res[1].is_thermal_quarantined)
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertTrue(any(i.code == ERR_THERMAL_NUMERICAL_OVERFLOW for i in issues))

    def test_n01_engine_handles_iec_h_times_g_overflow(self):
        params_iec_hg = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
            hot_spot_factor_h=make_provenanced_param("hot_spot_factor_h", 1e200, "", asset_id="TX-01"),
            winding_to_oil_gradient_g=make_provenanced_param("winding_to_oil_gradient_g", 1e200, "K", asset_id="TX-01"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, "", asset_id="TX-01"),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 1.3, "", asset_id="TX-01"),
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
        )
        res, issues = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)],
                thermal_parameters=params_iec_hg,
                insulation_system=InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEC,
                aging_standard=AgingStandardPreference.IEC,
                ambient_temperature_series=[30.0, 30.0],
                measured_top_oil_series=[85.0, None],
                measured_hot_spot_series=[104.0, None],
                continuity_tolerance_seconds=7200.0,
            )
        )
        self.assertTrue(res[0].is_thermal_quarantined)
        self.assertTrue(res[1].is_thermal_quarantined)
        self.assertIsNone(res[0].cumulative_aging_hours)
        self.assertTrue(any(i.code == ERR_THERMAL_NUMERICAL_OVERFLOW for i in issues))

    def test_n01_engine_handles_non_finite_sensor_subtraction_and_interval_overflow(self):
        # raw_oil=1e308, ambient=-1e308 -> rise overflows float
        res_sub, iss_sub = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[make_loading_record(1.0, self.t0)],
                thermal_parameters=make_valid_ieee_params("TX-01"),
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                ambient_temperature_series=[-1e308],
                measured_top_oil_series=[1e308],
                measured_hot_spot_series=[110.0],
                continuity_tolerance_seconds=7200.0,
            )
        )
        self.assertTrue(res_sub[0].is_thermal_quarantined)
        self.assertIsNone(res_sub[0].top_oil_rise_k)
        self.assertFalse(res_sub[0].is_integration_complete)
        self.assertTrue(any(i.code == ERR_THERMAL_NUMERICAL_OVERFLOW for i in iss_sub))

        # Finite IEC aging rate near 2^1019 * 24000 h overflows lol_increment cleanly
        t_far = self.t0 + timedelta(days=1000)
        res_inc, iss_inc = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[make_loading_record(1.0, self.t0), make_loading_record(1.0, t_far)],
                thermal_parameters=make_valid_iec_params("TX-01"),
                insulation_system=InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEC,
                aging_standard=AgingStandardPreference.IEC,
                ambient_temperature_series=[30.0, 30.0],
                measured_top_oil_series=[85.0, 85.0],
                measured_hot_spot_series=[6212.0, 104.0],  # (6212 - 98) / 6 = 1019.0
                continuity_tolerance_seconds=1000.0 * 86400.0,
            )
        )
        self.assertTrue(res_inc[0].is_thermal_quarantined)
        self.assertIsNone(res_inc[0].forward_interval_result.equivalent_aging_hours)
        self.assertFalse(res_inc[0].is_integration_complete)
        self.assertIsNone(res_inc[0].cumulative_aging_hours)
        self.assertTrue(any(i.code == ERR_THERMAL_NUMERICAL_OVERFLOW for i in iss_inc))

    def test_n01_engine_handles_cumulative_aging_and_percent_overflow(self):
        # Two consecutive intervals each producing ~1.12e308 h -> sum overflows IEEE 754 float
        t_mid = self.t0 + timedelta(hours=20)
        t_end = t_mid + timedelta(hours=20)
        res_cum, iss_cum = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[
                    make_loading_record(1.0, self.t0),
                    make_loading_record(1.0, t_mid),
                    make_loading_record(1.0, t_end),
                ],
                thermal_parameters=make_valid_iec_params("TX-01"),
                insulation_system=InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEC,
                aging_standard=AgingStandardPreference.IEC,
                ambient_temperature_series=[30.0, 30.0, 30.0],
                measured_top_oil_series=[85.0, 85.0, 85.0],
                measured_hot_spot_series=[6212.0, 6212.0, 104.0],
                continuity_tolerance_seconds=100000.0,
            )
        )
        self.assertFalse(res_cum[0].is_integration_complete)
        self.assertIsNone(res_cum[0].cumulative_aging_hours)
        self.assertTrue(any(i.code == ERR_THERMAL_NUMERICAL_OVERFLOW and i.field_name == "cumulative_aging_hours" for i in iss_cum))

        # Finite cumulative aging / tiny reference_life_hours * 100 overflows percentage
        params_tiny_ref = ThermalModelParameters(
            rated_top_oil_rise_k=make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
            rated_hot_spot_rise_k=make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
            loss_ratio_r=make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
            oil_exponent_x=make_provenanced_param("oil_exponent_x", 0.8, "", asset_id="TX-01"),
            winding_exponent_y=make_provenanced_param("winding_exponent_y", 1.3, "", asset_id="TX-01"),
            time_constant_oil_hours=make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
            time_constant_winding_hours=make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
            reference_life_hours=make_provenanced_param("reference_life_hours", 0.1, "h", asset_id="TX-01"),
        )
        res_pct, iss_pct = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)],
                thermal_parameters=params_tiny_ref,
                insulation_system=InsulationSystemType.NON_THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEC,
                aging_standard=AgingStandardPreference.IEC,
                ambient_temperature_series=[30.0, 30.0],
                measured_top_oil_series=[85.0, 85.0],
                measured_hot_spot_series=[6212.0, 104.0],
                continuity_tolerance_seconds=7200.0,
            )
        )
        self.assertIsNotNone(res_pct[0].cumulative_aging_hours)
        self.assertTrue(math.isfinite(res_pct[0].cumulative_aging_hours.value))
        self.assertIsNone(res_pct[0].loss_of_life_percent)
        self.assertTrue(any(i.code == ERR_THERMAL_NUMERICAL_OVERFLOW and i.field_name == "loss_of_life_percent" for i in iss_pct))

    # --- D-01 & D-02: Oversized integer safety in engine and thermal parameters ---

    def _bypass_meas_value(self, value, unit="K"):
        meas = Measurement(1.0, unit, EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0)
        object.__setattr__(meas, "value", value)
        return meas

    def test_d01_engine_rejects_oversized_int_and_bool_in_loading_and_prior_state(self):
        params = make_valid_ieee_params("TX-01")
        # Oversized loading_ratio_pu.value (bypassed Measurement)
        for bad_load in (10**400, -(10**400), True):
            lr_bad = TransformerLoadingResult(is_computed=True, loading_ratio_pu=self._bypass_meas_value(bad_load, "pu"))
            res, issues = self.engine.analyze_batch(
                ThermalAnalysisInput(
                    asset_id="TX-01",
                    loading_results=[lr_bad, make_loading_record(1.0, self.t1)],
                    thermal_parameters=params,
                    insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                    thermal_model_standard=ThermalModelStandard.IEEE,
                    aging_standard=AgingStandardPreference.IEEE,
                    ambient_temperature_series=[30.0, 30.0],
                    measured_top_oil_series=[85.0, None],
                    measured_hot_spot_series=[110.0, None],
                    continuity_tolerance_seconds=7200.0,
                )
            )
            self.assertTrue(res[0].is_continuity_break)
            self.assertTrue(res[1].is_thermal_quarantined)
            self.assertIsNone(res[0].cumulative_aging_hours)
            self.assertTrue(any(i.code == "ERR_INVALID_LOADING_QUALITY" and i.severity == IssueSeverity.CRITICAL for i in issues))

        # Oversized integers in each prior-state temperature and rise field
        base_ok_oil_t = Measurement(85.0, "°C", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0)
        base_ok_hs_t = Measurement(110.0, "°C", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0)
        base_ok_oil_r = Measurement(55.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0)
        base_ok_hs_r = Measurement(25.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0)
        prior_cases = [
            ("top_oil_temp_c", dict(top_oil_temp_c=self._bypass_meas_value(10**400, "°C"), hot_spot_temp_c=base_ok_hs_t, top_oil_rise_k=base_ok_oil_r, hot_spot_rise_k=base_ok_hs_r)),
            ("hot_spot_temp_c", dict(top_oil_temp_c=base_ok_oil_t, hot_spot_temp_c=self._bypass_meas_value(10**400, "°C"), top_oil_rise_k=base_ok_oil_r, hot_spot_rise_k=base_ok_hs_r)),
            ("top_oil_rise_k", dict(top_oil_temp_c=base_ok_oil_t, hot_spot_temp_c=base_ok_hs_t, top_oil_rise_k=self._bypass_meas_value(10**400, "K"), hot_spot_rise_k=base_ok_hs_r)),
            ("hot_spot_rise_k", dict(top_oil_temp_c=base_ok_oil_t, hot_spot_temp_c=base_ok_hs_t, top_oil_rise_k=base_ok_oil_r, hot_spot_rise_k=self._bypass_meas_value(-(10**400), "K"))),
        ]
        for label, prior_kw in prior_cases:
            prior = ThermalStateResult(is_computed=True, timestamp=self.t0, asset_id="TX-01", **prior_kw)
            res, issues = self.engine.analyze_batch(
                ThermalAnalysisInput(
                    asset_id="TX-01",
                    loading_results=[make_loading_record(1.0, self.t0)],
                    thermal_parameters=params,
                    insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                    thermal_model_standard=ThermalModelStandard.IEEE,
                    aging_standard=AgingStandardPreference.IEEE,
                    ambient_temperature_series=[30.0],
                    initial_prior_thermal_state=prior,
                    continuity_tolerance_seconds=7200.0,
                )
            )
            self.assertTrue(res[0].is_thermal_quarantined, msg=f"prior {label} must quarantine")
            self.assertIsNone(res[0].hot_spot_temp_c, msg=f"prior {label} must not contaminate")
            self.assertTrue(
                any(i.code == ERR_UNESTABLISHED_INITIAL_THERMAL_STATE and i.severity == IssueSeverity.CRITICAL for i in issues),
                msg=f"prior {label} expected critical rejection issue",
            )

    def test_d02_thermal_parameters_reject_oversized_ints_and_booleans_without_overflow_error(self):
        field_cases = [
            "rated_top_oil_rise_k",
            "rated_hot_spot_rise_k",
            "loss_ratio_r",
            "oil_exponent_x",
            "winding_exponent_y",
            "time_constant_oil_hours",
            "time_constant_winding_hours",
            "reference_life_hours",
        ]
        for fname in field_cases:
            for bad_val in (10**400, -(10**400), True):
                kw = {
                    "rated_top_oil_rise_k": make_provenanced_param("rated_top_oil_rise_k", 55.0, "K", asset_id="TX-01"),
                    "rated_hot_spot_rise_k": make_provenanced_param("rated_hot_spot_rise_k", 25.0, "K", asset_id="TX-01"),
                    "loss_ratio_r": make_provenanced_param("loss_ratio_r", 5.0, "", asset_id="TX-01"),
                    "oil_exponent_x": make_provenanced_param("oil_exponent_x", 0.8, "", asset_id="TX-01"),
                    "winding_exponent_y": make_provenanced_param("winding_exponent_y", 0.8, "", asset_id="TX-01"),
                    "time_constant_oil_hours": make_provenanced_param("time_constant_oil_hours", 3.0, "h", asset_id="TX-01"),
                    "time_constant_winding_hours": make_provenanced_param("time_constant_winding_hours", 0.1, "h", asset_id="TX-01"),
                    "reference_life_hours": make_provenanced_param("reference_life_hours", 180000.0, "h", asset_id="TX-01"),
                }
                kw[fname] = make_provenanced_param(fname, bad_val, "", asset_id="TX-01")
                params = ThermalModelParameters(**kw)
                res, issues = self.engine.analyze_batch(
                    ThermalAnalysisInput(
                        asset_id="TX-01",
                        loading_results=[make_loading_record(1.0, self.t0)],
                        thermal_parameters=params,
                        insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                        thermal_model_standard=ThermalModelStandard.IEEE,
                        aging_standard=AgingStandardPreference.IEEE,
                        ambient_temperature_series=[30.0],
                        measured_top_oil_series=[85.0],
                        measured_hot_spot_series=[110.0],
                        continuity_tolerance_seconds=7200.0,
                    )
                )
                self.assertEqual(len(res), 1)
                self.assertTrue(
                    any(
                        i.code == ERR_INVALID_PARAMETER_VALUE
                        and i.severity == IssueSeverity.CRITICAL
                        and i.field_name == fname
                        for i in issues
                    ),
                    msg=f"Expected ERR_INVALID_PARAMETER_VALUE for {fname}={type(bad_val).__name__}",
                )
                if fname == "reference_life_hours":
                    self.assertIsNone(res[0].loss_of_life_percent)

    def test_s15_thermal_output_units_canonical(self):
        from scientific.contracts.measurement import CANONICAL_UNITS

        params = make_valid_ieee_params(asset_id="TX-01")
        t1 = self.t0 + timedelta(hours=1)
        res, issues = self.engine.analyze_batch(
            ThermalAnalysisInput(
                asset_id="TX-01",
                loading_results=[make_loading_record(1.0, self.t0), make_loading_record(1.0, t1)],
                thermal_parameters=params,
                insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
                thermal_model_standard=ThermalModelStandard.IEEE,
                aging_standard=AgingStandardPreference.IEEE,
                ambient_temperature_series=[30.0, 30.0],
                measured_top_oil_series=[85.0, 85.0],
                measured_hot_spot_series=[110.0, 110.0],
                continuity_tolerance_seconds=7200.0,
            )
        )
        self.assertEqual(len(res), 2)
        for state in res:
            self.assertEqual(state.ambient_temp_c.unit, "degC")
            self.assertEqual(state.top_oil_temp_c.unit, "degC")
            self.assertEqual(state.hot_spot_temp_c.unit, "degC")
            self.assertEqual(state.top_oil_rise_k.unit, "K")
            self.assertEqual(state.hot_spot_rise_k.unit, "K")
            self.assertEqual(state.aging_acceleration_factor_faa.unit, "ratio")
            self.assertEqual(state.relative_ageing_rate_v.unit, "ratio")
            self.assertEqual(state.forward_interval_result.equivalent_aging_hours.unit, "hours")
            self.assertEqual(state.cumulative_aging_hours.unit, "hours")
            self.assertEqual(state.loss_of_life_percent.unit, "percent")
            for meas in (
                state.ambient_temp_c,
                state.top_oil_temp_c,
                state.hot_spot_temp_c,
                state.top_oil_rise_k,
                state.hot_spot_rise_k,
                state.aging_acceleration_factor_faa,
                state.relative_ageing_rate_v,
                state.forward_interval_result.equivalent_aging_hours,
                state.cumulative_aging_hours,
                state.loss_of_life_percent,
            ):
                self.assertIn(meas.unit, CANONICAL_UNITS)
        # Ensure K is strictly separated from absolute Celsius temperature
        self.assertEqual(CANONICAL_UNITS["K"].dimension, "temperature_difference")
        self.assertEqual(CANONICAL_UNITS["degC"].dimension, "temperature")


class TestStage44ThermalModeledReferences(unittest.TestCase):
    """Tests optional modeled-only reference fields on ThermalStateResult (zero extra solver pass)."""

    def setUp(self) -> None:
        self.engine = ThermalCalculationEngine()
        self.t0 = datetime(2026, 12, 25, 6, 0, 0, tzinfo=timezone.utc)
        self.t1 = self.t0 + timedelta(hours=1)
        self.t2 = self.t1 + timedelta(hours=1)
        self.t3 = self.t2 + timedelta(hours=1)
        self.params = make_valid_ieee_params("TX-01")

    def _run(self, loading, *, amb=None, oil=None, hs=None, prior=None, params="DEFAULT", tol=7200.0):
        inp = ThermalAnalysisInput(
            asset_id="TX-01",
            loading_results=loading,
            thermal_parameters=self.params if params == "DEFAULT" else params,
            insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
            thermal_model_standard=ThermalModelStandard.IEEE,
            aging_standard=AgingStandardPreference.IEEE,
            ambient_temperature_series=amb,
            measured_top_oil_series=oil,
            measured_hot_spot_series=hs,
            initial_prior_thermal_state=prior,
            continuity_tolerance_seconds=tol,
        )
        return self.engine.analyze_batch(inp)

    def test_01_measured_and_modeled_coexist_without_overwriting_measured(self) -> None:
        res, _ = self._run(
            [make_loading_record(1.0, self.t0), make_loading_record(1.2, self.t1)],
            amb=[30.0, 32.0],
            oil=[85.0, 99.0],
            hs=[110.0, 125.0],
        )
        # Step 0 has no prior state: modeled reference MUST be None (never copy raw sensor)
        self.assertEqual(res[0].top_oil_temp_c.value, 85.0)
        self.assertEqual(res[0].top_oil_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertIsNone(res[0].modeled_top_oil_temp_c)
        self.assertIsNone(res[0].modeled_hot_spot_temp_c)
        self.assertIsNone(res[0].modeled_reference_basis)

        # Step 1 preserves measured values unchanged AND exposes separate modeled reference
        self.assertEqual(res[1].top_oil_temp_c.value, 99.0)
        self.assertEqual(res[1].top_oil_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(res[1].hot_spot_temp_c.value, 125.0)
        self.assertEqual(res[1].hot_spot_temp_c.evidence, EvidenceClassification.MEASURED)

        self.assertIsNotNone(res[1].modeled_top_oil_temp_c)
        self.assertIsNotNone(res[1].modeled_top_oil_rise_k)
        self.assertIsNotNone(res[1].modeled_hot_spot_temp_c)
        self.assertIsNotNone(res[1].modeled_hot_spot_rise_k)
        self.assertEqual(res[1].modeled_top_oil_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertEqual(res[1].modeled_hot_spot_temp_c.evidence, EvidenceClassification.MODELED)
        self.assertNotAlmostEqual(res[1].modeled_top_oil_temp_c.value, 99.0)
        self.assertNotAlmostEqual(res[1].modeled_hot_spot_temp_c.value, 125.0)
        self.assertEqual(res[1].modeled_reference_basis, "ONE_STEP_AHEAD_PRIOR_STATE")
        self.assertIn("teacher-forced", res[1].calculation_provenance["modeled_reference_limitation"])
        # Modeled hot spot must equal modeled top oil + modeled hot spot rise (no sensor leakage)
        self.assertAlmostEqual(
            res[1].modeled_hot_spot_temp_c.value,
            res[1].modeled_top_oil_temp_c.value + res[1].modeled_hot_spot_rise_k.value,
            places=9,
        )

    def test_02_valid_prior_state_populates_step_0_modeled_reference(self) -> None:
        prior = ThermalStateResult(
            is_computed=True,
            timestamp=self.t0,
            asset_id="TX-01",
            top_oil_rise_k=Measurement(50.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
            hot_spot_rise_k=Measurement(20.0, "K", EvidenceClassification.MODELED, MeasurementQuality.GOOD, self.t0),
        )
        res, _ = self._run(
            [make_loading_record(1.0, self.t0)],
            amb=[30.0],
            oil=[92.0],
            hs=[118.0],
            prior=prior,
        )
        self.assertEqual(res[0].top_oil_temp_c.value, 92.0)
        self.assertEqual(res[0].top_oil_temp_c.evidence, EvidenceClassification.MEASURED)
        self.assertAlmostEqual(res[0].modeled_top_oil_temp_c.value, 80.0, places=9)
        self.assertAlmostEqual(res[0].modeled_hot_spot_temp_c.value, 100.0, places=9)
        self.assertEqual(res[0].modeled_reference_basis, "ONE_STEP_AHEAD_PRIOR_STATE")

    def test_03_missing_ambient_invalid_params_quarantine_and_continuity_break(self) -> None:
        # Missing ambient at step 1 -> modeled fields must be None
        res_amb, _ = self._run(
            [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)],
            amb=[30.0, None],
            oil=[85.0, 90.0],
            hs=[110.0, 115.0],
        )
        self.assertIsNone(res_amb[1].modeled_top_oil_temp_c)
        self.assertIsNone(res_amb[1].modeled_hot_spot_temp_c)
        self.assertIsNone(res_amb[1].modeled_reference_basis)

        # Invalid/missing thermal parameters -> modeled fields must be None
        res_nop, _ = self._run(
            [make_loading_record(1.0, self.t0), make_loading_record(1.0, self.t1)],
            amb=[30.0, 30.0],
            oil=[85.0, 90.0],
            hs=[110.0, 115.0],
            params=None,
        )
        for s in res_nop:
            self.assertIsNone(s.modeled_top_oil_temp_c)
            self.assertIsNone(s.modeled_hot_spot_temp_c)
            self.assertIsNone(s.modeled_reference_basis)

        # Continuity break (gap > tol) -> post-gap step has NO modeled reference even with sensors
        t_gap = self.t0 + timedelta(hours=5)
        res_gap, _ = self._run(
            [make_loading_record(1.0, self.t0), make_loading_record(1.0, t_gap)],
            amb=[30.0, 30.0],
            oil=[85.0, 90.0],
            hs=[110.0, 115.0],
            tol=3600.0,
        )
        self.assertIsNone(res_gap[1].modeled_top_oil_temp_c)
        self.assertIsNone(res_gap[1].modeled_hot_spot_temp_c)
        self.assertIsNone(res_gap[1].modeled_reference_basis)

        # Quarantined overflow step -> modeled fields cleared to None
        res_ov, _ = self._run(
            [make_loading_record(1e200, self.t0), make_loading_record(1.0, self.t1)],
            amb=[30.0, 30.0],
            oil=[85.0, 90.0],
            hs=[110.0, 115.0],
        )
        self.assertTrue(res_ov[0].is_thermal_quarantined)
        self.assertIsNone(res_ov[0].modeled_top_oil_temp_c)
        self.assertIsNone(res_ov[1].modeled_top_oil_temp_c)
        self.assertIsNone(res_ov[1].modeled_reference_basis)

    def test_04_no_additional_solver_pass(self) -> None:
        from unittest.mock import patch
        import scientific.thermal.engine as thermal_engine_mod

        orig_solver = thermal_engine_mod.solve_exponential_recurrence
        call_count = 0

        def counting_solver(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return orig_solver(*args, **kwargs)

        with patch.object(thermal_engine_mod, "solve_exponential_recurrence", side_effect=counting_solver):
            res, _ = self._run(
                [
                    make_loading_record(1.0, self.t0),
                    make_loading_record(1.1, self.t1),
                    make_loading_record(0.9, self.t2),
                ],
                amb=[30.0, 31.0, 30.5],
                oil=[85.0, 88.0, 86.0],
                hs=[110.0, 114.0, 111.0],
            )
        # 3 samples -> 2 transitions * (top-oil + hot-spot) = exactly 4 solver calls (zero extra pass)
        self.assertEqual(call_count, 4)
        self.assertIsNotNone(res[1].modeled_top_oil_temp_c)
        self.assertIsNotNone(res[2].modeled_hot_spot_temp_c)

    def test_05_serialization_compatibility_with_modeled_fields(self) -> None:
        import json
        from scientific.contracts import ProvenanceMetadata, ScientificRunResult, ValidationSummary

        res, _ = self._run(
            [make_loading_record(1.0, self.t0), make_loading_record(1.1, self.t1)],
            amb=[30.0, 31.0],
            oil=[85.0, 90.0],
            hs=[110.0, 115.0],
        )
        run = ScientificRunResult(
            run_id="run-th-mod-01",
            asset_id="TX-01",
            time_window_start=self.t0,
            time_window_end=self.t1,
            pipeline_version="0.2.0-step1",
            provenance=ProvenanceMetadata("0.2.0-step1", self.t1, "a" * 64, "TX-01"),
            validation_summary=ValidationSummary(2, 2, 0, 0, 0, 0),
            thermal_state=res[1],
        )
        d = run.to_dict()
        json.dumps(d, allow_nan=False)
        self.assertEqual(d["thermal_state"]["top_oil_temp_c"]["value"], 90.0)
        self.assertEqual(d["thermal_state"]["top_oil_temp_c"]["evidence"], "MEASURED")
        self.assertEqual(d["thermal_state"]["modeled_top_oil_temp_c"]["evidence"], "MODELED")
        self.assertEqual(d["thermal_state"]["modeled_reference_basis"], "ONE_STEP_AHEAD_PRIOR_STATE")


if __name__ == "__main__":
    unittest.main()
