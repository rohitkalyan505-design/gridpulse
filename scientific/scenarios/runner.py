"""
GridPulse — Deterministic Synthetic Scenario Runner & CLI (Stage 7C.1)

Usage:
    python -m scientific.scenarios.runner
    python -m scientific.scenarios.runner --scenario SC-NORM-01
    python -m scientific.scenarios.runner --json
    python -m scientific.scenarios.runner --json --output /path/to/out.json

Does NOT write any files unless --output is explicitly specified.
Returns exit code 0 iff all executed scenarios pass without unexpected errors.
"""

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from scientific.contracts.enums import (
    AnomalyCategory,
    DetectorMethodType,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.measurement import Measurement
from scientific.decisions.contracts import (
    RecommendationActionType,
    RecommendationPriorityBand,
)
from scientific.ingestion.contracts import RawTelemetryBatch
from scientific.ingestion.csv_adapter import CsvColumnMapping, CsvIngestionConfig, parse_csv_telemetry
from scientific.pipeline.contracts import ScientificPipelineResult
from scientific.pipeline.runner import run_scientific_pipeline
from scientific.scenarios.catalog import get_scenario, get_scenario_catalog
from scientific.scenarios.contracts import (
    SCENARIO_SCHEMA_VERSION,
    ScenarioCheckResult,
    ScenarioRunOutcome,
    SyntheticScenario,
)
from scientific.scenarios.generators import batch_to_csv_text


def _collect_qualities_and_evidence(res: ScientificPipelineResult) -> Tuple[Set[MeasurementQuality], Set[EvidenceClassification]]:
    quals: Set[MeasurementQuality] = set()
    evis: Set[EvidenceClassification] = set()

    def _visit(obj: Any) -> None:
        if obj is None or isinstance(obj, (bool, int, float, str)):
            return
        if isinstance(obj, Measurement):
            quals.add(obj.quality)
            evis.add(obj.evidence)
            return
        if isinstance(obj, (list, tuple)):
            for item in obj:
                _visit(item)
            return
        if hasattr(obj, "__dataclass_fields__"):
            for fname in obj.__dataclass_fields__:
                if fname == "issues":
                    continue
                _visit(getattr(obj, fname))

    _visit(res.electrical_features)
    _visit(res.record_loadings)
    _visit(res.batch_loading)
    _visit(res.phase_imbalances)
    _visit(res.thermal_states)
    return quals, evis


def evaluate_scenario(scenario: SyntheticScenario) -> ScenarioRunOutcome:
    """Executes one SyntheticScenario and checks every declared expectation."""
    checks: List[ScenarioCheckResult] = []
    exp = scenario.expectation
    try:
        raw_input, pipe_cfg = scenario.build_input()
        res = run_scientific_pipeline(raw_input, pipe_cfg)
    except Exception as ex:
        return ScenarioRunOutcome(
            scenario_id=scenario.scenario_id,
            name=scenario.name,
            category=scenario.category.value,
            behavior_classification=exp.behavior_classification.value,
            passed=False,
            checks=(ScenarioCheckResult("pipeline_execution", False, "no exception", f"{type(ex).__name__}: {ex}"),),
            error=f"{type(ex).__name__}: {ex}",
        )

    stage_statuses = {k: (v.value if hasattr(v, "value") else str(v)) for k, v in res.stage_status.items()}
    issue_codes = {i.code for i in res.issues}
    has_critical = any(i.severity == IssueSeverity.CRITICAL for i in res.issues)
    quals, evis = _collect_qualities_and_evidence(res)
    overload_cycles = res.batch_loading.overload_cycles if res.batch_loading is not None else []
    aa = res.anomaly_assessment
    da = res.decision_assessment
    rec_actions = tuple(r.action_type for r in (da.recommendations if da is not None else ()))
    rec_priorities = tuple(r.priority for r in (da.recommendations if da is not None else ()))

    def _chk(name: str, cond: bool, expected: Any, actual: Any) -> None:
        checks.append(ScenarioCheckResult(name=name, passed=bool(cond), expected=expected, actual=actual))

    # Stage statuses
    for st_name, st_exp in sorted(exp.expect_stage_statuses.items()):
        actual_st = stage_statuses.get(st_name)
        exp_val = st_exp.value if hasattr(st_exp, "value") else str(st_exp)
        _chk(f"stage_status.{st_name}", actual_st == exp_val, exp_val, actual_st)

    if exp.expect_fail_closed is not None:
        failed_closed = any(v == "FAILED_CLOSED" for v in stage_statuses.values())
        _chk("fail_closed", failed_closed == exp.expect_fail_closed, exp.expect_fail_closed, failed_closed)

    if exp.expect_has_critical_issues is not None:
        _chk("has_critical_issues", has_critical == exp.expect_has_critical_issues, exp.expect_has_critical_issues, has_critical)

    for code in exp.expect_issue_codes_present:
        _chk(f"issue_code_present.{code}", code in issue_codes, f"contains {code}", sorted(issue_codes))

    for code in exp.expect_issue_codes_absent:
        _chk(f"issue_code_absent.{code}", code not in issue_codes, f"absent {code}", sorted(issue_codes))

    if exp.expect_min_records is not None:
        actual_n = len(res.electrical_features)
        _chk("min_records", actual_n >= exp.expect_min_records, f">= {exp.expect_min_records}", actual_n)

    if exp.expect_min_overload_cycles is not None:
        _chk(
            "min_overload_cycles",
            len(overload_cycles) >= exp.expect_min_overload_cycles,
            f">= {exp.expect_min_overload_cycles}",
            len(overload_cycles),
        )

    if exp.expect_no_overload_cycles:
        _chk("no_overload_cycles", len(overload_cycles) == 0, 0, len(overload_cycles))

    if exp.expect_all_loading_missing:
        computed_cnt = sum(1 for rl in res.record_loadings if rl.is_computed)
        all_missing = all(
            rl.loading_ratio_pu is None or rl.loading_ratio_pu.quality == MeasurementQuality.MISSING or rl.loading_ratio_pu.value is None
            for rl in res.record_loadings
        )
        _chk("all_loading_missing", computed_cnt == 0 and all_missing, "0 computed & all MISSING", f"computed={computed_cnt}, all_missing={all_missing}")

    # Phase imbalance assertions (current magnitude max_deviation_percent)
    cmur_valid_vals = [
        pi.current_magnitude_imbalance.max_deviation_percent.value
        for pi in res.phase_imbalances
        if (
            pi.current_magnitude_imbalance is not None
            and pi.current_magnitude_imbalance.is_valid
            and pi.current_magnitude_imbalance.max_deviation_percent is not None
            and pi.current_magnitude_imbalance.max_deviation_percent.value is not None
        )
    ]
    if exp.expect_cmur_valid_count is not None:
        _chk("cmur_valid_count", len(cmur_valid_vals) == exp.expect_cmur_valid_count, exp.expect_cmur_valid_count, len(cmur_valid_vals))
    if exp.expect_cmur_max_value is not None:
        ok_max = bool(cmur_valid_vals) and max(cmur_valid_vals) <= exp.expect_cmur_max_value
        _chk("cmur_max_value", ok_max, f"<= {exp.expect_cmur_max_value}", max(cmur_valid_vals) if cmur_valid_vals else None)
    if exp.expect_cmur_min_value is not None:
        ok_min = bool(cmur_valid_vals) and min(cmur_valid_vals) >= exp.expect_cmur_min_value
        _chk("cmur_min_value", ok_min, f">= {exp.expect_cmur_min_value}", min(cmur_valid_vals) if cmur_valid_vals else None)
    if exp.expect_cmur_strictly_increasing:
        ok_inc = len(cmur_valid_vals) >= 2 and all(b > a for a, b in zip(cmur_valid_vals, cmur_valid_vals[1:]))
        _chk("cmur_strictly_increasing", ok_inc, "strictly increasing", cmur_valid_vals)

    if exp.expect_thermal_available is not None:
        actual_th = len(res.thermal_states) > 0
        _chk("thermal_available", actual_th == exp.expect_thermal_available, exp.expect_thermal_available, actual_th)

    if exp.expect_min_non_quarantined_thermal is not None:
        non_q = sum(1 for ts in res.thermal_states if not ts.is_thermal_quarantined)
        _chk("min_non_quarantined_thermal", non_q >= exp.expect_min_non_quarantined_thermal, f">= {exp.expect_min_non_quarantined_thermal}", non_q)

    if exp.expect_chronologically_sorted_output:
        ts_list = [ef.v_a_rms.timestamp for ef in res.electrical_features if ef.v_a_rms is not None]
        is_sorted = bool(ts_list) and ts_list == sorted(ts_list)
        _chk("chronologically_sorted_output", is_sorted, True, is_sorted)

    if exp.expect_all_sensor_ids_none:
        sids = [
            meas.sensor_id
            for ef in res.electrical_features
            for meas in (ef.v_a_rms, ef.v_b_rms, ef.v_c_rms, ef.i_a_rms, ef.i_b_rms, ef.i_c_rms)
            if meas is not None
        ]
        all_none = bool(sids) and all(s is None for s in sids)
        _chk("all_sensor_ids_none", all_none, "all None", sorted({repr(s) for s in sids}))

    if exp.expect_thermal_modeled_available is not None:
        has_modeled = any(
            getattr(ts, "modeled_top_oil_temp_c", None) is not None
            or (getattr(ts, "top_oil_temp_c", None) is not None and getattr(ts.top_oil_temp_c, "evidence", None) == EvidenceClassification.MODELED)
            for ts in res.thermal_states
        )
        _chk("thermal_modeled_available", has_modeled == exp.expect_thermal_modeled_available, exp.expect_thermal_modeled_available, has_modeled)

    for ev_req in exp.expect_evidence_present:
        _chk(f"evidence_present.{ev_req.value}", ev_req in evis, ev_req.value, sorted(e.value for e in evis))

    for ev_abs in exp.expect_evidence_absent:
        _chk(f"evidence_absent.{ev_abs.value}", ev_abs not in evis, f"absent {ev_abs.value}", sorted(e.value for e in evis))

    for q_req in exp.expect_quality_present:
        _chk(f"quality_present.{q_req.value}", q_req in quals, q_req.value, sorted(q.value for q in quals))

    # Anomaly expectations
    if exp.expect_anomaly_detected is not None:
        actual_ad = aa.anomaly_detected if aa is not None else None
        _chk("anomaly_detected", actual_ad == exp.expect_anomaly_detected, exp.expect_anomaly_detected, actual_ad)

    if exp.expect_drift_detected is not None:
        actual_dd = aa.drift_detected if aa is not None else None
        _chk("drift_detected", actual_dd == exp.expect_drift_detected, exp.expect_drift_detected, actual_dd)

    for det_id, det_exp in sorted(exp.expect_detector_statuses.items()):
        actual_det = aa.detector_statuses[det_id].status.value if (aa is not None and det_id in aa.detector_statuses) else None
        _chk(f"detector_status.{det_id}", actual_det == det_exp.value, det_exp.value, actual_det)

    actual_cats: Set[AnomalyCategory] = {e.category for e in (aa.events if aa is not None else ())}
    for cat in exp.expect_anomaly_categories_present:
        _chk(f"anomaly_category.{cat.value}", cat in actual_cats, cat.value, sorted(c.value for c in actual_cats))

    actual_methods: Set[DetectorMethodType] = {e.method_type for e in (aa.events if aa is not None else ())}
    for meth in exp.expect_anomaly_methods_present:
        _chk(f"anomaly_method.{meth.value}", meth in actual_methods, meth.value, sorted(m.value for m in actual_methods))

    if exp.expect_max_anomaly_events is not None:
        cnt = len(aa.events) if aa is not None else 0
        _chk("max_anomaly_events", cnt <= exp.expect_max_anomaly_events, f"<= {exp.expect_max_anomaly_events}", cnt)

    # Decision expectations
    for act in exp.expect_recommendation_actions_present:
        _chk(
            f"recommendation_present.{act.value}",
            act in rec_actions,
            act.value,
            sorted(a.value for a in rec_actions),
        )

    for act in exp.expect_recommendation_actions_absent:
        _chk(
            f"recommendation_absent.{act.value}",
            act not in rec_actions,
            f"absent {act.value}",
            sorted(a.value for a in rec_actions),
        )

    for prio in exp.expect_priority_bands_present:
        _chk(
            f"priority_present.{prio.value}",
            prio in rec_priorities,
            prio.value,
            sorted(p.value for p in rec_priorities),
        )

    if exp.expect_no_recommendations:
        _chk("no_recommendations", len(rec_actions) == 0, 0, len(rec_actions))

    if exp.expect_human_review_required and da is not None and da.recommendations:
        all_hr = all(r.requires_human_review is True for r in da.recommendations)
        _chk("human_review_required", all_hr, True, all_hr)

    # Optional Stage 7B CSV round-trip consistency check
    if exp.expect_csv_roundtrip and isinstance(raw_input, RawTelemetryBatch):
        csv_text, meas_cols, unit_map = batch_to_csv_text(raw_input)
        mapping = CsvColumnMapping(
            asset_id_column="asset_id",
            timestamp_column="timestamp",
            measurement_columns=meas_cols,
            unit_map=unit_map,
        )
        csv_res = parse_csv_telemetry(
            csv_text,
            mapping,
            CsvIngestionConfig(nominal_interval_seconds=scenario.nominal_interval_seconds),
        )
        ok_csv = csv_res.batch is not None and csv_res.rows_rejected == 0
        _chk("csv_roundtrip_ingest", ok_csv, "batch with 0 rejected", f"accepted={csv_res.rows_accepted}, rejected={csv_res.rows_rejected}")
        if csv_res.batch is not None:
            csv_pipe = run_scientific_pipeline(csv_res.batch, pipe_cfg)
            same_count = len(csv_pipe.electrical_features) == len(res.electrical_features)
            diff_digest = csv_pipe.provenance.telemetry_digest != res.provenance.telemetry_digest if (csv_pipe.provenance and res.provenance) else False
            _chk("csv_roundtrip_record_count", same_count, len(res.electrical_features), len(csv_pipe.electrical_features))
            _chk("csv_roundtrip_distinct_digest", diff_digest, "CSV digest != JSON digest", diff_digest)

    passed = all(c.passed for c in checks)
    return ScenarioRunOutcome(
        scenario_id=scenario.scenario_id,
        name=scenario.name,
        category=scenario.category.value,
        behavior_classification=exp.behavior_classification.value,
        passed=passed,
        checks=tuple(checks),
        run_id=res.run_id,
        config_digest=res.config_digest,
        telemetry_digest=res.provenance.telemetry_digest if res.provenance is not None else None,
        stage_statuses=stage_statuses,
        anomaly_detected=aa.anomaly_detected if aa is not None else None,
        drift_detected=aa.drift_detected if aa is not None else None,
        anomaly_event_count=len(aa.events) if aa is not None else 0,
        recommendation_actions=tuple(a.value for a in rec_actions),
    )


def run_scenarios(scenario_ids: Optional[Sequence[str]] = None) -> List[ScenarioRunOutcome]:
    """Executes all scenarios (or a specified subset in given order)."""
    selected = [get_scenario(sid) for sid in scenario_ids] if scenario_ids else list(get_scenario_catalog())
    return [evaluate_scenario(sc) for sc in selected]


def outcomes_to_json(outcomes: Sequence[ScenarioRunOutcome]) -> str:
    passed_count = sum(1 for o in outcomes if o.passed)
    payload = {
        "schema_version": SCENARIO_SCHEMA_VERSION,
        "is_synthetic": True,
        "disclaimer": "SYNTHETIC VALIDATION IS NOT FIELD VALIDATION.",
        "total": len(outcomes),
        "passed": passed_count,
        "failed": len(outcomes) - passed_count,
        "outcomes": [o.to_dict() for o in outcomes],
    }
    return json.dumps(payload, indent=2, sort_keys=True, allow_nan=False)


def format_summary_text(outcomes: Sequence[ScenarioRunOutcome]) -> str:
    passed_count = sum(1 for o in outcomes if o.passed)
    failed_count = len(outcomes) - passed_count
    lines = [
        "GridPulse Deterministic Synthetic Scenario Suite (Stage 7C.1)",
        "NOTICE: SYNTHETIC VALIDATION IS NOT FIELD VALIDATION.",
        f"Total: {len(outcomes)} | Passed: {passed_count} | Failed: {failed_count}",
        "-" * 72,
    ]
    for o in outcomes:
        status = "PASS" if o.passed else "FAIL"
        lines.append(f"[{status}] {o.scenario_id:<12} ({o.category}) {o.name}")
        if not o.passed:
            if o.error:
                lines.append(f"       ERROR: {o.error}")
            for c in o.checks:
                if not c.passed:
                    lines.append(f"       CHECK FAIL: {c.name} expected={c.expected!r} actual={c.actual!r}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run GridPulse deterministic synthetic scenarios.")
    parser.add_argument("--scenario", action="append", help="Run only the specified scenario_id (repeatable).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    parser.add_argument("--output", help="Optional explicit file path to write output (never writes implicitly).")
    args = parser.parse_args(argv)

    try:
        outcomes = run_scenarios(args.scenario)
    except KeyError as ex:
        print(f"ERROR: Unknown scenario_id {ex}", file=sys.stderr)
        return 2

    text = outcomes_to_json(outcomes) if args.json else format_summary_text(outcomes)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)

    return 0 if all(o.passed for o in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
