"""
GridPulse — Deterministic Report Generation Engine (Stage 7D.3)
Transforms existing validated ScientificPipelineResult objects into immutable,
traceable ReportPayload objects with zero LLM, network, DB, or filesystem I/O.
"""

from collections import Counter
from datetime import datetime
import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from scientific.anomaly.serialization import serialize_compact_anomaly_event
from scientific.contracts.enums import IssueSeverity
from scientific.contracts.measurement import Measurement, _validate_strict_utc_timestamp
from scientific.contracts.results import _serialize_issue, _to_json_compatible
from scientific.decisions.serialization import serialize_compact_recommendation
from scientific.pipeline.contracts import ScientificPipelineResult
from scientific.reports.contracts import (
    REPORT_SCHEMA_VERSION,
    ReportCompletenessStatus,
    ReportExportLimits,
    ReportLimitExceededError,
    ReportPayload,
    ReportSourceRef,
    ReportStorageStatus,
    ReportType,
    ReportValidationError,
)


def _compute_report_id(
    report_type: ReportType,
    run_id: str,
    asset_id: Optional[str],
    config_digest: Optional[str],
    telemetry_digest: Optional[str],
    generation_timestamp: datetime,
    is_synthetic: bool,
) -> str:
    payload = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_type": report_type.value,
        "run_id": run_id,
        "asset_id": asset_id,
        "config_digest": config_digest,
        "telemetry_digest": telemetry_digest,
        "generation_timestamp": generation_timestamp.isoformat(),
        "is_synthetic": is_synthetic,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"rpt-{hashlib.sha256(encoded).hexdigest()[:24]}"


def _meas_fields(m: Optional[Measurement[Any]], prefix: str) -> Dict[str, Any]:
    if m is None:
        return {
            f"{prefix}_value": None,
            f"{prefix}_unit": None,
            f"{prefix}_quality": None,
            f"{prefix}_evidence": None,
        }
    return {
        f"{prefix}_value": _to_json_compatible(m.value),
        f"{prefix}_unit": m.unit,
        f"{prefix}_quality": m.quality.value,
        f"{prefix}_evidence": m.evidence.value,
    }


def _tally_evidence_and_quality(res: ScientificPipelineResult) -> Tuple[Dict[str, int], Dict[str, int]]:
    ev_counts: Counter = Counter()
    q_counts: Counter = Counter()

    def _rec(m: Optional[Measurement[Any]]) -> None:
        if m is None:
            return
        ev_counts[m.evidence.value] += 1
        q_counts[m.quality.value] += 1

    for ef in res.electrical_features:
        for m in (
            ef.v_a_rms,
            ef.v_b_rms,
            ef.v_c_rms,
            ef.i_a_rms,
            ef.i_b_rms,
            ef.i_c_rms,
            ef.active_power_kw,
            ef.reactive_power_kvar,
            ef.apparent_power_kva,
            ef.power_factor,
            ef.frequency_hz,
        ):
            _rec(m)
    for rl in res.record_loadings:
        _rec(rl.loading_ratio_pu)
    for th in res.thermal_states:
        _rec(th.top_oil_temp_c)
        _rec(th.hot_spot_temp_c)
        _rec(th.modeled_top_oil_temp_c)
        _rec(th.modeled_hot_spot_temp_c)
    for pi in res.phase_imbalances:
        if pi.current_magnitude_imbalance is not None:
            _rec(pi.current_magnitude_imbalance.max_deviation_percent)
        if pi.voltage_magnitude_imbalance is not None:
            _rec(pi.voltage_magnitude_imbalance.max_deviation_percent)

    return dict(sorted(ev_counts.items())), dict(sorted(q_counts.items()))


