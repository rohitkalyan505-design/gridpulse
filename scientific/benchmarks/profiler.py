"""
GridPulse — Reproducible Scientific Pipeline Profiler (Stage 7C.2)
Measures per-stage runtime, end-to-end execution, JSON & CSV ingestion,
serialization (full / compact / summary-only), gzip compression, anomaly
and recommendation pagination, tracemalloc peak Python allocations, and
native process RSS (when available on the platform).

IMPORTANT:
- All telemetry generated here is strictly SYNTHETIC.
- tracemalloc tracks Python allocations ONLY and is NOT total process RSS.
- Synthetic benchmark timings are machine-dependent and are NOT verified
  production capacity or field-validated performance claims.

Usage:
    python -m scientific.benchmarks.profiler
    python -m scientific.benchmarks.profiler --sizes 100 500 1000 --repeats 3 --warmups 1
    python -m scientific.benchmarks.profiler --output /path/to/profile.json
"""

import argparse
from datetime import datetime, timedelta, timezone
import gc
import gzip
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from scientific.anomaly.contracts import (
    AnomalyBaselineSpec,
    AnomalyDetectionConfig,
    AnomalyDetectionInput,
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
from scientific.anomaly.engine import TransformerAnomalyEngine
from scientific.anomaly.serialization import paginate_critical_events
from scientific.benchmarks.benchmark_pipeline import make_synthetic_batch
from scientific.benchmarks.rss import read_process_rss
from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    AgingStandardPreference,
    CoolingType,
    EvidenceClassification,
    InsulationClass,
    InsulationSystemType,
    IssueSeverity,
    ParameterSourceClass,
    ThermalModelStandard,
    WindingMaterial,
)
from scientific.decisions.adapters.transformer import TransformerRuleAdapter
from scientific.decisions.contracts import (
    DecisionAssessmentInput,
    DecisionPolicyConfig,
    OperationalContext,
    RecommendationActionType,
)
from scientific.decisions.engine import DecisionSupportEngine
from scientific.decisions.serialization import paginate_recommendations
from scientific.features.engine import ElectricalCalculationEngine
from scientific.features.loading import calculate_batch_loading, calculate_record_loading
from scientific.imbalance.contracts import PhaseImbalanceInput
from scientific.imbalance.engine import PhaseImbalanceEngine
from scientific.ingestion.csv_adapter import CsvColumnMapping, CsvIngestionConfig, parse_csv_telemetry
from scientific.ingestion.parser import parse_raw_telemetry_batch_with_issues
from scientific.pipeline.contracts import ScientificPipelineConfig, ThermalPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline
from scientific.scenarios.generators import batch_to_csv_text
from scientific.thermal.contracts import ProvenancedParameter, ThermalAnalysisInput, ThermalModelParameters
from scientific.thermal.engine import ThermalCalculationEngine
from scientific.validation.engine import TelemetryValidator

BENCHMARK_SCHEMA_VERSION = "gridpulse.benchmark.v2"
DEFAULT_SIZES: Tuple[int, ...] = (100, 500, 1000, 2880, 5000)
DEFAULT_WORKER_TIMEOUT_SECONDS = 300.0
_WORKER_JSON_MARKER = "__GRIDPULSE_BENCH_WORKER_JSON__="


def _git_commit_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        return out if out else "unknown"
    except Exception:
        return "unknown"


def _cpu_info() -> str:
    proc = platform.processor()
    logical = os.cpu_count()
    return f"{proc or 'unknown'} ({logical if logical is not None else 'unknown'} logical CPUs)"


def _distribution_stats_ms(samples_ms: Sequence[float]) -> Dict[str, Any]:
    if not samples_ms:
        return {"unit": "ms", "count": 0, "median": None, "mean": None, "min": None, "max": None, "p95": None}
    s = sorted(samples_ms)
    n = len(s)
    p95_idx = max(0, min(n - 1, math.ceil(0.95 * n) - 1))
    return {
        "unit": "ms",
        "count": n,
        "median": round(statistics.median(s), 3),
        "mean": round(statistics.fmean(s), 3),
        "min": round(s[0], 3),
        "max": round(s[-1], 3),
        "p95": round(s[p95_idx], 3),
    }


