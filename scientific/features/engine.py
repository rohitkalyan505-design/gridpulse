"""
GridPulse — Electrical Calculation Engine
Part of scientific.features.

Coordinates deterministic electrical calculations on validated telemetry records.
Guarantees:
- Output evidence is strictly CALCULATED.
- Measured values are preserved as MEASURED and never silently overwritten.
- Both measured and calculated quantities coexist in ElectricalFeaturesResult.
- Missing inputs produce structured ProcessingIssue diagnostics without zero-fill.
"""

from datetime import datetime
import math
from typing import Any, Dict, List, Optional, Tuple

from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import EvidenceClassification, IssueSeverity, MeasurementQuality
from scientific.contracts.issues import ERR_ASSET_ID_MISMATCH, ProcessingIssue
from scientific.contracts.measurement import CANONICAL_UNITS, Measurement
from scientific.contracts.results import ElectricalFeaturesResult, TransformerLoadingResult
from scientific.features.calculations import (
    _UNUSABLE_QUALITIES,
    _is_finite_number,
    calculate_apparent_power,
    calculate_power_factor,
    calculate_three_phase_average_current,
    calculate_three_phase_average_voltage,
)
from scientific.features.loading import (
    DEFAULT_NOMINAL_INTERVAL_SECONDS,
    calculate_batch_loading,
    calculate_record_loading,
)
from scientific.validation.contracts import ValidatedTelemetryBatch, ValidatedTelemetryRecord

# Derived directly from the single CANONICAL_UNITS registry (zero competing unit table).
# Preserve exact SI casing so milli ("m") and mega ("M") prefixes are never conflated.
_APPARENT_POWER_UNITS = frozenset(
    symbol
    for symbol, meta in CANONICAL_UNITS.items()
    if meta.dimension == "apparent_power"
)


def _is_valid_unit_for_dimension(unit: Optional[str], expected_dimension: Optional[str]) -> bool:
    if expected_dimension is None:
        return True
    if not unit or not isinstance(unit, str):
        return False
    clean = unit.strip()
    if expected_dimension == "apparent_power":
        return clean in _APPARENT_POWER_UNITS
    meta = CANONICAL_UNITS.get(clean)
    return meta is not None and meta.dimension == expected_dimension


def _is_usable_measurement(
    meas: Optional[Measurement[float]],
    *,
    require_non_negative: bool = False,
    expected_dimension: Optional[str] = None,
) -> bool:
    """
    Explicitly evaluates presence, numeric validity, quality, evidence, optional
    non-negativity, and optional physical unit dimension (via CANONICAL_UNITS).
    Zero (0.0) is treated as a valid measurement, never falsy.
    """
    if meas is None or meas.value is None:
        return False
    if not _is_finite_number(meas.value):
        return False
    if meas.quality in _UNUSABLE_QUALITIES or meas.evidence == EvidenceClassification.UNKNOWN:
        return False
    if not _is_valid_unit_for_dimension(meas.unit, expected_dimension):
        return False
    if require_non_negative and meas.value < 0.0:
        return False
    return True