def _summarize_issues(
    res: ScientificPipelineResult,
    limits: ReportExportLimits,
) -> Tuple[Tuple[Dict[str, Any], ...], Tuple[Dict[str, Any], ...], Dict[str, int]]:
    crit: List[Dict[str, Any]] = []
    groups: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    counts: Counter = Counter()

    for issue in res.issues:
        counts["total"] += 1
        sev = issue.severity.value
        if issue.severity == IssueSeverity.CRITICAL:
            counts["critical"] += 1
            crit.append(_serialize_issue(issue))
            continue
        counts[sev.lower()] += 1
        key = (issue.stage, issue.code, sev)
        g = groups.get(key)
        if g is None:
            groups[key] = {
                "stage": issue.stage,
                "code": issue.code,
                "severity": sev,
                "count": 1,
                "sample_message": issue.message,
                "first_timestamp": issue.timestamp.isoformat() if issue.timestamp else None,
            }
        else:
            g["count"] += 1

    if len(crit) > limits.max_critical_issues_inline:
        raise ReportLimitExceededError(
            f"Critical issue count ({len(crit)}) exceeds max_critical_issues_inline "
            f"({limits.max_critical_issues_inline}). Refusing to silently truncate critical issues."
        )

    ordered_groups = tuple(groups[k] for k in sorted(groups))
    issue_counts = {
        "total": counts["total"],
        "critical": counts["critical"],
        "warning": counts["warning"],
        "info": counts["info"],
    }
    return tuple(crit), ordered_groups, issue_counts


def _build_record_rows(res: ScientificPipelineResult) -> Tuple[Dict[str, Any], ...]:
    n = max(
        len(res.electrical_features),
        len(res.record_loadings),
        len(res.thermal_states),
        len(res.phase_imbalances),
    )
    rows: List[Dict[str, Any]] = []
    for i in range(n):
        ef = res.electrical_features[i] if i < len(res.electrical_features) else None
        rl = res.record_loadings[i] if i < len(res.record_loadings) else None
        th = res.thermal_states[i] if i < len(res.thermal_states) else None
        pi = res.phase_imbalances[i] if i < len(res.phase_imbalances) else None

        ts = None
        for cand in (
            rl.loading_ratio_pu.timestamp if (rl and rl.loading_ratio_pu) else None,
            th.timestamp if th else None,
            ef.v_a_rms.timestamp if (ef and ef.v_a_rms) else None,
            ef.i_a_rms.timestamp if (ef and ef.i_a_rms) else None,
        ):
            if cand is not None:
                ts = cand.isoformat()
                break

        row: Dict[str, Any] = {
            "record_index": i,
            "timestamp": ts,
            "asset_id": res.asset_id,
        }
        row.update(_meas_fields(ef.v_a_rms if ef else None, "voltage_a"))
        row.update(_meas_fields(ef.i_a_rms if ef else None, "current_a"))
        row.update(_meas_fields(ef.apparent_power_kva if ef else None, "apparent_power"))
        row.update(_meas_fields(rl.loading_ratio_pu if rl else None, "loading_ratio"))
        row.update(_meas_fields(th.top_oil_temp_c if th else None, "top_oil_temp"))
        row.update(_meas_fields(th.modeled_top_oil_temp_c if th else None, "modeled_top_oil_temp"))
        cmur = (
            pi.current_magnitude_imbalance.max_deviation_percent
            if (pi and pi.current_magnitude_imbalance and pi.current_magnitude_imbalance.is_valid)
            else None
        )
        row.update(_meas_fields(cmur, "current_imbalance"))
        row["is_thermal_quarantined"] = th.is_thermal_quarantined if th is not None else None
        rows.append(row)
    return tuple(rows)