def _time_repeated(fn: Callable[[], Any], *, warmups: int, repeats: int) -> Tuple[Any, Dict[str, Any]]:
    last_out = None
    for _ in range(warmups):
        last_out = fn()
    samples: List[float] = []
    for _ in range(repeats):
        gc.collect()
        t0 = time.perf_counter()
        last_out = fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return last_out, _distribution_stats_ms(samples)


def _build_profile_config(asset_id: str, n: int) -> ScientificPipelineConfig:
    t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    spec = TransformerAssetSpec(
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

    def _p(name: str, val: float, unit: str) -> ProvenancedParameter:
        return ProvenancedParameter(
            parameter_name=name,
            value=val,
            unit=unit,
            source_class=ParameterSourceClass.FACTORY_TEST,
            reference_document="SYNTHETIC_BENCHMARK_NOT_REAL_FAT",
            is_verified=True,
            applicable_asset_id=asset_id,
        )

    oil_map = {
        t0 + timedelta(minutes=5 * i): 50.0 + 18.0 * max(0.0, math.sin(2.0 * math.pi * i / 288.0))
        for i in range(n)
    }
    thermal_cfg = ThermalPipelineConfig(
        insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
        thermal_model_standard=ThermalModelStandard.IEEE,
        aging_standard=AgingStandardPreference.IEEE,
        thermal_parameters=ThermalModelParameters(
            rated_top_oil_rise_k=_p("rated_top_oil_rise_k", 55.0, "K"),
            rated_hot_spot_rise_k=_p("rated_hot_spot_rise_k", 25.0, "K"),
            loss_ratio_r=_p("loss_ratio_r", 5.0, "ratio"),
            oil_exponent_x=_p("oil_exponent_x", 0.8, "ratio"),
            winding_exponent_y=_p("winding_exponent_y", 0.8, "ratio"),
            time_constant_oil_hours=_p("time_constant_oil_hours", 3.0, "hours"),
            time_constant_winding_hours=_p("time_constant_winding_hours", 0.1, "hours"),
            reference_life_hours=_p("reference_life_hours", 180000.0, "hours"),
        ),
        continuity_tolerance_seconds=900.0,
        top_oil_temp_by_ts=oil_map,
        hot_spot_temp_by_ts={t0: 62.0},
    )
    baseline = AnomalyBaselineSpec(
        baseline_id="BL-BENCH-SYNTH",
        asset_id=asset_id,
        feature_names=["v_a_rms"],
        baseline_window_start=datetime(2025, 12, 1, 0, 0, 0, tzinfo=timezone.utc),
        baseline_window_end=datetime(2025, 12, 31, 23, 55, 0, tzinfo=timezone.utc),
        min_baseline_samples=10,
        source_class=ParameterSourceClass.ENGINEERING_ASSUMPTION,
        is_verified=False,
        feature_stats={
            "v_a_rms": FeatureBaselineStats(
                feature_name="v_a_rms",
                unit="V",
                median=230.0,
                mad=2.0,
                sample_count=100,
                evidence=EvidenceClassification.INFERRED,
            )
        },
    )
    anom_cfg = AnomalyDetectionConfig(
        enable_m1_excursions=True,
        enable_m2_rate_of_change=True,
        enable_m3_consistency=True,
        enable_m4_thermal_residual=True,
        enable_m5_telemetry_integrity=True,
        enable_m6_baseline=True,
        enable_m7_drift=True,
        m1_config=ExcursionDetectorConfig(min_persistence_duration_seconds=300.0, min_consecutive_samples=2, voltage_lower_pu=0.90, voltage_upper_pu=1.10),
        m2_config=RateOfChangeDetectorConfig(channel_limits={"loading_ratio_pu": RateLimitRule(unit="pu", max_rate_per_second=0.002)}),
        m3_config=ConsistencyDetectorConfig(s_abs_tolerance_kva=5.0, s_rel_tolerance_ratio=0.02, pf_abs_tolerance=0.05),
        m4_config=ThermalResidualConfig(top_oil_abs_tolerance_k=5.0, min_consecutive_samples=2),
        m5_config=TelemetryIntegrityConfig(min_completeness_ratio=0.95),
        m6_config=BaselineDetectorConfig(feature_thresholds_mad_z={"v_a_rms": 3.5}, min_baseline_samples=10),
        m7_config=DriftDetectorConfig(min_drift_samples=24, min_elapsed_hours=2.0, max_pairwise_samples=500, slope_thresholds_per_day={"loading_ratio_pu": 0.1}),
    )
    policy = DecisionPolicyConfig(
        policy_id="BENCH-POLICY-7C",
        policy_version="1.0.0",
        policy_provenance="SYNTHETIC_STAGE7C_BENCHMARK",
        enabled_actions=tuple(RecommendationActionType),
        min_persistence_seconds_for_engineering_review=300.0,
        min_corroborating_signals_for_inspection=2,
        min_corroborating_signals_for_maintenance_review=2,
        allow_maintenance_review=False,
        require_operational_context_for_maintenance_review=True,
        is_synthetic_preset=True,
    )
    return ScientificPipelineConfig(
        execution_timestamp=datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc),
        asset_spec=spec,
        thermal_config=thermal_cfg,
        anomaly_config=anom_cfg,
        anomaly_baseline_spec=baseline,
        decision_policy=policy,
        decision_operational_context=OperationalContext(
            asset_criticality="HIGH",
            criticality_source="synthetic_benchmark",
            has_maintenance_history=True,
            is_synthetic=True,
        ),
        decision_tenant_id="tenant-bench",
    )