def _resolve_primary_measurement(
    measured: Optional[Measurement[float]],
    calculated: Optional[Measurement[float]],
    field_name: str,
    timestamp: datetime,
    issues: List[ProcessingIssue],
    *,
    require_non_negative: bool = False,
    expected_dimension: Optional[str] = None,
) -> Optional[Measurement[float]]:
    """
    Founder-approved measured-versus-calculated primary selection policy (S-11.4 / S-11.5):
    - Case A: Usable measured -> primary is measured (preserves MEASURED evidence & quality).
    - Case B: Present but defective/unusable measured + usable calculated ->
              primary is calculated (preserves CALCULATED/propagated evidence) and emits
              explicit diagnostic warning(s) without hiding the defective measured value.
    - Case C: Defective/unusable measured + unavailable/unusable calculated -> returns None.
    - Case D: Absent (or MISSING) measured + usable calculated -> primary is calculated
              without reporting a defective meter.
    - Case E: Both usable -> primary is measured; both values remain preserved in their
              coexistence fields without inventing a universal electrical tolerance.
    """
    calc_usable = _is_usable_measurement(
        calculated, require_non_negative=require_non_negative, expected_dimension=expected_dimension
    )
    meas_is_absent_or_missing = measured is None or measured.quality == MeasurementQuality.MISSING

    if meas_is_absent_or_missing:
        return calculated if calc_usable else None

    if _is_usable_measurement(
        measured, require_non_negative=require_non_negative, expected_dimension=expected_dimension
    ):
        # Case A / Case E: measured is usable and remains primary.
        return measured

    # Measured is present but defective/unusable: diagnose explicitly.
    if expected_dimension is not None and not _is_valid_unit_for_dimension(measured.unit, expected_dimension):
        reason = f"incompatible unit '{measured.unit}' for {expected_dimension}"
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message=(
                    f"Measured {field_name} has incompatible unit '{measured.unit}' "
                    f"for dimension '{expected_dimension}'."
                ),
                field_name=field_name,
                timestamp=timestamp,
            )
        )
    elif require_non_negative and _is_finite_number(measured.value) and measured.value < 0.0:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_PHYSICAL_DOMAIN_VIOLATION",
                message=(
                    f"Measured {field_name} magnitude cannot be negative "
                    f"(got {measured.value} {measured.unit}). Silent conversion to abs() is prohibited."
                ),
                field_name=field_name,
                timestamp=timestamp,
            )
        )
        reason = f"negative measured magnitude ({measured.value} {measured.unit})"
    else:
        reason = f"quality={measured.quality.value}, evidence={measured.evidence.value}"
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="WARN_UNUSABLE_MEASURED_VALUE",
                message=(
                    f"Measured {field_name} is unusable ({reason}) and is preserved in its "
                    f"dedicated measured field for diagnostics."
                ),
                field_name=field_name,
                timestamp=timestamp,
            )
        )

    if calc_usable:
        # Case B: fall back explicitly to valid calculated alternative.
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="WARN_CALCULATED_FALLBACK_USED",
                message=(
                    f"Using calculated {field_name} (evidence={calculated.evidence.value}) as primary "
                    f"because measured {field_name} is unusable ({reason})."
                ),
                field_name=field_name,
                timestamp=timestamp,
            )
        )
        return calculated

    # Case C: neither measured nor calculated is usable.
    return None



