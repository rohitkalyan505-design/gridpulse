"""
GridPulse — Deterministic Scientific Pipeline Contracts
Defines input configuration and output result containers for end-to-end
orchestration of scientific Steps 1–6 without modifying existing contracts.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import math
from typing import Any, Dict, List, Optional, Tuple

from scientific import __version__
from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    AgingStandardPreference,
    InsulationSystemType,
    IssueSeverity,
    ThermalModelStandard,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import Measurement, _validate_strict_utc_timestamp
from scientific.contracts.provenance import EngineeringAssumption, ProvenanceMetadata
from scientific.contracts.results import (
    AnomalyAssessmentResult,
    ElectricalFeaturesResult,
    PhaseImbalanceResult,
    ScientificRunResult,
    ThermalStateResult,
    TransformerLoadingResult,
    ValidationSummary,
    _serialize_issue,
    _to_json_compatible,
)
from scientific.contracts.standards import StandardReference
from scientific.imbalance.contracts import DeratingConfiguration, ThreePhaseQuantity
from scientific.thermal.contracts import (
    ThermalModelParameters,
    validate_continuity_tolerance_seconds,
)
from scientific.validation.rules import ValidationConfig


COMPACT_SCHEMA_VERSION = "gridpulse.pipeline.compact.v1"
COMPACT_SERIALIZATION_MODE = "COMPACT_OPERATIONAL"
SUMMARY_SERIALIZATION_MODE = "SUMMARY_ONLY"


def _compact_measurement(m: Optional[Measurement[Any]]) -> Optional[Dict[str, Any]]:
    """Serializes a Measurement into a readable compact object without metadata duplication."""
    if m is None:
        return None
    return {
        "value": _to_json_compatible(m.value),
        "unit": m.unit,
        "quality": m.quality.value if isinstance(m.quality, Enum) else m.quality,
        "evidence": m.evidence.value if isinstance(m.evidence, Enum) else m.evidence,
    }


def _extract_record_timestamp(
    ef: Optional[ElectricalFeaturesResult],
    rl: Optional[TransformerLoadingResult],
    pi: Optional[PhaseImbalanceResult],
    th: Optional[ThermalStateResult],
) -> Optional[str]:
    """Extracts the authoritative record timestamp without inventing a fallback."""
    candidates: List[Optional[datetime]] = []
    if rl is not None and rl.loading_ratio_pu is not None:
        candidates.append(rl.loading_ratio_pu.timestamp)
    if th is not None:
        candidates.append(th.timestamp)
    if pi is not None:
        candidates.append(pi.timestamp)
    if ef is not None:
        for meas in (
            ef.active_power_kw,
            ef.reactive_power_kvar,
            ef.apparent_power_kva,
            ef.v_a_rms,
            ef.i_a_rms,
            ef.frequency_hz,
        ):
            if meas is not None:
                candidates.append(meas.timestamp)
    for ts in candidates:
        if ts is not None:
            return ts.isoformat()
    return None


def _summarize_issues(
    issues: List[ProcessingIssue],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
    """
    Separates CRITICAL issues (preserved individually in exact order) from
    WARNING/INFO/other issues (grouped deterministically by stage, code, severity).
    Tracks exact counts including issues without timestamps.
    """
    critical_issues: List[Dict[str, Any]] = []
    groups: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    counts = {
        "total": 0,
        "critical": 0,
        "warning": 0,
        "info": 0,
        "other": 0,
    }

    for issue in issues:
        counts["total"] += 1
        sev_str = issue.severity.value if isinstance(issue.severity, Enum) else str(issue.severity)
        if issue.severity == IssueSeverity.CRITICAL or sev_str == "CRITICAL":
            counts["critical"] += 1
            critical_issues.append(_serialize_issue(issue))
            continue

        if issue.severity == IssueSeverity.WARNING or sev_str == "WARNING":
            counts["warning"] += 1
        elif issue.severity == IssueSeverity.INFO or sev_str == "INFO":
            counts["info"] += 1
        else:
            counts["other"] += 1

        key = (issue.stage, issue.code, sev_str)
        entry = groups.get(key)
        if entry is None:
            entry = {
                "stage": issue.stage,
                "code": issue.code,
                "severity": sev_str,
                "count": 0,
                "timestamped_count": 0,
                "missing_timestamp_count": 0,
                "first_timestamp": None,
                "last_timestamp": None,
                "sample_message": issue.message,
                "_first_dt": None,
                "_last_dt": None,
            }
            groups[key] = entry

        entry["count"] += 1
        if issue.timestamp is None:
            entry["missing_timestamp_count"] += 1
        else:
            entry["timestamped_count"] += 1
            if entry["_first_dt"] is None or issue.timestamp < entry["_first_dt"]:
                entry["_first_dt"] = issue.timestamp
                entry["first_timestamp"] = issue.timestamp.isoformat()
            if entry["_last_dt"] is None or issue.timestamp > entry["_last_dt"]:
                entry["_last_dt"] = issue.timestamp
                entry["last_timestamp"] = issue.timestamp.isoformat()

    issue_summary: List[Dict[str, Any]] = []
    for key in sorted(groups):
        entry = groups[key]
        issue_summary.append(
            {
                "stage": entry["stage"],
                "code": entry["code"],
                "severity": entry["severity"],
                "count": entry["count"],
                "timestamped_count": entry["timestamped_count"],
                "missing_timestamp_count": entry["missing_timestamp_count"],
                "first_timestamp": entry["first_timestamp"],
                "last_timestamp": entry["last_timestamp"],
                "sample_message": entry["sample_message"],
            }
        )

    return critical_issues, issue_summary, counts


def _validate_optional_strict_utc_keys(
    mapping: Optional[Dict[datetime, Any]],
    label: str,
) -> None:
    """Enforces that every timestamp key in a sidecar mapping is strictly UTC."""
    if mapping is None:
        return
    if not isinstance(mapping, dict):
        raise ValueError(f"{label} must be a dict keyed by strict UTC datetime or None.")
    for key in mapping:
        _validate_strict_utc_timestamp(key, f"{label} key")


@dataclass(frozen=True)
class ThermalPipelineConfig:
    """
    Explicit configuration required to execute Step 5 (Thermal & Aging).
    No standards or insulation classes are defaulted or invented.
    Sidecar temperature mappings are keyed strictly by UTC observation datetime.
    """

    insulation_system: InsulationSystemType
    thermal_model_standard: ThermalModelStandard
    aging_standard: AgingStandardPreference
    thermal_parameters: Optional[ThermalModelParameters] = None
    continuity_tolerance_seconds: float = 900.0
    initial_prior_thermal_state: Optional[ThermalStateResult] = None
    ambient_temp_by_ts: Optional[Dict[datetime, Optional[float]]] = None
    top_oil_temp_by_ts: Optional[Dict[datetime, Optional[float]]] = None
    hot_spot_temp_by_ts: Optional[Dict[datetime, Optional[float]]] = None

    def __post_init__(self) -> None:
        validate_continuity_tolerance_seconds(self.continuity_tolerance_seconds)
        _validate_optional_strict_utc_keys(self.ambient_temp_by_ts, "ambient_temp_by_ts")
        _validate_optional_strict_utc_keys(self.top_oil_temp_by_ts, "top_oil_temp_by_ts")
        _validate_optional_strict_utc_keys(self.hot_spot_temp_by_ts, "hot_spot_temp_by_ts")


@dataclass(frozen=True)
class ImbalancePipelineConfig:
    """
    Optional sidecar inputs for Step 6 (Phase Imbalance & Symmetrical Components).
    Sidecar phasor mappings are keyed strictly by UTC observation datetime.
    """

    voltage_phasors_by_ts: Optional[Dict[datetime, ThreePhaseQuantity]] = None
    current_phasors_by_ts: Optional[Dict[datetime, ThreePhaseQuantity]] = None
    derating_config: Optional[DeratingConfiguration] = None

    def __post_init__(self) -> None:
        _validate_optional_strict_utc_keys(self.voltage_phasors_by_ts, "voltage_phasors_by_ts")
        _validate_optional_strict_utc_keys(self.current_phasors_by_ts, "current_phasors_by_ts")


@dataclass(frozen=True)
class ScientificPipelineConfig:
    """
    Configuration for running the deterministic Steps 1–6 scientific pipeline.
    execution_timestamp is mandatory and strictly UTC (zero wall-clock fallback).
    """

    execution_timestamp: datetime
    asset_spec: Optional[TransformerAssetSpec] = None
    validation_config: Optional[ValidationConfig] = None
    strict_parsing: bool = False
    max_gap_seconds: Optional[float] = None
    thermal_config: Optional[ThermalPipelineConfig] = None
    imbalance_config: Optional[ImbalancePipelineConfig] = None
    pipeline_version: str = __version__
    standards_referenced: List[StandardReference] = field(default_factory=list)
    assumptions_applied: List[EngineeringAssumption] = field(default_factory=list)
    anomaly_config: Optional[Any] = None
    anomaly_baseline_spec: Optional[Any] = None
    decision_policy: Optional[Any] = None
    decision_operational_context: Optional[Any] = None
    decision_tenant_id: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_strict_utc_timestamp(self.execution_timestamp, "execution_timestamp")
        if not isinstance(self.pipeline_version, str) or not self.pipeline_version.strip():
            raise ValueError("pipeline_version must be a non-empty string.")
        if self.anomaly_config is not None:
            from scientific.anomaly.contracts import AnomalyDetectionConfig
            if not isinstance(self.anomaly_config, AnomalyDetectionConfig):
                raise TypeError(
                    f"anomaly_config must be an AnomalyDetectionConfig instance or None, "
                    f"got {type(self.anomaly_config).__name__}."
                )
        if self.anomaly_baseline_spec is not None:
            from scientific.anomaly.contracts import AnomalyBaselineSpec
            if not isinstance(self.anomaly_baseline_spec, AnomalyBaselineSpec):
                raise TypeError(
                    f"anomaly_baseline_spec must be an AnomalyBaselineSpec instance or None, "
                    f"got {type(self.anomaly_baseline_spec).__name__}."
                )
            if self.anomaly_config is None:
                raise ValueError(
                    "anomaly_baseline_spec requires anomaly_config to be supplied; "
                    "a baseline specification cannot be attached when anomaly detection is disabled."
                )
        if self.decision_policy is not None:
            from scientific.decisions.contracts import DecisionPolicyConfig
            if not isinstance(self.decision_policy, DecisionPolicyConfig):
                raise TypeError(
                    f"decision_policy must be a DecisionPolicyConfig instance or None, "
                    f"got {type(self.decision_policy).__name__}."
                )
        if self.decision_operational_context is not None:
            from scientific.decisions.contracts import OperationalContext
            if not isinstance(self.decision_operational_context, OperationalContext):
                raise TypeError(
                    f"decision_operational_context must be an OperationalContext instance or None, "
                    f"got {type(self.decision_operational_context).__name__}."
                )
            if self.decision_policy is None:
                raise ValueError(
                    "decision_operational_context requires decision_policy to be supplied; "
                    "operational context cannot be attached when decision support is disabled (J3)."
                )
        if self.decision_tenant_id is not None:
            if (
                not isinstance(self.decision_tenant_id, str)
                or not self.decision_tenant_id
                or self.decision_tenant_id != self.decision_tenant_id.strip()
            ):
                raise ValueError(
                    f"decision_tenant_id must be a non-empty trimmed string or None, got {self.decision_tenant_id!r}."
                )
            if self.decision_policy is None:
                raise ValueError(
                    "decision_tenant_id requires decision_policy to be supplied."
                )


@dataclass(frozen=True)
class ScientificPipelineResult:
    """
    Unified immutable batch result container for the deterministic Steps 1–6 pipeline.
    Preserves full per-record outputs alongside aggregate loading, validation summary,
    provenance, stage statuses, and ordered processing issues.

    Coexists alongside ScientificRunResult without altering the existing contract.
    """

    run_id: str
    asset_id: Optional[str]
    time_window_start: Optional[datetime]
    time_window_end: Optional[datetime]
    pipeline_version: str
    provenance: Optional[ProvenanceMetadata]
    validation_summary: Optional[ValidationSummary]
    electrical_features: List[ElectricalFeaturesResult] = field(default_factory=list)
    record_loadings: List[TransformerLoadingResult] = field(default_factory=list)
    batch_loading: Optional[TransformerLoadingResult] = None
    phase_imbalances: List[PhaseImbalanceResult] = field(default_factory=list)
    thermal_states: List[ThermalStateResult] = field(default_factory=list)
    issues: List[ProcessingIssue] = field(default_factory=list)
    stage_status: Dict[str, str] = field(default_factory=dict)
    config_digest: Optional[str] = None
    nominal_interval_seconds: Optional[float] = None
    anomaly_assessment: Optional[AnomalyAssessmentResult] = None
    decision_assessment: Optional[Any] = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("run_id must be a deterministic non-empty string.")
        if self.nominal_interval_seconds is not None:
            if isinstance(self.nominal_interval_seconds, bool) or not isinstance(
                self.nominal_interval_seconds, (int, float)
            ):
                raise ValueError(
                    "nominal_interval_seconds must be a strictly positive finite number (not bool) or None, "
                    f"got {self.nominal_interval_seconds!r}."
                )
            try:
                numeric_interval = float(self.nominal_interval_seconds)
            except OverflowError as ex:
                raise ValueError(
                    "nominal_interval_seconds must be a strictly positive finite number or None."
                ) from ex
            if not math.isfinite(numeric_interval) or numeric_interval <= 0.0:
                raise ValueError(
                    "nominal_interval_seconds must be a strictly positive finite number or None, "
                    f"got {self.nominal_interval_seconds!r}."
                )
        if self.config_digest is not None:
            if (
                not isinstance(self.config_digest, str)
                or len(self.config_digest) != 64
                or not all(c in "0123456789abcdefABCDEF" for c in self.config_digest)
            ):
                raise ValueError(
                    f"config_digest must be a 64-character SHA-256 hex string or None, got {self.config_digest!r}."
                )
        if self.time_window_start is not None:
            _validate_strict_utc_timestamp(self.time_window_start, "time_window_start")
        if self.time_window_end is not None:
            _validate_strict_utc_timestamp(self.time_window_end, "time_window_end")
        if (
            self.time_window_start is not None
            and self.time_window_end is not None
            and self.time_window_end < self.time_window_start
        ):
            raise ValueError("time_window_end cannot precede time_window_start.")

    def to_dict(self) -> Dict[str, Any]:
        """
        Serializes the pipeline result losslessly using the existing strict-JSON
        helpers from scientific.contracts.results (exact built-in str keys only).
        """
        return {
            "run_id": self.run_id,
            "asset_id": self.asset_id,
            "time_window_start": (
                self.time_window_start.isoformat()
                if self.time_window_start is not None
                else None
            ),
            "time_window_end": (
                self.time_window_end.isoformat()
                if self.time_window_end is not None
                else None
            ),
            "pipeline_version": self.pipeline_version,
            "config_digest": self.config_digest,
            "nominal_interval_seconds": _to_json_compatible(self.nominal_interval_seconds),
            "stage_status": _to_json_compatible(self.stage_status),
            "provenance": _to_json_compatible(self.provenance),
            "validation_summary": _to_json_compatible(self.validation_summary),
            "electrical_features": _to_json_compatible(self.electrical_features),
            "record_loadings": _to_json_compatible(self.record_loadings),
            "batch_loading": _to_json_compatible(self.batch_loading),
            "phase_imbalances": _to_json_compatible(self.phase_imbalances),
            "thermal_states": _to_json_compatible(self.thermal_states),
            "anomaly_assessment": _to_json_compatible(self.anomaly_assessment),
            "decision_assessment": _to_json_compatible(self.decision_assessment),
            "issues": [_serialize_issue(issue) for issue in self.issues],
        }

    def to_compact_dict(
        self,
        *,
        include_records: bool = True,
        anomaly_warning_info_cap: int = 50,
        anomaly_critical_page_size: Optional[int] = None,
        anomaly_critical_max_page_bytes: Optional[int] = None,
        anomaly_critical_page_index: int = 0,
        decision_page_size: Optional[int] = None,
        decision_max_page_bytes: Optional[int] = None,
        decision_page_index: int = 0,
        audit_artifact_ref: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Serializes an explicitly versioned compact operational payload while
        leaving full-audit to_dict() completely unchanged.

        - When include_records=False, switches mode to SUMMARY_ONLY and omits
          the per-record timeseries array (keeping record_count, batch_loading,
          validation, provenance, critical issues, exact issue counts, and
          paginated anomaly/decision assessments intact).
        - Uses readable measurement objects ({value, unit, quality, evidence}).
        - Preserves every CRITICAL issue individually in execution order.
        - Deterministically summarizes WARNING/INFO issues with exact counts,
          first/last timestamps, and missing-timestamp accounting.
        - Keeps audit_artifact_ref=None until an audit artifact is actually persisted.
        """
        if not isinstance(include_records, bool):
            raise ValueError(f"include_records must be a bool, got {type(include_records).__name__}.")

        critical_issues, issue_summary, issue_counts = _summarize_issues(self.issues)

        n_records = max(
            len(self.electrical_features),
            len(self.record_loadings),
            len(self.phase_imbalances),
            len(self.thermal_states),
        )
        compact_records: List[Dict[str, Any]] = []
        if include_records:
            for idx in range(n_records):
                ef = self.electrical_features[idx] if idx < len(self.electrical_features) else None
                rl = self.record_loadings[idx] if idx < len(self.record_loadings) else None
                pi = self.phase_imbalances[idx] if idx < len(self.phase_imbalances) else None
                th = self.thermal_states[idx] if idx < len(self.thermal_states) else None

                cmur = (
                    pi.current_magnitude_imbalance.max_deviation_percent
                    if (pi is not None and pi.current_magnitude_imbalance is not None)
                    else None
                )
                pvur = (
                    pi.phase_voltage_unbalance_rate_pvur
                    if pi is not None
                    else None
                )
                if pvur is None and pi is not None and pi.voltage_magnitude_imbalance is not None:
                    pvur = pi.voltage_magnitude_imbalance.max_deviation_percent

                compact_records.append(
                    {
                        "index": idx,
                        "timestamp": _extract_record_timestamp(ef, rl, pi, th),
                        "electrical": (
                            {
                                "is_computed": ef.is_computed,
                                "v_avg_rms": _compact_measurement(ef.v_avg_rms),
                                "i_avg_rms": _compact_measurement(ef.i_avg_rms),
                                "active_power_kw": _compact_measurement(ef.active_power_kw),
                                "reactive_power_kvar": _compact_measurement(ef.reactive_power_kvar),
                                "apparent_power_kva": _compact_measurement(ef.apparent_power_kva),
                                "power_factor": _compact_measurement(ef.power_factor),
                                "power_factor_calculated": _compact_measurement(ef.power_factor_calculated),
                                "frequency_hz": _compact_measurement(ef.frequency_hz),
                            }
                            if ef is not None
                            else None
                        ),
                        "loading": (
                            {
                                "is_computed": rl.is_computed,
                                "loading_ratio_pu": _compact_measurement(rl.loading_ratio_pu),
                                "loading_percent": _compact_measurement(rl.loading_percent),
                                "loading_state": _to_json_compatible(rl.loading_state),
                                "is_overloaded": rl.is_overloaded,
                                "is_emergency": rl.is_emergency,
                            }
                            if rl is not None
                            else None
                        ),
                        "thermal": (
                            {
                                "is_computed": th.is_computed,
                                "is_continuity_break": th.is_continuity_break,
                                "is_thermal_quarantined": th.is_thermal_quarantined,
                                "is_integration_complete": th.is_integration_complete,
                                "ambient_temp_c": _compact_measurement(th.ambient_temp_c),
                                "top_oil_temp_c": _compact_measurement(th.top_oil_temp_c),
                                "hot_spot_temp_c": _compact_measurement(th.hot_spot_temp_c),
                                "top_oil_rise_k": _compact_measurement(th.top_oil_rise_k),
                                "hot_spot_rise_k": _compact_measurement(th.hot_spot_rise_k),
                                "aging_acceleration_factor_faa": _compact_measurement(
                                    th.aging_acceleration_factor_faa
                                ),
                                "relative_ageing_rate_v": _compact_measurement(th.relative_ageing_rate_v),
                                "cumulative_aging_hours": _compact_measurement(th.cumulative_aging_hours),
                                "loss_of_life_percent": _compact_measurement(th.loss_of_life_percent),
                            }
                            if th is not None
                            else None
                        ),
                        "imbalance": (
                            {
                                "is_computed": pi.is_computed,
                                "pvur": _compact_measurement(pvur),
                                "cmur": _compact_measurement(cmur),
                                "vuf": _compact_measurement(pi.voltage_unbalance_factor_vuf),
                                "cuf": _compact_measurement(pi.current_unbalance_factor_cuf),
                                "neutral_current_a": _compact_measurement(pi.neutral_current_a),
                                "derating_factor_pu": _compact_measurement(pi.derating_factor_pu),
                            }
                            if pi is not None
                            else None
                        ),
                    }
                )

        bl = self.batch_loading
        compact_batch_loading = (
            {
                "is_computed": bl.is_computed,
                "loading_ratio_pu": _compact_measurement(bl.loading_ratio_pu),
                "loading_percent": _compact_measurement(bl.loading_percent),
                "loading_state": _to_json_compatible(bl.loading_state),
                "total_apparent_power_kva": _compact_measurement(bl.total_apparent_power_kva),
                "time_weighted_average_loading_pu": _compact_measurement(
                    bl.time_weighted_average_loading_pu
                ),
                "peak_loading_ratio_pu": _compact_measurement(bl.peak_loading_ratio_pu),
                "peak_loading_timestamp": (
                    bl.peak_loading_timestamp.isoformat()
                    if bl.peak_loading_timestamp is not None
                    else None
                ),
                "is_overloaded": bl.is_overloaded,
                "is_emergency": bl.is_emergency,
                "total_overload_duration_seconds": _to_json_compatible(
                    bl.total_overload_duration_seconds
                ),
                "overload_cycles_count": len(bl.overload_cycles),
            }
            if bl is not None
            else None
        )

        prov = self.provenance
        compact_provenance = (
            {
                "pipeline_version": prov.pipeline_version,
                "execution_timestamp": prov.execution_timestamp.isoformat(),
                "telemetry_digest": prov.telemetry_digest,
                "asset_id": prov.asset_id,
                "evidence_tally": _to_json_compatible(prov.evidence_tally),
                "standards_referenced_count": len(prov.standards_referenced),
                "assumptions_applied_count": len(prov.assumptions_applied),
            }
            if prov is not None
            else None
        )

        compact_anomaly: Optional[Dict[str, Any]] = None
        if self.anomaly_assessment is not None:
            from scientific.anomaly.serialization import serialize_compact_anomaly_assessment
            compact_anomaly = serialize_compact_anomaly_assessment(
                self.anomaly_assessment,
                warning_info_cap=anomaly_warning_info_cap,
                critical_page_size=anomaly_critical_page_size,
                critical_max_page_bytes=anomaly_critical_max_page_bytes,
                critical_page_index=anomaly_critical_page_index,
                audit_artifact_ref=audit_artifact_ref,
            )

        compact_decision: Optional[Dict[str, Any]] = None
        if self.decision_assessment is not None:
            from scientific.decisions.serialization import serialize_compact_decision_assessment
            compact_decision = serialize_compact_decision_assessment(
                self.decision_assessment,
                page_size=decision_page_size,
                max_page_bytes=decision_max_page_bytes,
                page_index=decision_page_index,
                audit_artifact_ref=audit_artifact_ref,
            )

        omissions = [
            "measurement.metadata",
            "measurement.sensor_id",
            "measurement.timestamp",
            "per_record.calculation_provenance",
            "per_record.overload_cycles_detail",
            "per_record.nested_phase_and_symmetrical_substructures",
            "non_critical_issue_instances",
            "provenance.standards_and_assumptions_detail",
        ]
        if compact_anomaly is not None:
            for item in compact_anomaly.get("omissions", []):
                tag = f"anomaly.{item}"
                if tag not in omissions:
                    omissions.append(tag)
        if compact_decision is not None:
            for item in compact_decision.get("omissions", []):
                tag = f"decision.{item}"
                if tag not in omissions:
                    omissions.append(tag)

        if not include_records:
            omissions.append("per_record.timeseries_array")

        return {
            "schema_version": COMPACT_SCHEMA_VERSION,
            "mode": COMPACT_SERIALIZATION_MODE if include_records else SUMMARY_SERIALIZATION_MODE,
            "records_included": include_records,
            "audit_artifact_ref": audit_artifact_ref,
            "run_id": self.run_id,
            "asset_id": self.asset_id,
            "time_window_start": (
                self.time_window_start.isoformat()
                if self.time_window_start is not None
                else None
            ),
            "time_window_end": (
                self.time_window_end.isoformat()
                if self.time_window_end is not None
                else None
            ),
            "pipeline_version": self.pipeline_version,
            "telemetry_digest": prov.telemetry_digest if prov is not None else None,
            "config_digest": self.config_digest,
            "execution_timestamp": (
                prov.execution_timestamp.isoformat() if prov is not None else None
            ),
            "stage_status": _to_json_compatible(self.stage_status),
            "validation_summary": _to_json_compatible(self.validation_summary),
            "provenance": compact_provenance,
            "evidence_tally": (
                _to_json_compatible(prov.evidence_tally) if prov is not None else {}
            ),
            "batch_loading": compact_batch_loading,
            "anomaly_assessment": compact_anomaly,
            "decision_assessment": compact_decision,
            "record_count": n_records,
            "records": compact_records,
            "issue_counts": issue_counts,
            "critical_issues": critical_issues,
            "issue_summary": issue_summary,
            "omissions": omissions,
        }

    def to_single_record_run_result(self, index: int = -1) -> Optional[ScientificRunResult]:
        """
        Projects a single record slot into the existing ScientificRunResult contract
        when provenance, validation summary, asset_id, and strict UTC window exist.
        Returns None when required projection fields are unavailable.
        """
        if (
            self.asset_id is None
            or self.provenance is None
            or self.validation_summary is None
            or self.time_window_start is None
            or self.time_window_end is None
        ):
            return None

        ef = (
            self.electrical_features[index]
            if self.electrical_features and -len(self.electrical_features) <= index < len(self.electrical_features)
            else None
        )
        tl = (
            self.batch_loading
            if self.batch_loading is not None
            else (
                self.record_loadings[index]
                if self.record_loadings and -len(self.record_loadings) <= index < len(self.record_loadings)
                else None
            )
        )
        th = (
            self.thermal_states[index]
            if self.thermal_states and -len(self.thermal_states) <= index < len(self.thermal_states)
            else None
        )
        pi = (
            self.phase_imbalances[index]
            if self.phase_imbalances and -len(self.phase_imbalances) <= index < len(self.phase_imbalances)
            else None
        )
        return ScientificRunResult(
            run_id=self.run_id,
            asset_id=self.asset_id,
            time_window_start=self.time_window_start,
            time_window_end=self.time_window_end,
            pipeline_version=self.pipeline_version,
            provenance=self.provenance,
            validation_summary=self.validation_summary,
            electrical_features=ef,
            transformer_loading=tl,
            thermal_state=th,
            phase_imbalance=pi,
            anomaly_assessment=self.anomaly_assessment,
            issues=list(self.issues),
        )