def _batch_to_json_dict(batch: Any) -> Dict[str, Any]:
    return {
        "asset_id": batch.asset_id,
        "nominal_interval_seconds": batch.nominal_interval_seconds,
        "source_format": "JSON",
        "records": [
            {
                "asset_id": r.asset_id,
                "timestamp": r.timestamp.isoformat(),
                "readings": [
                    {
                        "channel_tag": rd.channel_tag,
                        "raw_value": rd.raw_value,
                        "source_unit": rd.source_unit,
                        "timestamp": rd.timestamp.isoformat() if rd.timestamp else None,
                        "sensor_id": rd.sensor_id,
                    }
                    for rd in r.readings
                ],
            }
            for r in batch.records
        ],
    }


def _profile_single_size(
    n: int,
    *,
    warmups: int,
    repeats: int,
    git_commit: str,
    cpu_info: str,
    isolated_worker: bool = False,
) -> Dict[str, Any]:
    batch = make_synthetic_batch(n)
    cfg = _build_profile_config(batch.asset_id, n)
    raw_json_dict = _batch_to_json_dict(batch)
    csv_text, meas_cols, unit_map = batch_to_csv_text(batch)
    # top_oil_temp is supplied via ThermalPipelineConfig sidecar (not a canonical CHANNEL_TAG_ALIASES tag).
    meas_cols = {k: v for k, v in meas_cols.items() if k != "top_oil_temp"}
    unit_map = {k: v for k, v in unit_map.items() if k != "top_oil_temp"}
    csv_mapping = CsvColumnMapping(
        asset_id_column="asset_id",
        timestamp_column="timestamp",
        measurement_columns=meas_cols,
        unit_map=unit_map,
    )
    csv_cfg = CsvIngestionConfig(nominal_interval_seconds=300.0, strict_headers=False)

    # 1. Ingestion (JSON dict parser & CSV adapter) — measured separately
    _, json_ingest_stats = _time_repeated(
        lambda: parse_raw_telemetry_batch_with_issues(raw_json_dict),
        warmups=warmups,
        repeats=repeats,
    )
    _, csv_ingest_stats = _time_repeated(
        lambda: parse_csv_telemetry(csv_text, csv_mapping, csv_cfg),
        warmups=warmups,
        repeats=repeats,
    )

    # 2. Per-stage execution (Steps 2-8)
    validator = TelemetryValidator(asset_spec=cfg.asset_spec)
    (v_batch, _), val_stats = _time_repeated(
        lambda: validator.validate_batch(batch),
        warmups=warmups,
        repeats=repeats,
    )
    feat_engine = ElectricalCalculationEngine(asset_spec=cfg.asset_spec)
    (features, _), feat_stats = _time_repeated(
        lambda: feat_engine.compute_batch_features(v_batch),
        warmups=warmups,
        repeats=repeats,
    )
    (rec_loadings, batch_loading), load_stats = _time_repeated(
        lambda: (
            [
                calculate_record_loading(
                    apparent_power=ef.apparent_power_kva,
                    asset_spec=cfg.asset_spec,
                    timestamp=rec.timestamp,
                )[0]
                for rec, ef in zip(v_batch.records, features)
            ],
            calculate_batch_loading(
                features_list=features,
                asset_spec=cfg.asset_spec,
                nominal_interval_seconds=v_batch.nominal_interval_seconds,
            )[0],
        ),
        warmups=warmups,
        repeats=repeats,
    )
    imb_inputs = [
        PhaseImbalanceInput(
            features=ef,
            loading=rl,
            voltage_three_phase=None,
            current_three_phase=None,
            asset_spec=cfg.asset_spec,
            operational_limits=cfg.asset_spec.operational_limits,
        )
        for ef, rl in zip(features, rec_loadings)
    ]
    imb_engine = PhaseImbalanceEngine(
        asset_spec=cfg.asset_spec,
        operational_limits=cfg.asset_spec.operational_limits,
    )
    _, imb_stats = _time_repeated(
        lambda: imb_engine.compute_batch_imbalance(imb_inputs),
        warmups=warmups,
        repeats=repeats,
    )
    amb_series = [rec.ambient_temp for rec in v_batch.records]
    oil_series = [
        cfg.thermal_config.top_oil_temp_by_ts.get(rec.timestamp)
        for rec in v_batch.records
    ]
    hs_series = [
        cfg.thermal_config.hot_spot_temp_by_ts.get(rec.timestamp)
        for rec in v_batch.records
    ]
    thermal_input = ThermalAnalysisInput(
        asset_id=v_batch.asset_id,
        loading_results=rec_loadings,
        thermal_parameters=cfg.thermal_config.thermal_parameters,
        insulation_system=cfg.thermal_config.insulation_system,
        thermal_model_standard=cfg.thermal_config.thermal_model_standard,
        aging_standard=cfg.thermal_config.aging_standard,
        ambient_temperature_series=[m.value if m is not None else None for m in amb_series],
        measured_top_oil_series=oil_series,
        measured_hot_spot_series=hs_series,
        continuity_tolerance_seconds=cfg.thermal_config.continuity_tolerance_seconds,
        asset_spec=cfg.asset_spec,
    )
    _, therm_stats = _time_repeated(
        lambda: ThermalCalculationEngine().analyze_batch(thermal_input),
        warmups=warmups,
        repeats=repeats,
    )

    # 3. End-to-end pipeline (includes Steps 1-8).
    # Measure native RSS in an UNTRACED pass first so tracemalloc table overhead
    # does not inflate rss_after_mib; then capture tracemalloc peak separately.
    gc.collect()
    rss_before = read_process_rss()
    pipe_res = run_scientific_pipeline(batch, cfg)
    rss_after = read_process_rss()

    gc.collect()
    tracemalloc.start()
    try:
        _ = run_scientific_pipeline(batch, cfg)
        _, tm_peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    _, e2e_stats = _time_repeated(
        lambda: run_scientific_pipeline(batch, cfg),
        warmups=warmups,
        repeats=repeats,
    )

    # Standalone M1-M7 & Decision support timing on the full ScientificPipelineResult
    anom_engine = TransformerAnomalyEngine()
    anom_input = AnomalyDetectionInput(
        pipeline_result=pipe_res,
        config=cfg.anomaly_config,
        asset_spec=cfg.asset_spec,
        baseline_spec=cfg.anomaly_baseline_spec,
    )
    _, anom_stats = _time_repeated(
        lambda: anom_engine.assess(anom_input),
        warmups=warmups,
        repeats=repeats,
    )
    dec_engine = DecisionSupportEngine(adapter=TransformerRuleAdapter())
    dec_input = DecisionAssessmentInput(
        pipeline_result=pipe_res,
        policy=cfg.decision_policy,
        asset_spec=cfg.asset_spec,
        operational_context=cfg.decision_operational_context,
        tenant_id=cfg.decision_tenant_id,
    )
    _, dec_stats = _time_repeated(
        lambda: dec_engine.assess(dec_input),
        warmups=warmups,
        repeats=repeats,
    )

    # 4. Serialization (separated from gzip compression!)
    full_bytes, full_ser_stats = _time_repeated(
        lambda: json.dumps(pipe_res.to_dict(), separators=(",", ":"), allow_nan=False).encode("utf-8"),
        warmups=warmups,
        repeats=repeats,
    )
    compact_bytes, compact_ser_stats = _time_repeated(
        lambda: json.dumps(pipe_res.to_compact_dict(include_records=True), separators=(",", ":"), allow_nan=False).encode("utf-8"),
        warmups=warmups,
        repeats=repeats,
    )
    summary_bytes, summary_ser_stats = _time_repeated(
        lambda: json.dumps(pipe_res.to_compact_dict(include_records=False), separators=(",", ":"), allow_nan=False).encode("utf-8"),
        warmups=warmups,
        repeats=repeats,
    )

    # 5. Gzip compression (measured independently of serialization!)
    full_gz, full_gz_stats = _time_repeated(lambda: gzip.compress(full_bytes, compresslevel=6), warmups=warmups, repeats=repeats)
    compact_gz, compact_gz_stats = _time_repeated(lambda: gzip.compress(compact_bytes, compresslevel=6), warmups=warmups, repeats=repeats)
    summary_gz, summary_gz_stats = _time_repeated(lambda: gzip.compress(summary_bytes, compresslevel=6), warmups=warmups, repeats=repeats)

    # 6. Pagination (anomaly critical events & decision recommendations)
    all_events = pipe_res.anomaly_assessment.events if pipe_res.anomaly_assessment else ()
    crit_events = [e for e in all_events if e.severity == IssueSeverity.CRITICAL]
    ev_pages, ev_page_stats = _time_repeated(
        lambda: paginate_critical_events(crit_events, page_size=25),
        warmups=warmups,
        repeats=repeats,
    )
    recs = pipe_res.decision_assessment.recommendations if pipe_res.decision_assessment else ()
    rec_pages, rec_page_stats = _time_repeated(
        lambda: paginate_recommendations(recs, page_size=50),
        warmups=warmups,
        repeats=repeats,
    )

    bid = f"bench-7c-{n}-{hashlib.sha256((pipe_res.config_digest + ':' + str(n)).encode('utf-8')).hexdigest()[:12]}"
    return {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "benchmark_id": bid,
        "is_synthetic": True,
        "disclaimer": "SYNTHETIC BENCHMARK — NOT FIELD-VALIDATED PRODUCTION CAPACITY.",
        "git_commit": git_commit,
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu_info": cpu_info,
        "scenario_id": "BENCH-SYNTH-FULL-M1-M7-THERMAL-DEC",
        "input_size": n,
        "asset_count": 1,
        "sampling_interval_seconds": 300.0,
        "config_digest": pipe_res.config_digest,
        "warmups": warmups,
        "repeats": repeats,
        "measurement_method": "time.perf_counter + tracemalloc (Python-only) + native RSS",
        "timestamp_policy": "FIXED_STRICT_UTC (2026-02-01T00:00:00+00:00); no wall-clock dependence",
        "output_counts": {
            "anomaly_events": len(all_events),
            "critical_anomaly_events": len(crit_events),
            "critical_event_pages": len(ev_pages),
            "recommendations": len(recs),
            "recommendation_pages": len(rec_pages),
        },
        "timings_ms": {
            "json_ingest": json_ingest_stats,
            "csv_ingest": csv_ingest_stats,
            "validation": val_stats,
            "electrical_features": feat_stats,
            "loading": load_stats,
            "phase_imbalance": imb_stats,
            "thermal_step_loop": therm_stats,
            "anomaly_m1_m7": anom_stats,
            "decision_support": dec_stats,
            "pipeline_end_to_end": e2e_stats,
            "serialize_full": full_ser_stats,
            "serialize_compact": compact_ser_stats,
            "serialize_summary": summary_ser_stats,
            "gzip_full": full_gz_stats,
            "gzip_compact": compact_gz_stats,
            "gzip_summary": summary_gz_stats,
            "paginate_critical_events": ev_page_stats,
            "paginate_recommendations": rec_page_stats,
        },
        "memory": {
            "tracemalloc_peak_mib": round(tm_peak_bytes / (1024 * 1024), 3),
            "tracemalloc_note": "Python-traced allocations during one separate pipeline pass ONLY; NOT total process RSS.",
            "rss_available": rss_after.available,
            "rss_source": rss_after.source,
            "rss_scope": "ISOLATED_WORKER_PROCESS" if isolated_worker else "IN_PROCESS_SHARED",
            "rss_before_working_set_mib": rss_before.working_set_mb,
            "rss_after_working_set_mib": rss_after.working_set_mb,
            "rss_worker_process_peak_working_set_mib": (
                rss_after.peak_working_set_mb if isolated_worker else None
            ),
            "rss_peak_unavailable_reason": (
                rss_after.reason
                if isolated_worker and rss_after.peak_working_set_mb is None
                else (
                    None
                    if isolated_worker
                    else "PeakWorkingSetSize omitted in non-isolated mode to avoid reporting cumulative multi-size process high-water mark."
                )
            ),
            "rss_note": (
                "rss_before/after_working_set_mib are single current OS WorkingSetSize snapshots immediately around one untraced pipeline run (no tracemalloc active). "
                "rss_worker_process_peak_working_set_mib is the OS PeakWorkingSetSize high-water mark for this isolated worker process (includes Python interpreter baseline, setup, ingestion, pipeline, and any earlier passes inside this worker — NOT an isolated single pipeline-call peak)."
            ),
            "rss_unavailable_reason": rss_after.reason,
        },
        "payload_bytes": {
            "full_json_bytes": len(full_bytes),
            "full_gzip_bytes": len(full_gz),
            "compact_json_bytes": len(compact_bytes),
            "compact_gzip_bytes": len(compact_gz),
            "summary_json_bytes": len(summary_bytes),
            "summary_gzip_bytes": len(summary_gz),
        },
    }


