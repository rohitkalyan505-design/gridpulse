"""
GridPulse — Reproducible Synthetic Pipeline Benchmark (Stage 6.2)
Measures single-transformer runtime, raw/gzipped payload sizes across
full (to_dict), compact (include_records=True), and summary-only
(include_records=False) serialization modes, plus native process RSS.

IMPORTANT:
- All data generated here is strictly SYNTHETIC.
- Do NOT extrapolate linear fleet projections as verified production capacity.
"""

from datetime import datetime, timedelta, timezone
import gc
import gzip
import json
import math
import time
from typing import Dict, List

from scientific.anomaly.contracts import (
    AnomalyDetectionConfig,
    ConsistencyDetectorConfig,
    DriftDetectorConfig,
    ExcursionDetectorConfig,
    RateLimitRule,
    RateOfChangeDetectorConfig,
    TelemetryIntegrityConfig,
    ThermalResidualConfig,
)
from scientific.benchmarks.rss import read_process_rss
from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import CoolingType, InsulationClass, WindingMaterial
from scientific.decisions.contracts import (
    DecisionPolicyConfig,
    OperationalContext,
    RecommendationActionType,
)
from scientific.decisions.serialization import paginate_recommendations
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline


def make_synthetic_batch(n: int) -> RawTelemetryBatch:
    t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    records: List[RawTelemetryRecord] = []
    for i in range(n):
        ts = t0 + timedelta(minutes=5 * i)
        wave = math.sin(2.0 * math.pi * i / 288.0)
        v_base = 230.0 + 3.0 * wave
        i_base = 820.0 if (40 <= i <= 50) else 420.0 + 180.0 * max(0.0, wave)
        s_kva = (3.0 * v_base * i_base) / 1000.0
        p_kw = s_kva * 0.94
        q_kvar = math.sqrt(max(0.0, s_kva * s_kva - p_kw * p_kw))
        amb = 30.0 + 5.0 * wave
        top_oil = amb + 32.0 + 18.0 * max(0.0, wave)
        records.append(
            RawTelemetryRecord(
                asset_id="TX-BENCH-SYNTH",
                timestamp=ts,
                readings=[
                    RawTelemetryReading(channel_tag="voltage_a", raw_value=round(v_base, 2), source_unit="V", timestamp=ts, sensor_id="MTR-V-1"),
                    RawTelemetryReading(channel_tag="voltage_b", raw_value=round(v_base - 1.2, 2), source_unit="V", timestamp=ts, sensor_id="MTR-V-1"),
                    RawTelemetryReading(channel_tag="voltage_c", raw_value=round(v_base + 0.8, 2), source_unit="V", timestamp=ts, sensor_id="MTR-V-1"),
                    RawTelemetryReading(channel_tag="current_a", raw_value=round(i_base, 2), source_unit="A", timestamp=ts, sensor_id="CT-I-1"),
                    RawTelemetryReading(channel_tag="current_b", raw_value=round(i_base * 0.98, 2), source_unit="A", timestamp=ts, sensor_id="CT-I-1"),
                    RawTelemetryReading(channel_tag="current_c", raw_value=round(i_base * 1.03, 2), source_unit="A", timestamp=ts, sensor_id="CT-I-1"),
                    RawTelemetryReading(channel_tag="active_power", raw_value=round(p_kw, 2), source_unit="kW", timestamp=ts, sensor_id="MTR-P-1"),
                    RawTelemetryReading(channel_tag="reactive_power", raw_value=round(q_kvar, 2), source_unit="kVAR", timestamp=ts, sensor_id="MTR-Q-1"),
                    RawTelemetryReading(channel_tag="apparent_power", raw_value=round(s_kva, 2), source_unit="kVA", timestamp=ts, sensor_id="MTR-S-1"),
                    RawTelemetryReading(channel_tag="power_factor", raw_value=0.94, source_unit="ratio", timestamp=ts, sensor_id="MTR-PF-1"),
                    RawTelemetryReading(channel_tag="frequency", raw_value=50.0, source_unit="Hz", timestamp=ts, sensor_id="MTR-F-1"),
                    RawTelemetryReading(channel_tag="ambient_temp", raw_value=round(amb, 2), source_unit="C", timestamp=ts, sensor_id="RTD-AMB-1"),
                    RawTelemetryReading(channel_tag="top_oil_temp", raw_value=round(top_oil, 2), source_unit="C", timestamp=ts, sensor_id="RTD-OIL-1"),
                ],
            )
        )
    return RawTelemetryBatch(asset_id="TX-BENCH-SYNTH", records=records, nominal_interval_seconds=300.0)