class ElectricalCalculationEngine:
    """
    Deterministic electrical calculation engine for GridPulse.
    Transforms validated telemetry into ElectricalFeaturesResult containing
    closed-form calculated quantities alongside preserved measured quantities.
    """

    def __init__(self, asset_spec: Optional[TransformerAssetSpec] = None) -> None:
        self.asset_spec = asset_spec

    def compute_record_features(
        self,
        record: ValidatedTelemetryRecord,
        asset_id: Optional[str] = None,
    ) -> Tuple[ElectricalFeaturesResult, List[ProcessingIssue]]:
        """
        Executes deterministic electrical engineering calculations for a single validated record.
        """
        issues: List[ProcessingIssue] = []
        eff_asset_id = asset_id or record.asset_id
        timestamp = record.timestamp
        provenance_dict: Dict[str, Any] = {}

        # 1. Preserve metered phase quantities
        v_a = record.voltage_a
        v_b = record.voltage_b
        v_c = record.voltage_c
        i_a = record.current_a
        i_b = record.current_b
        i_c = record.current_c
        freq = record.frequency
        p = record.active_power_kw
        q = record.reactive_power_kvar

        # 2. Check for directly measured apparent power and power factor
        measured_s: Optional[Measurement[float]] = None
        # Check if record has direct apparent power metered
        if hasattr(record, "apparent_power_kva") and record.apparent_power_kva is not None:
            measured_s = record.apparent_power_kva

        measured_pf: Optional[Measurement[float]] = None
        if record.power_factor is not None:
            # If power factor was directly provided in telemetry, preserve as measured
            measured_pf = record.power_factor

        # 3. Calculate apparent power: S = hypot(P, Q)
        calculated_s: Optional[Measurement[float]] = None
        s_calc, s_issues = calculate_apparent_power(p, q, eff_asset_id, timestamp)
        issues.extend(s_issues)
        if s_calc is not None:
            calculated_s = s_calc
            provenance_dict["apparent_power_from_p_q"] = s_calc.metadata

        # 4. Resolve effective S for PF calculation (M-01 founder decision):
        #    Prefer usable, non-negative, unit-valid measured S; fall back to usable calculated S.
        meas_s_usable = _is_usable_measurement(
            measured_s, require_non_negative=True, expected_dimension="apparent_power"
        )
        calc_s_usable = _is_usable_measurement(
            calculated_s, require_non_negative=True, expected_dimension="apparent_power"
        )
        effective_s_for_pf: Optional[Measurement[float]] = (
            measured_s if meas_s_usable else (calculated_s if calc_s_usable else None)
        )

        # 5. Calculate power factor: PF = P / S
        calculated_pf: Optional[Measurement[float]] = None
        pf_calc, pf_issues = calculate_power_factor(p, effective_s_for_pf, q, eff_asset_id, timestamp)
        issues.extend(pf_issues)
        if pf_calc is not None:
            calculated_pf = pf_calc
            provenance_dict["power_factor_from_p_s"] = pf_calc.metadata

        # 6. Calculate three-phase average phase RMS voltage: V_avg = (VA + VB + VC) / 3
        v_avg: Optional[Measurement[float]] = None
        v_calc, v_issues = calculate_three_phase_average_voltage(v_a, v_b, v_c, eff_asset_id, timestamp)
        issues.extend(v_issues)
        if v_calc is not None:
            v_avg = v_calc
            provenance_dict["average_phase_voltage_3p"] = v_calc.metadata

        # 7. Calculate three-phase average phase RMS current: I_avg = (IA + IB + IC) / 3
        i_avg: Optional[Measurement[float]] = None
        i_calc, i_issues = calculate_three_phase_average_current(i_a, i_b, i_c, eff_asset_id, timestamp)
        issues.extend(i_issues)
        if i_calc is not None:
            i_avg = i_calc
            provenance_dict["average_phase_current_3p"] = i_calc.metadata

        # 8. Primary resolution preserving coexistence (explicit usability, never truthiness):
        primary_s = _resolve_primary_measurement(
            measured=measured_s,
            calculated=calculated_s,
            field_name="apparent_power",
            timestamp=timestamp,
            issues=issues,
            require_non_negative=True,
            expected_dimension="apparent_power",
        )
        primary_pf = _resolve_primary_measurement(
            measured=measured_pf,
            calculated=calculated_pf,
            field_name="power_factor",
            timestamp=timestamp,
            issues=issues,
            require_non_negative=False,
        )

        features = ElectricalFeaturesResult(
            is_computed=True,
            v_a_rms=v_a,
            v_b_rms=v_b,
            v_c_rms=v_c,
            v_avg_rms=v_avg,
            i_a_rms=i_a,
            i_b_rms=i_b,
            i_c_rms=i_c,
            i_avg_rms=i_avg,
            active_power_kw=p,
            reactive_power_kvar=q,
            apparent_power_kva=primary_s,
            power_factor=primary_pf,
            frequency_hz=freq,
            # Explicit coexistence fields
            apparent_power_measured_kva=measured_s,
            apparent_power_calculated_kva=calculated_s,
            power_factor_measured=measured_pf,
            power_factor_calculated=calculated_pf,
            calculation_provenance=provenance_dict,
            asset_id=eff_asset_id,
        )

        return features, issues

    def compute_batch_features(
        self,
        batch: ValidatedTelemetryBatch,
    ) -> Tuple[List[ElectricalFeaturesResult], List[ProcessingIssue]]:
        """
        Executes deterministic electrical engineering calculations for all records in a batch.
        Rejects batches whose records do not share the exact batch asset_id.
        """
        all_features: List[ElectricalFeaturesResult] = []
        all_issues: List[ProcessingIssue] = []

        if (
            not isinstance(batch.asset_id, str)
            or not batch.asset_id
            or batch.asset_id != batch.asset_id.strip()
        ):
            all_issues.append(
                ProcessingIssue(
                    stage="features",
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_ASSET_ID_MISMATCH,
                    message=f"ValidatedTelemetryBatch has invalid asset_id {batch.asset_id!r}.",
                    field_name="asset_id",
                    timestamp=None,
                )
            )
            return [], all_issues

        for idx, rec in enumerate(batch.records):
            if (
                not isinstance(rec.asset_id, str)
                or not rec.asset_id
                or rec.asset_id != rec.asset_id.strip()
                or rec.asset_id != batch.asset_id
            ):
                all_issues.append(
                    ProcessingIssue(
                        stage="features",
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_ASSET_ID_MISMATCH,
                        message=(
                            f"Record at index {idx} has asset_id {rec.asset_id!r}, "
                            f"which does not match batch asset_id {batch.asset_id!r}."
                        ),
                        field_name="asset_id",
                        timestamp=rec.timestamp,
                    )
                )
        if all_issues:
            return [], all_issues

        for rec in batch.records:
            feat, rec_issues = self.compute_record_features(rec, batch.asset_id)
            all_features.append(feat)
            all_issues.extend(rec_issues)

        return all_features, all_issues

    def compute_record_loading(
        self,
        features: ElectricalFeaturesResult,
        asset_spec: Optional[TransformerAssetSpec] = None,
    ) -> Tuple[Optional[TransformerLoadingResult], List[ProcessingIssue]]:
        """
        Computes deterministic overall transformer loading for a single record feature result.
        """
        eff_spec = asset_spec or self.asset_spec
        if eff_spec is None:
            issue = ProcessingIssue(
                stage="loading_analysis",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="TransformerAssetSpec is required for loading calculation.",
                field_name="asset_spec",
            )
            return None, [issue]

        s_meas = features.apparent_power_kva
        if s_meas is None:
            issue = ProcessingIssue(
                stage="loading_analysis",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="Apparent power measurement is missing in ElectricalFeaturesResult.",
                field_name="apparent_power_kva",
            )
            return None, [issue]

        return calculate_record_loading(
            apparent_power=s_meas,
            asset_spec=eff_spec,
            timestamp=s_meas.timestamp,
        )

    def compute_batch_loading(
        self,
        features_list: List[ElectricalFeaturesResult],
        asset_spec: Optional[TransformerAssetSpec] = None,
        nominal_interval_seconds: float = DEFAULT_NOMINAL_INTERVAL_SECONDS,
        max_gap_seconds: Optional[float] = None,
    ) -> Tuple[TransformerLoadingResult, List[ProcessingIssue]]:
        """
        Computes deterministic batch-level transformer loading analytics including
        forward-interval time-weighted average loading, peak loading, and overload cycles.
        """
        eff_spec = asset_spec or self.asset_spec
        if eff_spec is None:
            issue = ProcessingIssue(
                stage="loading_analysis",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="TransformerAssetSpec is required for loading calculation.",
                field_name="asset_spec",
            )
            return TransformerLoadingResult(is_computed=False), [issue]

        return calculate_batch_loading(
            features_list=features_list,
            asset_spec=eff_spec,
            nominal_interval_seconds=nominal_interval_seconds,
            max_gap_seconds=max_gap_seconds,
        )