def _run_size_in_subprocess(
    n: int,
    *,
    warmups: int,
    repeats: int,
    timeout_seconds: float,
) -> Dict[str, Any]:
    """
    Executes one benchmark input size in a fresh sequential child process so OS
    PeakWorkingSetSize cannot leak across sizes. Raises RuntimeError explicitly
    on worker crash, timeout, or malformed JSON (never substitutes 0 or cached values).
    """
    cmd = [
        sys.executable,
        "-m",
        "scientific.benchmarks.profiler",
        "--worker-size",
        str(n),
        "--warmups",
        str(warmups),
        "--repeats",
        str(repeats),
    ]
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as ex:
        raise RuntimeError(
            f"Benchmark worker for n={n} timed out after {timeout_seconds}s."
        ) from ex
    worker_wall_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    if proc.returncode != 0:
        stderr_tail = (proc.stderr or "").strip()[-500:]
        raise RuntimeError(
            f"Benchmark worker for n={n} failed with exit code {proc.returncode}: {stderr_tail}"
        )

    marker_lines = [
        line[len(_WORKER_JSON_MARKER):]
        for line in (proc.stdout or "").splitlines()
        if line.startswith(_WORKER_JSON_MARKER)
    ]
    if len(marker_lines) != 1:
        raise RuntimeError(
            f"Benchmark worker for n={n} produced {len(marker_lines)} result payload(s); expected exactly 1."
        )
    try:
        parsed = json.loads(marker_lines[0])
    except json.JSONDecodeError as ex:
        raise RuntimeError(
            f"Benchmark worker for n={n} returned malformed JSON: {ex}"
        ) from ex
    if not isinstance(parsed, dict) or parsed.get("input_size") != n:
        raise RuntimeError(
            f"Benchmark worker for n={n} returned mismatched input_size: {parsed.get('input_size') if isinstance(parsed, dict) else type(parsed).__name__}."
        )
    parsed["worker_orchestration"] = {
        "isolated_subprocess": True,
        "worker_total_wall_ms": worker_wall_ms,
        "note": "Includes interpreter startup, imports, and all benchmark phases inside the worker; separate from timings_ms.pipeline_end_to_end.",
    }
    return parsed


