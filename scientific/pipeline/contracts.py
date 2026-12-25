"""
GridPulse — Deterministic Scientific Pipeline Contracts
Defines input configuration and output result containers for end-to-end
orchestration of scientific Steps 1–6 without modifying existing contracts.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from scientific import __version__
from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    AgingStandardPreference,
    InsulationSystemType,
    ThermalModelStandard,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import _validate_strict_utc_timestamp
from scientific.contracts.provenance import EngineeringAssumption, ProvenanceMetadata
from scientific.contracts.results import (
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

    def __post_init__(self) -> None:
        _validate_strict_utc_timestamp(self.execution_timestamp, "execution_timestamp")
        if not isinstance(self.pipeline_version, str) or not self.pipeline_version.strip():
            raise ValueError("pipeline_version must be a non-empty string.")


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

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("run_id must be a deterministic non-empty string.")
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
            "stage_status": _to_json_compatible(self.stage_status),
            "provenance": _to_json_compatible(self.provenance),
            "validation_summary": _to_json_compatible(self.validation_summary),
            "electrical_features": _to_json_compatible(self.electrical_features),
            "record_loadings": _to_json_compatible(self.record_loadings),
            "batch_loading": _to_json_compatible(self.batch_loading),
            "phase_imbalances": _to_json_compatible(self.phase_imbalances),
            "thermal_states": _to_json_compatible(self.thermal_states),
            "issues": [_serialize_issue(issue) for issue in self.issues],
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
            issues=list(self.issues),
        )