def generate_report(
    pipeline_result: ScientificPipelineResult,
    *,
    report_type: ReportType,
    generation_timestamp: datetime,
    is_synthetic: bool = False,
    limits: Optional[ReportExportLimits] = None,
    additional_limitations: Tuple[str, ...] = (),
) -> ReportPayload:
    """
    Pure, deterministic report builder derived strictly from ScientificPipelineResult.
    Never modifies pipeline_result, never invents missing fields, never truncates
    critical issues or critical anomaly events.
    """
    if not isinstance(pipeline_result, ScientificPipelineResult):
        raise ReportValidationError(
            f"pipeline_result must be a ScientificPipelineResult, got {type(pipeline_result).__name__}."
        )
    if not isinstance(report_type, ReportType):
        raise ReportValidationError(
            f"report_type must be a ReportType enum, got {report_type!r}."
        )
    _validate_strict_utc_timestamp(generation_timestamp, "generation_timestamp")
    if not isinstance(is_synthetic, bool):
        raise ReportValidationError("is_synthetic must be a bool.")
    eff_limits = limits if limits is not None else ReportExportLimits()
    if not isinstance(eff_limits, ReportExportLimits):
        raise ReportValidationError("limits must be a ReportExportLimits instance or None.")

    res = pipeline_result
    prov = res.provenance
    telemetry_digest = prov.telemetry_digest if prov is not None else None
    config_digest = res.config_digest
    stage_statuses = {k: (v.value if hasattr(v, "value") else str(v)) for k, v in sorted(res.stage_status.items())}

    # Issues (CRITICAL never truncated)
    critical_issues, non_crit_summary, issue_counts = _summarize_issues(res, eff_limits)

    # Evidence & quality tallies
    ev_counts, q_counts = _tally_evidence_and_quality(res)

    # Validation summary
    val_summary = _to_json_compatible(res.validation_summary) if res.validation_summary is not None else None

    # Anomaly events (CRITICAL never truncated)
    aa = res.anomaly_assessment
    crit_events: List[Dict[str, Any]] = []
    non_crit_events: List[Dict[str, Any]] = []
    anomaly_summary: Dict[str, Any] = {
        "available": aa is not None,
        "evaluation_status": aa.evaluation_status if aa is not None else "NOT_RUN",
        "anomaly_detected": aa.anomaly_detected if aa is not None else None,
        "drift_detected": aa.drift_detected if aa is not None else None,
        "total_events": 0,
        "critical_events": 0,
        "non_critical_events": 0,
        "detector_statuses": {},
    }
    if aa is not None:
        for ev in aa.events:
            compact_ev = serialize_compact_anomaly_event(ev)
            if ev.severity == IssueSeverity.CRITICAL:
                crit_events.append(compact_ev)
            else:
                non_crit_events.append(compact_ev)
        if len(crit_events) > eff_limits.max_critical_events_inline:
            raise ReportLimitExceededError(
                f"Critical anomaly event count ({len(crit_events)}) exceeds "
                f"max_critical_events_inline ({eff_limits.max_critical_events_inline}). "
                "Refusing to silently truncate critical events."
            )
        anomaly_summary["total_events"] = len(aa.events)
        anomaly_summary["critical_events"] = len(crit_events)
        anomaly_summary["non_critical_events"] = len(non_crit_events)
        anomaly_summary["detector_statuses"] = {
            k: {
                "status": v.status.value,
                "method_type": v.method_type.value,
                "event_count": v.event_count,
                "reason": v.reason,
            }
            for k, v in sorted(aa.detector_statuses.items())
        }

    # Decision recommendations
    da = res.decision_assessment
    recs: List[Dict[str, Any]] = []
    decision_summary: Dict[str, Any] = {
        "available": da is not None,
        "evaluation_status": da.evaluation_status.value if da is not None else "NOT_RUN",
        "policy_id": da.policy_id if da is not None else None,
        "policy_digest": da.policy_digest if da is not None else None,
        "total_recommendations": 0,
        "action_counts": {},
    }
    if da is not None:
        action_counts: Counter = Counter()
        for rec in da.recommendations:
            recs.append(serialize_compact_recommendation(rec))
            action_counts[rec.action_type.value] += 1
        decision_summary["total_recommendations"] = len(recs)
        decision_summary["action_counts"] = dict(sorted(action_counts.items()))

    # Metrics summary
    bl = res.batch_loading
    metrics_summary: Dict[str, Any] = {
        "record_count": len(res.electrical_features),
        "nominal_interval_seconds": res.nominal_interval_seconds,
        "overload_cycle_count": len(bl.overload_cycles) if bl is not None else None,
        "peak_loading_pu": _to_json_compatible(bl.loading_ratio_pu) if (bl and bl.loading_ratio_pu) else None,
        "thermal_state_count": len(res.thermal_states),
        "thermal_non_quarantined_count": sum(1 for t in res.thermal_states if not t.is_thermal_quarantined),
        "phase_imbalance_count": len(res.phase_imbalances),
    }

    # Traceability source references
    source_refs: List[ReportSourceRef] = [
        ReportSourceRef(
            source_kind="SCIENTIFIC_PIPELINE_RUN",
            source_id=res.run_id,
            run_id=res.run_id,
            telemetry_digest=telemetry_digest,
            config_digest=config_digest,
            detail=f"pipeline_version={res.pipeline_version}",
        )
    ]
    if telemetry_digest:
        source_refs.append(
            ReportSourceRef(
                source_kind="TELEMETRY_DIGEST",
                source_id=telemetry_digest,
                run_id=res.run_id,
                telemetry_digest=telemetry_digest,
            )
        )
    if config_digest:
        source_refs.append(
            ReportSourceRef(
                source_kind="CONFIG_DIGEST",
                source_id=config_digest,
                run_id=res.run_id,
                config_digest=config_digest,
            )
        )
    for ev in crit_events + non_crit_events:
        source_refs.append(
            ReportSourceRef(
                source_kind="ANOMALY_EVENT",
                source_id=ev["event_id"],
                run_id=res.run_id,
                detail=f"{ev['detector_id']}:{ev['channel_name']}",
            )
        )
    for rec in recs:
        source_refs.append(
            ReportSourceRef(
                source_kind="DECISION_RECOMMENDATION",
                source_id=rec["recommendation_id"],
                run_id=res.run_id,
                detail=f"{rec['rule_id']}:{rec['action_type']}",
            )
        )

    # Missing-data disclosures & limitations (honest, never fabricated)
    missing_disclosures: List[str] = []
    if res.asset_id is None:
        missing_disclosures.append("asset_id is unavailable.")
    if prov is None:
        missing_disclosures.append("ProvenanceMetadata / telemetry_digest is unavailable.")
    if config_digest is None:
        missing_disclosures.append("config_digest is unavailable.")
    if not res.thermal_states:
        missing_disclosures.append("Thermal states were not computed (missing thermal configuration or asset spec).")
    if aa is None:
        missing_disclosures.append("Anomaly assessment was not executed for this pipeline run.")
    if da is None:
        missing_disclosures.append("Operational decision-support assessment was not executed for this pipeline run.")
    missing_disclosures.append("Persistent audit storage and maintenance history are not configured.")

    limitations: List[str] = [
        "Report is generated in memory only; no durable database or blob artifact reference exists.",
        "PDF export is not implemented; supported formats are JSON, CSV, and semantic HTML.",
        "Human engineering review is required for all operational decisions.",
    ]
    if is_synthetic:
        limitations.insert(0, "SYNTHETIC DATA ONLY: Not field-validated utility telemetry or customer results.")
    limitations.extend(additional_limitations)

    has_partial_or_failed = any(
        st in ("PARTIAL", "FAILED_CLOSED", "INSUFFICIENT_EVIDENCE") for st in stage_statuses.values()
    )
    completeness = (
        ReportCompletenessStatus.PARTIAL_UPSTREAM
        if has_partial_or_failed
        else ReportCompletenessStatus.COMPLETE
    )

    report_id = _compute_report_id(
        report_type,
        res.run_id,
        res.asset_id,
        config_digest,
        telemetry_digest,
        generation_timestamp,
        is_synthetic,
    )

    return ReportPayload(
        schema_version=REPORT_SCHEMA_VERSION,
        report_id=report_id,
        report_type=report_type,
        storage_status=ReportStorageStatus.IN_MEMORY_GENERATED,
        completeness_status=completeness,
        is_synthetic=is_synthetic,
        run_id=res.run_id,
        asset_id=res.asset_id,
        generation_timestamp=generation_timestamp,
        pipeline_version=res.pipeline_version,
        config_digest=config_digest,
        telemetry_digest=telemetry_digest,
        time_window_start=res.time_window_start,
        time_window_end=res.time_window_end,
        stage_statuses=stage_statuses,
        validation_summary=val_summary,
        evidence_counts=ev_counts,
        quality_counts=q_counts,
        issue_counts=issue_counts,
        critical_issues=tuple(critical_issues),
        non_critical_issue_summary=non_crit_summary,
        anomaly_summary=anomaly_summary,
        critical_anomaly_events=tuple(crit_events),
        non_critical_anomaly_events=tuple(non_crit_events),
        decision_summary=decision_summary,
        recommendations=tuple(recs),
        metrics_summary=metrics_summary,
        record_rows=_build_record_rows(res),
        source_refs=tuple(source_refs),
        known_limitations=tuple(limitations),
        missing_data_disclosures=tuple(missing_disclosures),
        requires_human_review=True,
    )