def run_profiler(
    sizes: Optional[Sequence[int]] = None,
    *,
    warmups: int = 1,
    repeats: int = 3,
    isolate_processes: bool = True,
    worker_timeout_seconds: float = DEFAULT_WORKER_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    target_sizes = list(sizes) if sizes is not None else list(DEFAULT_SIZES)
    if not target_sizes or any(isinstance(s, bool) or not isinstance(s, int) or s < 1 for s in target_sizes):
        raise ValueError("sizes must be non-empty positive integers.")
    if isinstance(warmups, bool) or warmups < 0:
        raise ValueError("warmups must be an integer >= 0.")
    if isinstance(repeats, bool) or repeats < 1:
        raise ValueError("repeats must be an integer >= 1.")
    if not isinstance(isolate_processes, bool):
        raise ValueError("isolate_processes must be a bool.")
    if isinstance(worker_timeout_seconds, bool) or worker_timeout_seconds <= 0:
        raise ValueError("worker_timeout_seconds must be > 0.")

    git_commit = _git_commit_sha()
    cpu_info = _cpu_info()
    if isolate_processes:
        results = [
            _run_size_in_subprocess(
                n,
                warmups=warmups,
                repeats=repeats,
                timeout_seconds=worker_timeout_seconds,
            )
            for n in target_sizes
        ]
    else:
        results = [
            _profile_single_size(
                n,
                warmups=warmups,
                repeats=repeats,
                git_commit=git_commit,
                cpu_info=cpu_info,
                isolated_worker=False,
            )
            for n in target_sizes
        ]
    return {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "is_synthetic": True,
        "disclaimer": "SYNTHETIC BENCHMARK — NOT FIELD-VALIDATED PRODUCTION CAPACITY.",
        "git_commit": git_commit,
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu_info": cpu_info,
        "warmups": warmups,
        "repeats": repeats,
        "isolated_worker_processes": isolate_processes,
        "results": results,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Profile the GridPulse scientific pipeline (synthetic).")
    parser.add_argument("--sizes", nargs="+", type=int, default=list(DEFAULT_SIZES))
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--in-process", action="store_true", help="Disable per-size subprocess isolation (omits peak RSS).")
    parser.add_argument("--worker-timeout-seconds", type=float, default=DEFAULT_WORKER_TIMEOUT_SECONDS)
    parser.add_argument("--worker-size", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--output", help="Optional explicit file path for JSON report.")
    args = parser.parse_args(argv)

    if args.worker_size is not None:
        if args.worker_size < 1:
            print("worker-size must be >= 1", file=sys.stderr)
            return 2
        res = _profile_single_size(
            args.worker_size,
            warmups=args.warmups,
            repeats=args.repeats,
            git_commit=_git_commit_sha(),
            cpu_info=_cpu_info(),
            isolated_worker=True,
        )
        print(_WORKER_JSON_MARKER + json.dumps(res, sort_keys=True, allow_nan=False))
        return 0

    report = run_profiler(
        args.sizes,
        warmups=args.warmups,
        repeats=args.repeats,
        isolate_processes=not args.in_process,
        worker_timeout_seconds=args.worker_timeout_seconds,
    )
    text = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