def run_benchmark(sizes: List[int] | None = None) -> List[Dict[str, object]]:
    sample_sizes = sizes or [100, 500, 1000, 2880]
    spec = TransformerAssetSpec(
        asset_id="TX-BENCH-SYNTH",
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
    anom_cfg = AnomalyDetectionConfig(
        enable_m1_excursions=True,
        enable_m2_rate_of_change=True,
        enable_m3_consistency=True,
        enable_m4_thermal_residual=True,
        enable_m5_telemetry_integrity=True,
        enable_m7_drift=True,
        m1_config=ExcursionDetectorConfig(min_persistence_duration_seconds=300.0, min_consecutive_samples=2, voltage_lower_pu=0.90, voltage_upper_pu=1.10),
        m2_config=RateOfChangeDetectorConfig(channel_limits={"loading_ratio_pu": RateLimitRule(unit="pu", max_rate_per_second=0.002)}),
        m3_config=ConsistencyDetectorConfig(s_abs_tolerance_kva=5.0, s_rel_tolerance_ratio=0.02, pf_abs_tolerance=0.05),
        m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, min_consecutive_samples=2),
        m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.95),
        m7_config=DriftDetectorConfig(min_drift_samples=24, min_elapsed_hours=2.0, max_pairwise_samples=500, slope_thresholds_per_day={"loading_ratio_pu": 0.1}),
    )
    policy = DecisionPolicyConfig(
        policy_id="BENCH-POLICY",
        policy_version="1.0.0",
        policy_provenance="SYNTHETIC_STAGE6_BENCHMARK",
        enabled_actions=tuple(RecommendationActionType),
        min_persistence_seconds_for_engineering_review=300.0,
        min_corroborating_signals_for_inspection=2,
        min_corroborating_signals_for_maintenance_review=2,
        allow_maintenance_review=False,
        require_operational_context_for_maintenance_review=True,
        is_synthetic_preset=True,
    )
    cfg = ScientificPipelineConfig(
        execution_timestamp=datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc),
        asset_spec=spec,
        anomaly_config=anom_cfg,
        decision_policy=policy,
        decision_operational_context=OperationalContext(
            asset_criticality="HIGH",
            criticality_source="synthetic_benchmark",
            has_maintenance_history=True,
            is_synthetic=True,
        ),
        decision_tenant_id="tenant-bench",
    )

    rows: List[Dict[str, object]] = []
    for n in sample_sizes:
        gc.collect()
        rss_before = read_process_rss()
        batch = make_synthetic_batch(n)
        t0 = time.perf_counter()
        res = run_scientific_pipeline(batch, cfg)
        pipe_ms = (time.perf_counter() - t0) * 1000.0
        rss_after = read_process_rss()

        t1 = time.perf_counter()
        full_b = json.dumps(res.to_dict(), separators=(",", ":"), allow_nan=False).encode("utf-8")
        full_ms = (time.perf_counter() - t1) * 1000.0

        t2 = time.perf_counter()
        comp_b = json.dumps(res.to_compact_dict(include_records=True), separators=(",", ":"), allow_nan=False).encode("utf-8")
        comp_ms = (time.perf_counter() - t2) * 1000.0

        t3 = time.perf_counter()
        sum_b = json.dumps(res.to_compact_dict(include_records=False), separators=(",", ":"), allow_nan=False).encode("utf-8")
        sum_ms = (time.perf_counter() - t3) * 1000.0

        recs = res.decision_assessment.recommendations if res.decision_assessment else ()
        t4 = time.perf_counter()
        pages = paginate_recommendations(recs, page_size=50)
        page_ms = (time.perf_counter() - t4) * 1000.0

        row = {
            "synthetic": True,
            "n": n,
            "pipeline_ms": round(pipe_ms, 2),
            "full_ms": round(full_ms, 2),
            "compact_ms": round(comp_ms, 2),
            "summary_ms": round(sum_ms, 2),
            "page_ms": round(page_ms, 3),
            "full_bytes": len(full_b),
            "full_gz_bytes": len(gzip.compress(full_b, compresslevel=6)),
            "compact_bytes": len(comp_b),
            "compact_gz_bytes": len(gzip.compress(comp_b, compresslevel=6)),
            "summary_bytes": len(sum_b),
            "summary_gz_bytes": len(gzip.compress(sum_b, compresslevel=6)),
            "rss_available": rss_after.available,
            "rss_before_mb": rss_before.working_set_mb,
            "rss_after_mb": rss_after.working_set_mb,
            "rss_peak_mb": rss_after.peak_working_set_mb,
            "events": len(res.anomaly_assessment.events) if res.anomaly_assessment else 0,
            "recs": len(recs),
            "pages": len(pages),
        }
        rows.append(row)
        print(json.dumps(row), flush=True)
    return rows


if __name__ == "__main__":
    run_benchmark()
