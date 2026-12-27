"""
GridPulse — Deterministic Synthetic Scenario Catalog (Stage 7C.1)

Contains 41 reproducible synthetic distribution transformer scenarios across
7 categories:
  1. NORMAL_OPERATION     (4)
  2. LOADING_AND_OVERLOAD (5)
  3. PHASE_IMBALANCE      (4)
  4. THERMAL_BEHAVIOR     (6)
  5. TELEMETRY_INTEGRITY  (8)
  6. ANOMALY_DETECTION    (7)  — M1 through M7
  7. DECISION_SUPPORT     (7)

IMPORTANT:
- Every threshold configured here is an explicit SYNTHETIC ENGINEERING TEST
  ASSUMPTION, never a universal transformer standard limit.
- Synthetic validation is NOT field validation.
"""

from datetime import datetime, timedelta, timezone
import math
from typing import Dict, List, Optional, Tuple

from scientific.anomaly.contracts import (
    AnomalyBaselineSpec,
    AnomalyDetectionConfig,
    BaselineDetectorConfig,
    ConsistencyDetectorConfig,
    DriftDetectorConfig,
    ExcursionDetectorConfig,
    FeatureBaselineStats,
    RateLimitRule,
    RateOfChangeDetectorConfig,
    TelemetryIntegrityConfig,
    ThermalResidualConfig,
)
from scientific.contracts.enums import (
    AnomalyCategory,
    DetectorMethodType,
    EvaluationStatus,
    EvidenceClassification,
    MeasurementQuality,
    ParameterSourceClass,
)
from scientific.decisions.contracts import (
    DecisionPolicyConfig,
    OperationalContext,
    RecommendationActionType,
    RecommendationPriorityBand,
)
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.scenarios.contracts import (
    BehaviorClassification,
    ScenarioCategory,
    ScenarioExpectation,
    SyntheticScenario,
)
from scientific.scenarios.generators import (
    DEFAULT_EXECUTION_TS,
    DEFAULT_START_TS,
    STANDARD_SENSOR_IDS,
    STANDARD_UNITS,
    build_regular_batch,
    make_synthetic_asset_spec,
    make_synthetic_thermal_config,
    make_three_phase_readings,
)

_ALL_SENSOR_IDS: Tuple[str, ...] = tuple(STANDARD_SENSOR_IDS.values())
_DEFAULT_LIMITATION = (
    "Synthetic telemetry fixture only; does not validate real transformer behavior, "
    "sensor accuracy, or failure modes."
)


def _synth_policy(
    *,
    policy_id: str = "SYNTH-POLICY-7C",
    allow_maintenance_review: bool = False,
    enabled_actions: Optional[Tuple[RecommendationActionType, ...]] = None,
) -> DecisionPolicyConfig:
    return DecisionPolicyConfig(
        policy_id=policy_id,
        policy_version="1.0.0",
        policy_provenance="SYNTHETIC_STAGE7C_TEST_ASSUMPTION",
        enabled_actions=enabled_actions or tuple(RecommendationActionType),
        min_persistence_seconds_for_engineering_review=300.0,
        min_corroborating_signals_for_inspection=2,
        min_corroborating_signals_for_maintenance_review=2,
        allow_maintenance_review=allow_maintenance_review,
        require_operational_context_for_maintenance_review=True,
        is_synthetic_preset=True,
    )


def _synth_op_ctx(
    *,
    criticality: str = "HIGH",
    has_history: bool = True,
) -> OperationalContext:
    return OperationalContext(
        asset_criticality=criticality,
        criticality_source="synthetic_stage7c_assumption",
        has_maintenance_history=has_history,
        last_inspection_utc=datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc),
        last_maintenance_utc=datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
        is_synthetic=True,
    )


def _make_base_scenario(
    scenario_id: str,
    name: str,
    description: str,
    category: ScenarioCategory,
    sample_count: int,
    build_input,
    expectation: ScenarioExpectation,
    *,
    asset_id: Optional[str] = None,
    interval_seconds: float = 300.0,
    seed: Optional[int] = None,
    generation_params: Optional[Dict[str, object]] = None,
    assumption_notes: Tuple[str, ...] = (),
    known_limitations: Tuple[str, ...] = (),
    units_override: Optional[Dict[str, str]] = None,
    sensor_ids: Tuple[str, ...] = _ALL_SENSOR_IDS,
    has_asset_spec: bool = True,
) -> SyntheticScenario:
    spec = make_synthetic_asset_spec(asset_id or f"TX-{scenario_id}") if has_asset_spec else None
    return SyntheticScenario(
        scenario_id=scenario_id,
        name=name,
        description=description,
        category=category,
        asset_spec=spec,
        nominal_interval_seconds=interval_seconds,
        start_timestamp=DEFAULT_START_TS,
        execution_timestamp=DEFAULT_EXECUTION_TS,
        sample_count=sample_count,
        units_declared=dict(units_override or STANDARD_UNITS),
        sensor_ids=sensor_ids,
        build_input=build_input,
        expectation=expectation,
        seed=seed,
        generation_params=dict(generation_params or {}),
        assumption_notes=assumption_notes + ("All thresholds are synthetic test assumptions.",),
        known_limitations=(_DEFAULT_LIMITATION,) + known_limitations,
    )


def _build_all_scenarios() -> Tuple[SyntheticScenario, ...]:
    scenarios: List[SyntheticScenario] = []

    # ======================================================================
    # 1. NORMAL OPERATING CONDITIONS (4)
    # ======================================================================
    def _norm01():
        aid = "TX-SC-NORM-01"
        spec = make_synthetic_asset_spec(aid)
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): 48.0 for i in range(12)}
        hs_map = {DEFAULT_START_TS: 60.0}
        batch = build_regular_batch(asset_id=aid, sample_count=12, current_profile=[360.0] * 12)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-NORM-01",
        "Stable Balanced Loading",
        "Steady 3-phase nominal loading (~0.50 pu on 500 kVA) at 300s interval.",
        ScenarioCategory.NORMAL_OPERATION,
        12,
        _norm01,
        ScenarioExpectation(
            expect_min_records=12,
            expect_has_critical_issues=False,
            expect_no_overload_cycles=True,
            expect_thermal_available=True,
            expect_evidence_present=(EvidenceClassification.MEASURED, EvidenceClassification.CALCULATED),
            expect_quality_present=(MeasurementQuality.GOOD,),
            expect_csv_roundtrip=True,
        ),
        generation_params={"i_phase_a": 360.0, "v_phase_v": 230.0},
    ))

    def _norm02():
        aid = "TX-SC-NORM-02"
        spec = make_synthetic_asset_spec(aid)
        n = 24
        curr = [300.0 + 120.0 * math.sin(math.pi * i / (n - 1)) for i in range(n)]
        amb = [26.0 + 6.0 * math.sin(math.pi * i / (n - 1)) for i in range(n)]
        batch = build_regular_batch(
            asset_id=aid,
            sample_count=n,
            current_profile=curr,
            ambient_profile=amb,
            seed=7002,
            voltage_jitter_v=0.4,
        )
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): 46.0 + 10.0 * math.sin(math.pi * i / (n - 1)) for i in range(n)}
        hs_map = {DEFAULT_START_TS: 58.0}
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-NORM-02",
        "Gradual Diurnal Loading Variation",
        "Smooth sinusoidal loading and ambient variation with explicit seeded jitter.",
        ScenarioCategory.NORMAL_OPERATION,
        24,
        _norm02,
        ScenarioExpectation(
            expect_min_records=24,
            expect_has_critical_issues=False,
            expect_no_overload_cycles=True,
            expect_thermal_available=True,
            expect_csv_roundtrip=True,
        ),
        seed=7002,
        generation_params={"voltage_jitter_v": 0.4, "waveform": "half_sine"},
    ))

    def _norm03():
        aid = "TX-SC-NORM-03"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(
            asset_id=aid,
            sample_count=12,
            current_profile=[350.0] * 12,
            phase_i_multipliers=(0.94, 1.00, 1.06),
        )
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-NORM-03",
        "Legitimate Asymmetric Phase Loading",
        "Mildly asymmetric but steady three-phase currents within rating.",
        ScenarioCategory.NORMAL_OPERATION,
        12,
        _norm03,
        ScenarioExpectation(
            expect_min_records=12,
            expect_has_critical_issues=False,
            expect_no_overload_cycles=True,
            expect_csv_roundtrip=True,
        ),
        generation_params={"phase_i_multipliers": [0.94, 1.0, 1.06]},
    ))

    def _norm04():
        aid = "TX-SC-NORM-04"
        spec = make_synthetic_asset_spec(aid)
        oil_map = {DEFAULT_START_TS + timedelta(seconds=900 * i): 48.0 for i in range(12)}
        hs_map = {DEFAULT_START_TS: 60.0}
        batch = build_regular_batch(asset_id=aid, sample_count=12, interval_seconds=900.0)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-NORM-04",
        "15-Minute Sampling Interval",
        "Balanced nominal operation sampled at 900s interval.",
        ScenarioCategory.NORMAL_OPERATION,
        12,
        _norm04,
        ScenarioExpectation(
            expect_min_records=12,
            expect_has_critical_issues=False,
            expect_no_overload_cycles=True,
            expect_thermal_available=True,
            expect_csv_roundtrip=True,
        ),
        interval_seconds=900.0,
    ))

    # ======================================================================
    # 2. LOADING AND OVERLOAD CONDITIONS (5)
    # ======================================================================
    def _load01():
        aid = "TX-SC-LOAD-01"
        spec = make_synthetic_asset_spec(aid)
        curr = [300.0 + 30.0 * i for i in range(15)]  # 300 -> 720 A (~0.41 -> 0.99 pu)
        batch = build_regular_batch(asset_id=aid, sample_count=15, current_profile=curr)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-LOAD-01",
        "Increasing Loading Below Continuous Limit",
        "Monotonically ramping current approaching but remaining below 1.0 pu.",
        ScenarioCategory.LOADING_AND_OVERLOAD,
        15,
        _load01,
        ScenarioExpectation(
            expect_min_records=15,
            expect_has_critical_issues=False,
            expect_no_overload_cycles=True,
        ),
    ))

    def _load02():
        aid = "TX-SC-LOAD-02"
        spec = make_synthetic_asset_spec(aid)
        curr = [400.0, 420.0] + [850.0] * 10  # ~1.17 pu sustained overload
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): 55.0 + 2.0 * i for i in range(12)}
        hs_map = {DEFAULT_START_TS: 68.0}
        batch = build_regular_batch(asset_id=aid, sample_count=12, current_profile=curr)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-LOAD-02",
        "Sustained Overload Cycle",
        "Ten consecutive intervals above synthetic continuous loading limit (1.0 pu) with initialized thermal state.",
        ScenarioCategory.LOADING_AND_OVERLOAD,
        12,
        _load02,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_min_records=12,
            expect_min_overload_cycles=1,
            expect_has_critical_issues=False,
            expect_stage_statuses={"loading": "COMPLETED"},
            expect_thermal_available=True,
            expect_min_non_quarantined_thermal=1,
        ),
    ))

    def _load03():
        aid = "TX-SC-LOAD-03"
        spec = make_synthetic_asset_spec(aid)
        curr = [400.0] * 5 + [820.0] + [400.0] * 6  # single-interval spike
        batch = build_regular_batch(asset_id=aid, sample_count=12, current_profile=curr)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-LOAD-03",
        "Short-Duration Overload Spike",
        "Single 300s interval above 1.0 pu followed immediately by nominal load.",
        ScenarioCategory.LOADING_AND_OVERLOAD,
        12,
        _load03,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_min_records=12,
            expect_min_overload_cycles=1,
        ),
    ))

    def _load04():
        aid = "TX-SC-LOAD-04"
        spec = make_synthetic_asset_spec(aid)
        curr = [400.0, 420.0, 820.0, 840.0, 830.0, 450.0, 410.0, 400.0]
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): v for i, v in enumerate([52.0, 53.0, 58.0, 63.0, 67.0, 65.0, 62.0, 60.0])}
        hs_map = {DEFAULT_START_TS: 64.0}
        batch = build_regular_batch(asset_id=aid, sample_count=8, current_profile=curr)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-LOAD-04",
        "Overload and Recovery",
        "Three overloaded intervals followed by recovery below continuous loading limit with initialized thermal state.",
        ScenarioCategory.LOADING_AND_OVERLOAD,
        8,
        _load04,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_min_records=8,
            expect_min_overload_cycles=1,
            expect_has_critical_issues=False,
            expect_stage_statuses={"loading": "COMPLETED"},
            expect_thermal_available=True,
            expect_min_non_quarantined_thermal=1,
        ),
    ))

    def _load05():
        aid = "TX-SC-LOAD-05"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(
            asset_id=aid,
            sample_count=6,
            include_power=False,
            phase_i_multipliers=(1.0, 1.0, 1.0),
        )
        # Drop current readings completely so loading cannot be calculated from P/Q/S or I
        records = [
            RawTelemetryRecord(
                asset_id=aid,
                timestamp=r.timestamp,
                readings=[rd for rd in r.readings if not rd.channel_tag.startswith("current_")],
            )
            for r in batch.records
        ]
        return (
            RawTelemetryBatch(asset_id=aid, nominal_interval_seconds=300.0, records=records),
            ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec),
        )

    scenarios.append(_make_base_scenario(
        "SC-LOAD-05",
        "Incomplete Loading Observations",
        "Voltage and frequency only (no currents/powers); pipeline must not fabricate loading.",
        ScenarioCategory.LOADING_AND_OVERLOAD,
        6,
        _load05,
        ScenarioExpectation(
            expect_min_records=6,
            expect_no_overload_cycles=True,
            expect_all_loading_missing=True,
            expect_stage_statuses={"loading": "FAILED_CLOSED"},
        ),
    ))

    # ======================================================================
    # 3. PHASE IMBALANCE (4)
    # ======================================================================
    def _imb01():
        aid = "TX-SC-IMB-01"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(asset_id=aid, sample_count=10, phase_i_multipliers=(1.0, 1.0, 1.0))
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-IMB-01",
        "Balanced Three-Phase Operation",
        "Identical per-phase voltages and currents across all 10 records.",
        ScenarioCategory.PHASE_IMBALANCE,
        10,
        _imb01,
        ScenarioExpectation(
            expect_min_records=10,
            expect_has_critical_issues=False,
            expect_cmur_valid_count=10,
            expect_cmur_max_value=0.0,
        ),
    ))

    def _imb02():
        aid = "TX-SC-IMB-02"
        spec = make_synthetic_asset_spec(aid)
        records = []
        for i in range(10):
            ts = DEFAULT_START_TS + timedelta(minutes=5 * i)
            skew = 0.02 * i
            records.append(RawTelemetryRecord(
                asset_id=aid,
                timestamp=ts,
                readings=make_three_phase_readings(
                    ts=ts,
                    i_a=360.0 * (1.0 + skew),
                    i_b=360.0,
                    i_c=360.0 * (1.0 - skew),
                ),
            ))
        return (
            RawTelemetryBatch(asset_id=aid, nominal_interval_seconds=300.0, records=records),
            ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec),
        )

    scenarios.append(_make_base_scenario(
        "SC-IMB-02",
        "Increasing Phase Imbalance",
        "Progressive current skew across phases A and C over 10 intervals.",
        ScenarioCategory.PHASE_IMBALANCE,
        10,
        _imb02,
        ScenarioExpectation(
            expect_min_records=10,
            expect_has_critical_issues=False,
            expect_cmur_valid_count=10,
            expect_cmur_strictly_increasing=True,
            expect_issue_codes_present=("WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT",),
        ),
    ))

    def _imb03():
        aid = "TX-SC-IMB-03"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(asset_id=aid, sample_count=12, phase_i_multipliers=(1.25, 0.95, 0.80))
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-IMB-03",
        "Persistent Phase Imbalance",
        "Sustained heavy phase-A current imbalance (1.25 / 0.95 / 0.80) across 12 records.",
        ScenarioCategory.PHASE_IMBALANCE,
        12,
        _imb03,
        ScenarioExpectation(
            expect_min_records=12,
            expect_has_critical_issues=False,
            expect_cmur_valid_count=12,
            expect_cmur_min_value=20.0,
            expect_issue_codes_present=("WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT",),
        ),
    ))

    def _imb04():
        aid = "TX-SC-IMB-04"
        spec = make_synthetic_asset_spec(aid)
        records = []
        for i in range(6):
            ts = DEFAULT_START_TS + timedelta(minutes=5 * i)
            records.append(RawTelemetryRecord(
                asset_id=aid,
                timestamp=ts,
                readings=make_three_phase_readings(ts=ts, i_c=None, include_power=False),
            ))
        return (
            RawTelemetryBatch(asset_id=aid, nominal_interval_seconds=300.0, records=records),
            ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec),
        )

    scenarios.append(_make_base_scenario(
        "SC-IMB-04",
        "Missing Phase C Current",
        "Phase C current absent; system must not fabricate phase C or claim full 3-phase balance.",
        ScenarioCategory.PHASE_IMBALANCE,
        6,
        _imb04,
        ScenarioExpectation(
            expect_min_records=6,
            expect_cmur_valid_count=0,
            expect_issue_codes_present=("ERR_INCOMPLETE_THREE_PHASE_TELEMETRY",),
            expect_stage_statuses={"loading": "FAILED_CLOSED"},
        ),
    ))

    # ======================================================================
    # 4. THERMAL BEHAVIOR (6)
    # ======================================================================
    def _thm01():
        aid = "TX-SC-THM-01"
        spec = make_synthetic_asset_spec(aid)
        curr = [400.0 + 20.0 * i for i in range(12)]
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): 48.0 + 0.8 * i for i in range(12)}
        batch = build_regular_batch(asset_id=aid, sample_count=12, current_profile=curr, include_ambient=True)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-THM-01",
        "Normal Modeled Thermal Progression",
        "Ambient temperature and initial oil state supplied; thermal ODE computes modeled reference cleanly.",
        ScenarioCategory.THERMAL_BEHAVIOR,
        12,
        _thm01,
        ScenarioExpectation(
            expect_min_records=12,
            expect_thermal_available=True,
            expect_thermal_modeled_available=True,
            expect_evidence_present=(EvidenceClassification.MODELED,),
        ),
    ))

    def _thm02():
        aid = "TX-SC-THM-02"
        spec = make_synthetic_asset_spec(aid)
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): 78.0 + 1.5 * i for i in range(10)}
        batch = build_regular_batch(asset_id=aid, sample_count=10, current_profile=[700.0] * 10)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map),
        )

    scenarios.append(_make_base_scenario(
        "SC-THM-02",
        "Elevated Measured Top-Oil Temperature",
        "High measured top-oil sidecar profile (78 -> 91.5 C) preserved alongside modeled state.",
        ScenarioCategory.THERMAL_BEHAVIOR,
        10,
        _thm02,
        ScenarioExpectation(
            expect_min_records=10,
            expect_thermal_available=True,
            expect_thermal_modeled_available=True,
            expect_evidence_present=(EvidenceClassification.MEASURED, EvidenceClassification.MODELED),
        ),
    ))

    def _thm03():
        aid = "TX-SC-THM-03"
        spec = make_synthetic_asset_spec(aid)
        oil_vals = [55.0, 56.0, 72.0, 90.0, 108.0, 118.0, 120.0, 121.0]
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): v for i, v in enumerate(oil_vals)}
        hs_map = {DEFAULT_START_TS: 65.0}
        batch = build_regular_batch(asset_id=aid, sample_count=8, current_profile=[360.0] * 8)
        anom = AnomalyDetectionConfig(
            enable_m4_thermal_residual=True,
            m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, min_consecutive_samples=2),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
            anomaly_config=anom,
        )

    scenarios.append(_make_base_scenario(
        "SC-THM-03",
        "Measured vs Modeled Thermal Disagreement",
        "Step jump in measured top-oil against steady load; triggers M4 residual detection.",
        ScenarioCategory.THERMAL_BEHAVIOR,
        8,
        _thm03,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_min_records=8,
            expect_thermal_available=True,
            expect_thermal_modeled_available=True,
            expect_anomaly_detected=True,
            expect_detector_statuses={"M4_THERMAL_RESIDUAL": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.HYBRID_PHYSICS_STATISTICAL,),
        ),
    ))

    def _thm04():
        aid = "TX-SC-THM-04"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(asset_id=aid, sample_count=6, include_ambient=False)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-THM-04",
        "Missing Thermal Inputs (No Ambient Temp or Thermal Config)",
        "Neither ambient temperature nor thermal_config supplied; thermal stage is skipped without inventing inputs.",
        ScenarioCategory.THERMAL_BEHAVIOR,
        6,
        _thm04,
        ScenarioExpectation(
            expect_min_records=6,
            expect_thermal_available=False,
            expect_stage_statuses={"thermal": "SKIPPED_MISSING_CONFIG"},
            expect_issue_codes_present=("INFO_STAGE_SKIPPED",),
        ),
    ))

    def _thm05():
        aid = "TX-SC-THM-05"
        batch = build_regular_batch(asset_id=aid, sample_count=6, include_ambient=True)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=None)

    scenarios.append(_make_base_scenario(
        "SC-THM-05",
        "Unavailable Modeled Reference (No Asset Spec)",
        "No TransformerAssetSpec provided; thermal & loading modeling cannot proceed.",
        ScenarioCategory.THERMAL_BEHAVIOR,
        6,
        _thm05,
        ScenarioExpectation(expect_min_records=6, expect_thermal_modeled_available=False),
        has_asset_spec=False,
    ))

    def _thm06():
        aid = "TX-SC-THM-06"
        spec = make_synthetic_asset_spec(aid)
        amb = [30.0, 31.0, 999.0, 31.5, 32.0, 32.0]  # 999 C violates sanity limit
        batch = build_regular_batch(asset_id=aid, sample_count=6, ambient_profile=amb)
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid),
        )

    scenarios.append(_make_base_scenario(
        "SC-THM-06",
        "Out-of-Range Measured Temperature",
        "Extreme 999 C ambient temperature spike flagged ERR_SANITY_LIMIT_EXCEEDED by validation.",
        ScenarioCategory.THERMAL_BEHAVIOR,
        6,
        _thm06,
        ScenarioExpectation(
            expect_min_records=6,
            expect_issue_codes_present=("ERR_SANITY_LIMIT_EXCEEDED",),
        ),
    ))

    # ======================================================================
    # 5. TELEMETRY INTEGRITY (8)
    # ======================================================================
    def _int01():
        aid = "TX-SC-INT-01"
        spec = make_synthetic_asset_spec(aid)
        records = []
        for idx, minute_off in enumerate((0, 5, 10, 40, 45, 50)):  # 30-min gap
            ts = DEFAULT_START_TS + timedelta(minutes=minute_off)
            records.append(RawTelemetryRecord(asset_id=aid, timestamp=ts, readings=make_three_phase_readings(ts=ts)))
        anom = AnomalyDetectionConfig(enable_m5_telemetry_integrity=True, m5_config=TelemetryIntegrityConfig())
        return (
            RawTelemetryBatch(asset_id=aid, nominal_interval_seconds=300.0, records=records),
            ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec, anomaly_config=anom),
        )

    scenarios.append(_make_base_scenario(
        "SC-INT-01",
        "Missing Interval Gap",
        "30-minute gap in 300s telemetry flagged by integrity checks without interpolating fake rows.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        6,
        _int01,
        ScenarioExpectation(
            expect_min_records=6,
            expect_anomaly_detected=False,
            expect_detector_statuses={"M5_TELEMETRY_INTEGRITY": EvaluationStatus.EVALUATED},
        ),
    ))

    def _int02():
        aid = "TX-SC-INT-02"
        spec = make_synthetic_asset_spec(aid)
        ts0 = DEFAULT_START_TS
        ts1 = DEFAULT_START_TS + timedelta(minutes=5)
        records = [
            RawTelemetryRecord(asset_id=aid, timestamp=ts0, readings=make_three_phase_readings(ts=ts0)),
            RawTelemetryRecord(asset_id=aid, timestamp=ts0, readings=make_three_phase_readings(ts=ts0, v_a=231.0)),
            RawTelemetryRecord(asset_id=aid, timestamp=ts1, readings=make_three_phase_readings(ts=ts1)),
        ]
        return (
            RawTelemetryBatch(asset_id=aid, nominal_interval_seconds=300.0, records=records),
            ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec),
        )

    scenarios.append(_make_base_scenario(
        "SC-INT-02",
        "Duplicate Timestamps",
        "Two records share the exact same UTC timestamp with conflicting voltage_a values.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        3,
        _int02,
        ScenarioExpectation(expect_issue_codes_present=("WARN_DUPLICATE_CONFLICTING",)),
    ))

    def _int03():
        aid = "TX-SC-INT-03"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(asset_id=aid, sample_count=15, current_profile=[400.0] * 15, voltage_profile=[230.0] * 15)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-INT-03",
        "Flatline Observations",
        "Identical repeated sensor readings across 15 intervals exercising flatline detection.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        15,
        _int03,
        ScenarioExpectation(
            expect_min_records=15,
            expect_issue_codes_present=("WARN_FLATLINE_DETECTED",),
            expect_quality_present=(MeasurementQuality.SUSPECT,),
        ),
    ))

    def _int04():
        aid = "TX-SC-INT-04"
        spec = make_synthetic_asset_spec(aid)
        offsets = (0, 10, 5, 15, 20)
        records = [
            RawTelemetryRecord(
                asset_id=aid,
                timestamp=DEFAULT_START_TS + timedelta(minutes=m),
                readings=make_three_phase_readings(ts=DEFAULT_START_TS + timedelta(minutes=m)),
            )
            for m in offsets
        ]
        return (
            RawTelemetryBatch(asset_id=aid, nominal_interval_seconds=300.0, records=records),
            ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec),
        )

    scenarios.append(_make_base_scenario(
        "SC-INT-04",
        "Out-of-Order Timestamps",
        "Records delivered out of chronological order; validator emits warning and orders output chronologically.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        5,
        _int04,
        ScenarioExpectation(
            expect_min_records=5,
            expect_issue_codes_present=("WARN_TIMESTAMP_OUT_OF_ORDER",),
            expect_chronologically_sorted_output=True,
        ),
    ))

    def _int05():
        aid = "TX-SC-INT-05"
        spec = make_synthetic_asset_spec(aid)
        flags = {1: {"voltage_a": "BAD"}, 2: {"current_a": "SUSPECT"}}
        batch = build_regular_batch(asset_id=aid, sample_count=5, status_flags_by_index=flags)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-INT-05",
        "Invalid Raw Quality Flags",
        "Raw status flags BAD and SUSPECT propagate into MeasurementQuality without upgrade.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        5,
        _int05,
        ScenarioExpectation(
            expect_min_records=5,
            expect_quality_present=(MeasurementQuality.BAD, MeasurementQuality.SUSPECT),
        ),
    ))

    def _int06():
        aid = "TX-SC-INT-06"
        spec = make_synthetic_asset_spec(aid)
        payload = {
            "asset_id": aid,
            "nominal_interval_seconds": 300.0,
            "records": [
                {
                    "timestamp": DEFAULT_START_TS.isoformat(),
                    "asset_id": aid,
                    "readings": [
                        {"channel_tag": "voltage_a", "raw_value": "not-a-number", "source_unit": "V"},
                        {"channel_tag": "current_a", "raw_value": 100.0, "source_unit": "A"},
                    ],
                },
                {
                    "timestamp": (DEFAULT_START_TS + timedelta(minutes=5)).isoformat(),
                    "asset_id": aid,
                    "readings": [
                        {"channel_tag": "voltage_a", "raw_value": 230.0, "source_unit": "V"},
                        {"channel_tag": "current_a", "raw_value": 100.0, "source_unit": "A"},
                    ],
                },
            ],
        }
        return payload, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-INT-06",
        "Invalid Numeric Value in Raw Dict",
        "Non-numeric string in raw telemetry JSON payload rejected with structured issue.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        2,
        _int06,
        ScenarioExpectation(expect_has_critical_issues=True),
    ))

    def _int07():
        aid = "TX-SC-INT-07"
        spec = make_synthetic_asset_spec("TX-OTHER-ASSET")
        batch = build_regular_batch(asset_id=aid, sample_count=3)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-INT-07",
        "Asset Identity Mismatch (Fail-Closed)",
        "Telemetry asset_id differs from TransformerAssetSpec.asset_id; pipeline must fail closed.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        3,
        _int07,
        ScenarioExpectation(
            expect_fail_closed=True,
            expect_has_critical_issues=True,
            expect_issue_codes_present=("ERR_ASSET_ID_MISMATCH",),
        ),
    ))

    def _int08():
        aid = "TX-SC-INT-08"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(asset_id=aid, sample_count=6, include_sensor_ids=False)
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

    scenarios.append(_make_base_scenario(
        "SC-INT-08",
        "Missing Sensor Provenance",
        "All readings omit sensor_id; pipeline must preserve sensor_id=None without fabricating IDs.",
        ScenarioCategory.TELEMETRY_INTEGRITY,
        6,
        _int08,
        ScenarioExpectation(
            expect_min_records=6,
            expect_has_critical_issues=False,
            expect_all_sensor_ids_none=True,
        ),
        sensor_ids=(),
    ))

    # ======================================================================
    # 6. ANOMALY BEHAVIOR M1–M7 (7)
    # ======================================================================
    def _anom01():
        aid = "TX-SC-ANOM-01"
        spec = make_synthetic_asset_spec(aid)
        volts = [230.0, 230.0, 195.0, 192.0, 194.0, 230.0, 230.0, 230.0]
        batch = build_regular_batch(asset_id=aid, sample_count=8, voltage_profile=volts)
        anom = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(
                min_persistence_duration_seconds=300.0,
                min_consecutive_samples=2,
                voltage_lower_pu=0.90,
                voltage_upper_pu=1.10,
            ),
        )
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec, anomaly_config=anom)

    scenarios.append(_make_base_scenario(
        "SC-ANOM-01",
        "M1 Voltage Under-Excursion",
        "Persistent under-voltage excursion below synthetic 0.90 pu threshold.",
        ScenarioCategory.ANOMALY_DETECTION,
        8,
        _anom01,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_anomaly_detected=True,
            expect_detector_statuses={"M1_EXCURSION": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.DETERMINISTIC,),
        ),
    ))

    def _anom02():
        aid = "TX-SC-ANOM-02"
        spec = make_synthetic_asset_spec(aid)
        curr = [200.0, 210.0, 900.0, 910.0, 220.0, 210.0]
        batch = build_regular_batch(asset_id=aid, sample_count=6, current_profile=curr)
        anom = AnomalyDetectionConfig(
            enable_m2_rate_of_change=True,
            m2_config=RateOfChangeDetectorConfig(
                channel_limits={"loading_ratio_pu": RateLimitRule(unit="pu", max_rate_per_second=0.001)}
            ),
        )
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec, anomaly_config=anom)

    scenarios.append(_make_base_scenario(
        "SC-ANOM-02",
        "M2 Rate-of-Change Spike",
        "Abrupt load step exceeding synthetic loading rate-of-change limit.",
        ScenarioCategory.ANOMALY_DETECTION,
        6,
        _anom02,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_anomaly_detected=True,
            expect_detector_statuses={"M2_RATE_OF_CHANGE": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.DETERMINISTIC,),
        ),
    ))

    def _anom03():
        aid = "TX-SC-ANOM-03"
        spec = make_synthetic_asset_spec(aid)
        # Normal S_calc ~248 kVA; override metered S to 320 kVA on indices 2..4
        overrides = {2: 320.0, 3: 325.0, 4: 318.0}
        batch = build_regular_batch(asset_id=aid, sample_count=6, apparent_power_overrides=overrides)
        anom = AnomalyDetectionConfig(
            enable_m3_consistency=True,
            m3_config=ConsistencyDetectorConfig(s_abs_tolerance_kva=5.0, s_rel_tolerance_ratio=0.02, pf_abs_tolerance=0.05),
        )
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec, anomaly_config=anom)

    scenarios.append(_make_base_scenario(
        "SC-ANOM-03",
        "M3 Electrical Consistency Mismatch",
        "Metered apparent power diverges from calculated S = hypot(P, Q).",
        ScenarioCategory.ANOMALY_DETECTION,
        6,
        _anom03,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_anomaly_detected=True,
            expect_detector_statuses={"M3_CONSISTENCY": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.DETERMINISTIC,),
        ),
    ))

    def _anom04():
        aid = "TX-SC-ANOM-04"
        spec = make_synthetic_asset_spec(aid)
        oil_vals = [50.0, 50.5, 68.0, 88.0, 108.0, 118.0]
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): v for i, v in enumerate(oil_vals)}
        hs_map = {DEFAULT_START_TS: 60.0}
        batch = build_regular_batch(asset_id=aid, sample_count=6, current_profile=[360.0] * 6)
        anom = AnomalyDetectionConfig(
            enable_m4_thermal_residual=True,
            m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, min_consecutive_samples=2),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
            anomaly_config=anom,
        )

    scenarios.append(_make_base_scenario(
        "SC-ANOM-04",
        "M4 Thermal Residual Divergence",
        "Measured top-oil deviates significantly from teacher-forced modeled reference.",
        ScenarioCategory.ANOMALY_DETECTION,
        6,
        _anom04,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_anomaly_detected=True,
            expect_detector_statuses={"M4_THERMAL_RESIDUAL": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.HYBRID_PHYSICS_STATISTICAL,),
        ),
    ))

    def _anom05():
        aid = "TX-SC-ANOM-05"
        spec = make_synthetic_asset_spec(aid)
        flags = {0: {"voltage_a": "BAD"}, 1: {"voltage_a": "BAD"}, 2: {"voltage_a": "SUSPECT"}}
        batch = build_regular_batch(asset_id=aid, sample_count=6, status_flags_by_index=flags)
        anom = AnomalyDetectionConfig(
            enable_m5_telemetry_integrity=True,
            m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.95),
        )
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec, anomaly_config=anom)

    scenarios.append(_make_base_scenario(
        "SC-ANOM-05",
        "M5 Telemetry Integrity Observation Only",
        "Pure data-quality defects emit M5 events while keeping anomaly_detected=False.",
        ScenarioCategory.ANOMALY_DETECTION,
        6,
        _anom05,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_anomaly_detected=False,
            expect_detector_statuses={"M5_TELEMETRY_INTEGRITY": EvaluationStatus.EVALUATED},
            expect_anomaly_categories_present=(AnomalyCategory.TELEMETRY_SENSOR,),
        ),
    ))

    def _anom06():
        aid = "TX-SC-ANOM-06"
        spec = make_synthetic_asset_spec(aid)
        batch = build_regular_batch(asset_id=aid, sample_count=8, voltage_profile=[235.0] * 8)
        baseline = AnomalyBaselineSpec(
            baseline_id="BL-SC-ANOM-06",
            asset_id=aid,
            feature_names=["v_a_rms"],
            baseline_window_start=datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc),
            baseline_window_end=datetime(2026, 6, 30, 23, 55, 0, tzinfo=timezone.utc),
            min_baseline_samples=10,
            source_class=ParameterSourceClass.ENGINEERING_ASSUMPTION,
            is_verified=False,
            feature_stats={
                "v_a_rms": FeatureBaselineStats(
                    feature_name="v_a_rms",
                    unit="V",
                    median=220.0,
                    mad=1.0,
                    sample_count=100,
                    evidence=EvidenceClassification.INFERRED,
                )
            },
        )
        anom = AnomalyDetectionConfig(
            enable_m6_baseline=True,
            m6_config=BaselineDetectorConfig(
                feature_thresholds_mad_z={"v_a_rms": 3.5},
                min_baseline_samples=10,
                min_consecutive_samples=2,
            ),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            anomaly_config=anom,
            anomaly_baseline_spec=baseline,
        )

    scenarios.append(_make_base_scenario(
        "SC-ANOM-06",
        "M6 Robust MAD Baseline Deviation",
        "Voltage series shifted above explicit synthetic baseline (235 V vs median 220 V, MAD 1 V).",
        ScenarioCategory.ANOMALY_DETECTION,
        8,
        _anom06,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_anomaly_detected=True,
            expect_detector_statuses={"M6_BASELINE_MAD": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.STATISTICAL,),
        ),
    ))

    def _anom07():
        aid = "TX-SC-ANOM-07"
        spec = make_synthetic_asset_spec(aid)
        n = 36  # 3 hours at 300s
        curr = [300.0 + 8.0 * i for i in range(n)]  # clear monotonic upward drift
        batch = build_regular_batch(asset_id=aid, sample_count=n, current_profile=curr)
        anom = AnomalyDetectionConfig(
            enable_m7_drift=True,
            m7_config=DriftDetectorConfig(
                min_drift_samples=24,
                min_elapsed_hours=2.0,
                max_pairwise_samples=500,
                slope_thresholds_per_day={"loading_ratio_pu": 0.1},
            ),
        )
        return batch, ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec, anomaly_config=anom)

    scenarios.append(_make_base_scenario(
        "SC-ANOM-07",
        "M7 Monotonic Loading Drift",
        "Steady monotonic upward loading drift over 3 hours detected by Theil-Sen/Mann-Kendall.",
        ScenarioCategory.ANOMALY_DETECTION,
        36,
        _anom07,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_drift_detected=True,
            expect_detector_statuses={"M7_DRIFT": EvaluationStatus.EVALUATED},
            expect_anomaly_methods_present=(DetectorMethodType.STATISTICAL,),
        ),
    ))

    # ======================================================================
    # 7. DECISION SUPPORT (7)
    # ======================================================================
    def _dec01():
        aid = "TX-SC-DEC-01"
        batch = build_regular_batch(asset_id=aid, sample_count=4, include_ambient=False)
        anom = AnomalyDetectionConfig(enable_m1_excursions=True, m1_config=ExcursionDetectorConfig(voltage_lower_pu=0.9))
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=None,
            anomaly_config=anom,
            decision_policy=_synth_policy(),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-01",
        "Decision: Insufficient Evidence",
        "No asset spec and missing ambient thermal data; emits INSUFFICIENT_EVIDENCE.",
        ScenarioCategory.DECISION_SUPPORT,
        4,
        _dec01,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_recommendation_actions_present=(RecommendationActionType.INSUFFICIENT_EVIDENCE,),
            expect_recommendation_actions_absent=(RecommendationActionType.MAINTENANCE_REVIEW,),
        ),
        has_asset_spec=False,
    ))

    def _dec02():
        aid = "TX-SC-DEC-02"
        spec = make_synthetic_asset_spec(aid)
        flags = {0: {"voltage_a": "BAD"}, 1: {"voltage_a": "BAD"}, 2: {"voltage_a": "SUSPECT"}}
        batch = build_regular_batch(asset_id=aid, sample_count=6, status_flags_by_index=flags)
        anom = AnomalyDetectionConfig(enable_m5_telemetry_integrity=True, m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.95))
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            anomaly_config=anom,
            decision_policy=_synth_policy(),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-02",
        "Decision: Data Quality Investigation",
        "Corrupted telemetry flags trigger DATA_QUALITY_INVESTIGATION, never maintenance.",
        ScenarioCategory.DECISION_SUPPORT,
        6,
        _dec02,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_recommendation_actions_present=(RecommendationActionType.DATA_QUALITY_INVESTIGATION,),
            expect_recommendation_actions_absent=(RecommendationActionType.MAINTENANCE_REVIEW,),
        ),
    ))

    def _dec03():
        aid = "TX-SC-DEC-03"
        spec = make_synthetic_asset_spec(aid)
        overrides = {1: 325.0, 2: 330.0, 3: 322.0}
        batch = build_regular_batch(asset_id=aid, sample_count=6, apparent_power_overrides=overrides)
        anom = AnomalyDetectionConfig(
            enable_m3_consistency=True,
            m3_config=ConsistencyDetectorConfig(s_abs_tolerance_kva=5.0, s_rel_tolerance_ratio=0.02, pf_abs_tolerance=0.05),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            anomaly_config=anom,
            decision_policy=_synth_policy(),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-03",
        "Decision: Measurement Verification",
        "M3 apparent power consistency mismatch triggers MEASUREMENT_VERIFICATION.",
        ScenarioCategory.DECISION_SUPPORT,
        6,
        _dec03,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_recommendation_actions_present=(RecommendationActionType.MEASUREMENT_VERIFICATION,),
            expect_recommendation_actions_absent=(RecommendationActionType.MAINTENANCE_REVIEW,),
        ),
    ))

    def _dec04():
        aid = "TX-SC-DEC-04"
        spec = make_synthetic_asset_spec(aid)
        # Single isolated voltage dip (duration=0s < min_persistence_seconds=300s) -> INCREASED_MONITORING
        volts = [230.0, 230.0, 195.0, 230.0, 230.0, 230.0]
        batch = build_regular_batch(asset_id=aid, sample_count=6, voltage_profile=volts)
        anom = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(
                min_persistence_duration_seconds=0.0,
                min_consecutive_samples=1,
                voltage_lower_pu=0.90,
                voltage_upper_pu=1.10,
            ),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            anomaly_config=anom,
            decision_policy=_synth_policy(),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-04",
        "Decision: Increased Monitoring",
        "Transient single-interval voltage dip below persistence threshold triggers INCREASED_MONITORING.",
        ScenarioCategory.DECISION_SUPPORT,
        6,
        _dec04,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_recommendation_actions_present=(RecommendationActionType.INCREASED_MONITORING,),
            expect_recommendation_actions_absent=(RecommendationActionType.MAINTENANCE_REVIEW,),
        ),
    ))

    def _dec05():
        aid = "TX-SC-DEC-05"
        spec = make_synthetic_asset_spec(aid)
        volts = [230.0, 190.0, 188.0, 189.0, 190.0, 191.0, 230.0, 230.0]
        batch = build_regular_batch(asset_id=aid, sample_count=8, voltage_profile=volts)
        anom = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            m1_config=ExcursionDetectorConfig(
                min_persistence_duration_seconds=300.0,
                min_consecutive_samples=2,
                voltage_lower_pu=0.90,
                voltage_upper_pu=1.10,
            ),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            anomaly_config=anom,
            decision_policy=_synth_policy(),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-05",
        "Decision: Engineering Review",
        "Persistent voltage excursion exceeding persistence threshold triggers ENGINEERING_REVIEW.",
        ScenarioCategory.DECISION_SUPPORT,
        8,
        _dec05,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_recommendation_actions_present=(RecommendationActionType.ENGINEERING_REVIEW,),
            expect_recommendation_actions_absent=(RecommendationActionType.MAINTENANCE_REVIEW,),
        ),
    ))

    def _dec06():
        aid = "TX-SC-DEC-06"
        spec = make_synthetic_asset_spec(aid)
        # M1 voltage excursion (MTR-VA) + M4 thermal residual (sidecar lacks sensor_id -> fail-closed for inspection!)
        volts = [230.0, 230.0, 190.0, 188.0, 189.0, 190.0, 190.0, 191.0]
        oil_vals = [50.0, 50.5, 68.0, 88.0, 108.0, 118.0, 120.0, 121.0]
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): v for i, v in enumerate(oil_vals)}
        hs_map = {DEFAULT_START_TS: 60.0}
        batch = build_regular_batch(asset_id=aid, sample_count=8, voltage_profile=volts)
        anom = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            enable_m4_thermal_residual=True,
            m1_config=ExcursionDetectorConfig(min_persistence_duration_seconds=300.0, min_consecutive_samples=2, voltage_lower_pu=0.90, voltage_upper_pu=1.10),
            m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, min_consecutive_samples=2),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
            anomaly_config=anom,
            decision_policy=_synth_policy(allow_maintenance_review=False),
            decision_operational_context=_synth_op_ctx(),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-06",
        "Decision: Unprovenanced Corroboration Fails Closed",
        "M1 voltage (MTR-VA) + M4 thermal sidecar (no sensor_id) emits ENGINEERING_REVIEW and safely blocks SITE_INSPECTION_RECOMMENDED and MAINTENANCE_REVIEW.",
        ScenarioCategory.DECISION_SUPPORT,
        8,
        _dec06,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_thermal_available=True,
            expect_detector_statuses={
                "M1_EXCURSION": EvaluationStatus.EVALUATED,
                "M4_THERMAL_RESIDUAL": EvaluationStatus.EVALUATED,
            },
            expect_recommendation_actions_present=(RecommendationActionType.ENGINEERING_REVIEW,),
            expect_recommendation_actions_absent=(
                RecommendationActionType.SITE_INSPECTION_RECOMMENDED,
                RecommendationActionType.MAINTENANCE_REVIEW,
            ),
            expect_human_review_required=True,
        ),
    ))

    def _dec07():
        aid = "TX-SC-DEC-07"
        spec = make_synthetic_asset_spec(aid)
        volts = [230.0, 230.0, 190.0, 188.0, 189.0, 190.0, 190.0, 191.0]
        oil_vals = [50.0, 50.5, 68.0, 88.0, 108.0, 118.0, 120.0, 121.0]
        oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): v for i, v in enumerate(oil_vals)}
        hs_map = {DEFAULT_START_TS: 60.0}
        batch = build_regular_batch(asset_id=aid, sample_count=8, voltage_profile=volts)
        anom = AnomalyDetectionConfig(
            enable_m1_excursions=True,
            enable_m4_thermal_residual=True,
            m1_config=ExcursionDetectorConfig(min_persistence_duration_seconds=300.0, min_consecutive_samples=2, voltage_lower_pu=0.90, voltage_upper_pu=1.10),
            m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, min_consecutive_samples=2),
        )
        return batch, ScientificPipelineConfig(
            execution_timestamp=DEFAULT_EXECUTION_TS,
            asset_spec=spec,
            thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
            anomaly_config=anom,
            decision_policy=_synth_policy(allow_maintenance_review=True),
            decision_operational_context=_synth_op_ctx(criticality="HIGH", has_history=True),
            decision_tenant_id="tenant-synth-7c",
        )

    scenarios.append(_make_base_scenario(
        "SC-DEC-07",
        "Decision: Explicit Policy Opt-In Still Enforces Provenance",
        "M1 voltage + M4 thermal residual (initialized with hot_spot_temp_by_ts at t0) with allow_maintenance_review=True; missing sidecar sensor_id still blocks SITE_INSPECTION_RECOMMENDED and MAINTENANCE_REVIEW.",
        ScenarioCategory.DECISION_SUPPORT,
        8,
        _dec07,
        ScenarioExpectation(
            behavior_classification=BehaviorClassification.CONFIG_CONDITIONAL,
            expect_has_critical_issues=False,
            expect_thermal_available=True,
            expect_thermal_modeled_available=True,
            expect_min_non_quarantined_thermal=1,
            expect_evidence_present=(EvidenceClassification.MEASURED, EvidenceClassification.MODELED),
            expect_detector_statuses={
                "M1_EXCURSION": EvaluationStatus.EVALUATED,
                "M4_THERMAL_RESIDUAL": EvaluationStatus.EVALUATED,
            },
            expect_anomaly_methods_present=(
                DetectorMethodType.DETERMINISTIC,
                DetectorMethodType.HYBRID_PHYSICS_STATISTICAL,
            ),
            expect_recommendation_actions_present=(RecommendationActionType.ENGINEERING_REVIEW,),
            expect_recommendation_actions_absent=(
                RecommendationActionType.SITE_INSPECTION_RECOMMENDED,
                RecommendationActionType.MAINTENANCE_REVIEW,
            ),
            expect_human_review_required=True,
            unverifiable_without_field_data=(
                "Actual maintenance necessity requires utility inspection, verified sensor provenance, and asset history.",
            ),
        ),
    ))

    return tuple(scenarios)


_CATALOG: Tuple[SyntheticScenario, ...] = _build_all_scenarios()
_BY_ID: Dict[str, SyntheticScenario] = {s.scenario_id: s for s in _CATALOG}

if len(_BY_ID) != len(_CATALOG):
    raise RuntimeError("Duplicate scenario_id detected in synthetic scenario catalog.")


def get_scenario_catalog() -> Tuple[SyntheticScenario, ...]:
    """Returns all registered deterministic synthetic scenarios in stable order."""
    return _CATALOG


def get_scenario(scenario_id: str) -> SyntheticScenario:
    """Looks up a scenario by exact scenario_id, raising KeyError if unknown."""
    return _BY_ID[scenario_id]
