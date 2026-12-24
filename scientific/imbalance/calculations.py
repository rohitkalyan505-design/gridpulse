"""
GridPulse — Deterministic Phase Imbalance & Symmetrical Components Calculations
Part of Phase 2 Step 6.

Formulations:
1. Phase Magnitude Imbalance (Voltage and Current):
   - Arithmetic Mean Magnitude: X_mean = (Xa + Xb + Xc) / 3
   - Signed Deviations: Delta X_i = X_i - X_mean
   - Absolute Deviations: |Delta X_i|
   - Max Absolute Deviation: max(|Delta X_i|)
   - Percent Deviation: PVUR / CMUR = (max(|Delta X_i|) / X_mean) * 100%
   (Division by zero avoided: UNKNOWN returned when X_mean <= 0)

2. Fortescue Symmetrical Components (Valid Complex RMS Phasors):
   - Sequence operator: a = exp(j * 2*pi/3) = -0.5 + j*sqrt(3)/2
   - Sequence transformation (ABC positive-sequence convention):
     X0 = (Xa + Xb + Xc) / 3
     X1 = (Xa + a*Xb + a^2*Xc) / 3
     X2 = (Xa + a^2*Xb + a*Xc) / 3
   - Sequence transformation (ACB reverse-sequence convention):
     X0 = (Xa + Xb + Xc) / 3
     X1 = (Xa + a^2*Xb + a*Xc) / 3
     X2 = (Xa + a*Xb + a^2*Xc) / 3
   - Sequence ratios (when |X1| > epsilon):
     VUF = 100 * |V2| / |V1|  (IEC 61000-4-30 / IEC 60076)
     CUF = 100 * |I2| / |I1|
   - Neutral current (4-wire current phasors):
     In = -(Ia + Ib + Ic) = -3 * I0,  |In| = 3 * |I0|

3. Evidence-Grounded Derating:
   - Maximum phase current capacity method
   - Loss-based negative-sequence method (requires verified factory parameters)
   - Rejection of induction motor derating curves for static transformers
"""

import cmath
from datetime import datetime
import math
from typing import List, Optional, Tuple

from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    DeratingMethod,
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
    ParameterSourceClass,
    PhaseSequence,
    PhasorAngleConvention,
)
from scientific.contracts.issues import (
    ERR_CALIBRATION_EXPIRED,
    ERR_DEGENERATE_POSITIVE_SEQUENCE,
    ERR_INCOMPLETE_THREE_PHASE_TELEMETRY,
    ERR_INVALID_INPUT_QUALITY,
    ERR_INVALID_PHASE_SEQUENCE,
    ERR_INVALID_PHASOR_CONVENTION,
    ERR_MISMATCHED_PHASE_TIMESTAMPS,
    ERR_MISSING_PHASOR_ANGLES,
    ERR_MISSING_TIMESTAMP,
    ERR_RECONSTRUCTION_TOLERANCE_EXCEEDED,
    ERR_UNSUPPORTED_ANGLE_UNIT,
    ERR_UNVALIDATED_DERATING_PARAMETERS,
    ProcessingIssue,
    WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT,
    WARN_DERATING_METHOD_UNAVAILABLE,
    WARN_UNVERIFIED_DERATING_PARAMETERS,
    WARN_VOLTAGE_UNBALANCE_EXCEEDS_LIMIT,
    WARN_ZERO_MEAN_MAGNITUDE,
)
from scientific.contracts.measurement import Measurement
from scientific.imbalance.contracts import (
    ComplexPhasor,
    DeratingAssessmentResult,
    DeratingConfiguration,
    ParameterWithProvenance,
    PhaseMagnitudeImbalance,
    SymmetricalComponentsResult,
    ThreePhaseQuantity,
)

# Fortescue complex rotation operator: a = exp(j * 2*pi/3)
OPERATOR_A: complex = cmath.exp(1j * 2.0 * math.pi / 3.0)
OPERATOR_A2: complex = OPERATOR_A * OPERATOR_A  # exp(j * 4*pi/3) = conj(a)

# Numerical threshold for positive-sequence denominator safety
NEAR_ZERO_SEQUENCE_THRESHOLD: float = 1e-6
# Scale-aware Fortescue inverse-reconstruction tolerances (numerical fidelity check,
# NOT measurement accuracy):
#   effective_tolerance = RECONSTRUCTION_TOLERANCE + RECONSTRUCTION_REL_TOLERANCE * max(|Xa|, |Xb|, |Xc|)
# IEEE 754 float64 forward+inverse Fortescue rounding error scales linearly with
# input magnitude (~1e-15 relative). Combining a tiny absolute floor (1e-15) with
# a relative term (1e-12, ~1000x margin above float64 rounding) prevents both
# vacuous checks near zero and false rejections on large-magnitude phasors.
RECONSTRUCTION_TOLERANCE: float = 1e-15
RECONSTRUCTION_REL_TOLERANCE: float = 1e-12

_ALLOWED_ANGLE_DEG_UNITS = frozenset({"degrees", "deg", "degree", "°"})
_UNUSABLE_QUALITIES = frozenset({
    MeasurementQuality.BAD,
    MeasurementQuality.OUT_OF_RANGE,
    MeasurementQuality.CALIBRATION_EXPIRED,
    MeasurementQuality.MISSING,
})
_QUALITY_RANK = {
    MeasurementQuality.GOOD: 0,
    MeasurementQuality.SUSPECT: 1,
    MeasurementQuality.MISSING: 2,
    MeasurementQuality.CALIBRATION_EXPIRED: 3,
    MeasurementQuality.OUT_OF_RANGE: 4,
    MeasurementQuality.BAD: 5,
}


def _propagate_evidence(evidences: List[EvidenceClassification]) -> EvidenceClassification:
    """
    Conservative evidence propagation lattice:
    - Any UNKNOWN -> UNKNOWN (never upgrade UNKNOWN to known)
    - Else any INFERRED -> INFERRED (never upgrade INFERRED to MODELED/CALCULATED)
    - Else any MODELED -> MODELED (never upgrade MODELED to CALCULATED)
    - Else (MEASURED / CALCULATED) -> CALCULATED
    """
    if any(e == EvidenceClassification.UNKNOWN for e in evidences):
        return EvidenceClassification.UNKNOWN
    if any(e == EvidenceClassification.INFERRED for e in evidences):
        return EvidenceClassification.INFERRED
    if any(e == EvidenceClassification.MODELED for e in evidences):
        return EvidenceClassification.MODELED
    return EvidenceClassification.CALCULATED


def _propagate_quality(qualities: List[MeasurementQuality]) -> MeasurementQuality:
    """Returns the most conservative (least trustworthy) quality classification."""
    if not qualities:
        return MeasurementQuality.GOOD
    return max(qualities, key=lambda q: _QUALITY_RANK.get(q, 0))


def _check_unusable_quality(
    qualities_with_labels: List[Tuple[str, MeasurementQuality]],
    stage_name: str,
    field_name: str,
    timestamp: datetime,
) -> Optional[ProcessingIssue]:
    """Returns a CRITICAL ProcessingIssue if any input quality is unusable."""
    for label, q in qualities_with_labels:
        if q in _UNUSABLE_QUALITIES:
            code = (
                ERR_CALIBRATION_EXPIRED
                if q == MeasurementQuality.CALIBRATION_EXPIRED
                else (ERR_INCOMPLETE_THREE_PHASE_TELEMETRY if q == MeasurementQuality.MISSING else ERR_INVALID_INPUT_QUALITY)
            )
            return ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.WARNING if q == MeasurementQuality.MISSING else IssueSeverity.CRITICAL,
                code=code,
                message=(
                    f"Cannot compute trustworthy imbalance metric: input '{label}' has unusable "
                    f"quality '{q.value}'. Invalid measurements are never upgraded to GOOD."
                ),
                field_name=field_name,
                timestamp=timestamp,
            )
    return None


def calculate_phase_magnitude_imbalance(
    three_phase: ThreePhaseQuantity,
    quantity_type: str = "VOLTAGE",
    stage_name: str = "imbalance_analysis",
) -> Tuple[Optional[PhaseMagnitudeImbalance], List[ProcessingIssue]]:
    """
    Deterministic phase magnitude imbalance calculation for three-phase voltage or current.
    Calculates arithmetic mean magnitude, signed deviations, absolute deviations,
    maximum absolute deviation, and percentage deviation using the documented mean denominator.
    """
    issues: List[ProcessingIssue] = []
    ts = three_phase.timestamp or three_phase.phase_a.timestamp

    # 1. Check all three phases present and non-null
    p_a = three_phase.phase_a
    p_b = three_phase.phase_b
    p_c = three_phase.phase_c

    for phase_obj, p_name in [(p_a, "Phase A"), (p_b, "Phase B"), (p_c, "Phase C")]:
        if phase_obj is None or phase_obj.magnitude is None or phase_obj.magnitude.value is None:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.WARNING,
                    code=ERR_INCOMPLETE_THREE_PHASE_TELEMETRY,
                    message=f"Missing telemetry magnitude for {p_name}. Imbalance calculation rejected.",
                    field_name=f"{quantity_type.lower()}_magnitude",
                    timestamp=ts,
                )
            )
            return None, issues

    val_a = p_a.magnitude.value
    val_b = p_b.magnitude.value
    val_c = p_c.magnitude.value

    # 2. Non-finite, bool, or negative magnitude checks
    for val, p_name in [(val_a, "Phase A"), (val_b, "Phase B"), (val_c, "Phase C")]:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_NON_FINITE_INPUT",
                    message=f"Non-finite or invalid magnitude {val!r} on {p_name}.",
                    field_name=f"{quantity_type.lower()}_magnitude",
                    timestamp=ts,
                )
            )
            return None, issues
        if val < 0.0:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_PHYSICAL_BOUNDARY",
                    message=f"Negative magnitude {val} on {p_name} violates physical boundary.",
                    field_name=f"{quantity_type.lower()}_magnitude",
                    timestamp=ts,
                )
            )
            return None, issues

    # 2b. Reject unusable input qualities (never upgrade BAD / OUT_OF_RANGE / CALIBRATION_EXPIRED / MISSING)
    q_issue = _check_unusable_quality(
        [("Phase A", p_a.magnitude.quality), ("Phase B", p_b.magnitude.quality), ("Phase C", p_c.magnitude.quality)],
        stage_name=stage_name,
        field_name=f"{quantity_type.lower()}_magnitude",
        timestamp=ts,
    )
    if q_issue is not None:
        issues.append(q_issue)
        return None, issues

    # 3. Unit consistency check
    unit_a = p_a.magnitude.unit
    unit_b = p_b.magnitude.unit
    unit_c = p_c.magnitude.unit
    if not (unit_a == unit_b == unit_c):
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message=f"Mismatched phase units: Phase A='{unit_a}', Phase B='{unit_b}', Phase C='{unit_c}'.",
                field_name=f"{quantity_type.lower()}_magnitude",
                timestamp=ts,
            )
        )
        return None, issues

    # 4. Timestamp consistency check (phases must belong to same measurement window)
    ts_a = p_a.magnitude.timestamp
    ts_b = p_b.magnitude.timestamp
    ts_c = p_c.magnitude.timestamp

    if ts_a is None or ts_b is None or ts_c is None:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISSING_TIMESTAMP,
                message="Missing phase timestamp. Cannot compute magnitude imbalance without synchronized timing.",
                field_name=f"{quantity_type.lower()}_timestamp",
                timestamp=ts,
            )
        )
        return None, issues

    if ts_a.tzinfo is None or ts_b.tzinfo is None or ts_c.tzinfo is None:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code="ERR_TIMEZONE_NAIVE",
                message="Phase timestamps must be timezone-aware (strictly UTC).",
                field_name=f"{quantity_type.lower()}_timestamp",
                timestamp=ts,
            )
        )
        return None, issues

    max_ts_diff = max(
        abs((ts_a - ts_b).total_seconds()),
        abs((ts_b - ts_c).total_seconds()),
        abs((ts_a - ts_c).total_seconds()),
    )
    if max_ts_diff > 1.0:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISMATCHED_PHASE_TIMESTAMPS,
                message=(
                    f"Phase timestamps diverge by {max_ts_diff:.3f} s (> 1.0 s). "
                    f"Cannot combine asynchronous phase measurements."
                ),
                field_name=f"{quantity_type.lower()}_timestamp",
                timestamp=ts,
            )
        )
        return None, issues

    # 5. Arithmetic mean magnitude calculation
    mean_val = (val_a + val_b + val_c) / 3.0

    # Conservative evidence & quality propagation (never upgrade INFERRED/UNKNOWN/BAD/OOR/CAL_EXPIRED)
    evidence = _propagate_evidence([p_a.magnitude.evidence, p_b.magnitude.evidence, p_c.magnitude.evidence])
    quality = _propagate_quality([p_a.magnitude.quality, p_b.magnitude.quality, p_c.magnitude.quality])

    # Provenance dictionaries
    prov_base = {
        "formula": "(Xa + Xb + Xc) / 3",
        "quantity_type": quantity_type,
        "asset_id": three_phase.asset_id,
        "calculation_timestamp": ts.isoformat(),
    }

    mean_meas = Measurement(
        value=mean_val,
        unit=unit_a,
        evidence=evidence,
        quality=quality,
        timestamp=ts,
        metadata={**prov_base, "metric": "ARITHMETIC_MEAN_MAGNITUDE"},
    )

    # 6. Signed and absolute deviations
    dev_a = val_a - mean_val
    dev_b = val_b - mean_val
    dev_c = val_c - mean_val

    abs_a = abs(dev_a)
    abs_b = abs(dev_b)
    abs_c = abs(dev_c)

    deviations_signed = {
        "A": Measurement(
            value=dev_a,
            unit=unit_a,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={"phase": "A", "formula": "Xa - X_mean"},
        ),
        "B": Measurement(
            value=dev_b,
            unit=unit_a,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={"phase": "B", "formula": "Xb - X_mean"},
        ),
        "C": Measurement(
            value=dev_c,
            unit=unit_a,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={"phase": "C", "formula": "Xc - X_mean"},
        ),
    }

    deviations_absolute = {
        "A": Measurement(
            value=abs_a,
            unit=unit_a,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={"phase": "A", "formula": "|Xa - X_mean|"},
        ),
        "B": Measurement(
            value=abs_b,
            unit=unit_a,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={"phase": "B", "formula": "|Xb - X_mean|"},
        ),
        "C": Measurement(
            value=abs_c,
            unit=unit_a,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={"phase": "C", "formula": "|Xc - X_mean|"},
        ),
    }

    max_abs_dev = max(abs_a, abs_b, abs_c)
    max_dev_meas = Measurement(
        value=max_abs_dev,
        unit=unit_a,
        evidence=evidence,
        quality=quality,
        timestamp=ts,
        metadata={"formula": "max(|Delta Xa|, |Delta Xb|, |Delta Xc|)"},
    )

    # 7. Percentage deviation (Mean-based Denominator)
    percent_dev_meas: Optional[Measurement[float]] = None
    if mean_val <= 0.0:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.WARNING,
                code=WARN_ZERO_MEAN_MAGNITUDE,
                message=(
                    f"Three-phase arithmetic mean magnitude is zero or non-positive ({mean_val} {unit_a}). "
                    f"Percentage deviation cannot be calculated. Division by zero avoided."
                ),
                field_name=f"{quantity_type.lower()}_mean_magnitude",
                timestamp=ts,
            )
        )
        percent_dev_meas = None
    else:
        pct_val = (max_abs_dev / mean_val) * 100.0
        percent_dev_meas = Measurement(
            value=pct_val,
            unit="percent",
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={
                "formula": "(max_abs_deviation / mean_magnitude) * 100",
                "denominator": "THREE_PHASE_ARITHMETIC_MEAN",
                "metric_name": "PVUR" if quantity_type == "VOLTAGE" else "CMUR",
            },
        )

    max_phase_val = max(val_a, val_b, val_c)
    max_phase_meas = Measurement(
        value=max_phase_val,
        unit=unit_a,
        evidence=evidence,
        quality=quality,
        timestamp=ts,
        metadata={"formula": "max(Xa, Xb, Xc)"},
    )

    return (
        PhaseMagnitudeImbalance(
            quantity_type=quantity_type,
            mean_magnitude=mean_meas,
            deviations_signed=deviations_signed,
            deviations_absolute=deviations_absolute,
            max_absolute_deviation=max_dev_meas,
            max_deviation_percent=percent_dev_meas,
            denominator_definition="THREE_PHASE_ARITHMETIC_MEAN",
            max_phase_magnitude=max_phase_meas,
            is_valid=True,
        ),
        issues,
    )


def calculate_symmetrical_components(
    three_phase: ThreePhaseQuantity,
    quantity_type: str = "VOLTAGE",
    stage_name: str = "symmetrical_components",
) -> Tuple[Optional[SymmetricalComponentsResult], List[ProcessingIssue]]:
    """
    Fortescue symmetrical-component transformation for valid three-phase complex RMS phasors.
    Transforms phase phasors (Xa, Xb, Xc) into sequence components (X0, X1, X2),
    verifies inverse reconstruction, computes negative-sequence unbalance ratio,
    and calculates neutral current for current phasors.
    """
    issues: List[ProcessingIssue] = []
    ts = three_phase.timestamp or three_phase.phase_a.timestamp

    # 1. Incomplete phase telemetry check
    if not three_phase.is_complete_three_phase:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.WARNING,
                code=ERR_INCOMPLETE_THREE_PHASE_TELEMETRY,
                message="Incomplete three-phase telemetry. Symmetrical components cannot be calculated.",
                field_name=f"{quantity_type.lower()}_phasors",
                timestamp=ts,
            )
        )
        return None, issues

    # 2. Check for complex phasors (angles required)
    if not three_phase.has_complex_phasors:
        missing_angles = []
        if not three_phase.phase_a.is_phasor:
            missing_angles.append("Phase A")
        if not three_phase.phase_b.is_phasor:
            missing_angles.append("Phase B")
        if not three_phase.phase_c.is_phasor:
            missing_angles.append("Phase C")

        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.WARNING,
                code=ERR_MISSING_PHASOR_ANGLES,
                message=(
                    f"Symmetrical components require valid complex phasors with phase angles. "
                    f"Missing angles for {', '.join(missing_angles)}. "
                    f"Magnitude-only inputs cannot fabricate symmetrical components."
                ),
                field_name=f"{quantity_type.lower()}_phasors",
                timestamp=ts,
            )
        )
        return None, issues

    # 3. Phasor angle unit, convention, quality, and timestamp consistency validation
    phases_named = [
        ("Phase A", three_phase.phase_a),
        ("Phase B", three_phase.phase_b),
        ("Phase C", three_phase.phase_c),
    ]

    # Angle unit check: must explicitly declare degrees (never assume degrees for radians/missing/unknown)
    for p_name, pq in phases_named:
        ang_unit = (pq.angle_deg.unit or "").strip().lower() if pq.angle_deg is not None else ""
        if ang_unit not in _ALLOWED_ANGLE_DEG_UNITS:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_UNSUPPORTED_ANGLE_UNIT,
                    message=(
                        f"{p_name} phasor angle declares unsupported or missing unit '{pq.angle_deg.unit if pq.angle_deg else ''}'. "
                        f"Expected degrees ({sorted(_ALLOWED_ANGLE_DEG_UNITS)})."
                    ),
                    field_name=f"{quantity_type.lower()}_angle_unit",
                    timestamp=ts,
                )
            )
            return None, issues

    # Angle convention consistency across all three phases
    conventions = {pq.angle_convention for _, pq in phases_named}
    if len(conventions) > 1 or PhasorAngleConvention.COSINE_REFERENCE not in conventions:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_INVALID_PHASOR_CONVENTION,
                message=(
                    f"Inconsistent or unsupported phasor angle conventions across phases: "
                    f"{[pq.angle_convention.value for _, pq in phases_named]}."
                ),
                field_name=f"{quantity_type.lower()}_angle_convention",
                timestamp=ts,
            )
        )
        return None, issues

    # Reject unusable magnitude or angle qualities
    q_pairs: List[Tuple[str, MeasurementQuality]] = []
    for p_name, pq in phases_named:
        q_pairs.append((f"{p_name} magnitude", pq.magnitude.quality))
        if pq.angle_deg is not None:
            q_pairs.append((f"{p_name} angle", pq.angle_deg.quality))
    q_issue = _check_unusable_quality(
        q_pairs,
        stage_name=stage_name,
        field_name=f"{quantity_type.lower()}_phasors",
        timestamp=ts,
    )
    if q_issue is not None:
        issues.append(q_issue)
        return None, issues

    # Timestamp checks: magnitude AND angle timestamps must be present, timezone-aware, and synchronized (<= 1.0 s)
    all_ts: List[datetime] = []
    for p_name, pq in phases_named:
        for t_label, t_val in [(f"{p_name} magnitude", pq.magnitude.timestamp), (f"{p_name} angle", pq.angle_deg.timestamp if pq.angle_deg else None)]:
            if t_val is None:
                issues.append(
                    ProcessingIssue(
                        stage=stage_name,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_MISSING_TIMESTAMP,
                        message=f"Missing timestamp for {t_label}. Cannot compute symmetrical components without synchronized timing.",
                        field_name=f"{quantity_type.lower()}_timestamp",
                        timestamp=ts,
                    )
                )
                return None, issues
            if t_val.tzinfo is None or t_val.tzinfo.utcoffset(t_val) is None:
                issues.append(
                    ProcessingIssue(
                        stage=stage_name,
                        severity=IssueSeverity.CRITICAL,
                        code="ERR_TIMEZONE_NAIVE",
                        message=f"Timestamp for {t_label} must be timezone-aware (strictly UTC).",
                        field_name=f"{quantity_type.lower()}_timestamp",
                        timestamp=ts,
                    )
                )
                return None, issues
            all_ts.append(t_val)

    max_ts_diff = max(abs((t1 - t2).total_seconds()) for i, t1 in enumerate(all_ts) for t2 in all_ts[i + 1 :])
    if max_ts_diff > 1.0:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISMATCHED_PHASE_TIMESTAMPS,
                message=(
                    f"Phase phasor timestamps diverge by {max_ts_diff:.3f} s (> 1.0 s). "
                    f"Cannot combine asynchronous phase measurements into symmetrical components."
                ),
                field_name=f"{quantity_type.lower()}_timestamp",
                timestamp=ts,
            )
        )
        return None, issues

    unit = three_phase.phase_a.unit
    if not (three_phase.phase_b.unit == unit == three_phase.phase_c.unit):
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message="Mismatched phase units across phasors.",
                field_name=f"{quantity_type.lower()}_phasors",
                timestamp=ts,
            )
        )
        return None, issues

    # 4. Extract complex phasors
    c_a = three_phase.phase_a.to_complex_phasor().as_complex
    c_b = three_phase.phase_b.to_complex_phasor().as_complex
    c_c = three_phase.phase_c.to_complex_phasor().as_complex

    seq = three_phase.phase_sequence
    if seq == PhaseSequence.ABC:
        # Standard positive-sequence ABC rotation:
        # X0 = (Xa + Xb + Xc) / 3
        # X1 = (Xa + a*Xb + a^2*Xc) / 3
        # X2 = (Xa + a^2*Xb + a*Xc) / 3
        x0 = (c_a + c_b + c_c) / 3.0
        x1 = (c_a + OPERATOR_A * c_b + OPERATOR_A2 * c_c) / 3.0
        x2 = (c_a + OPERATOR_A2 * c_b + OPERATOR_A * c_c) / 3.0

        # Reconstruction identity:
        # Xa = X0 + X1 + X2
        # Xb = X0 + a^2*X1 + a*X2
        # Xc = X0 + a*X1 + a^2*X2
        ca_rec = x0 + x1 + x2
        cb_rec = x0 + OPERATOR_A2 * x1 + OPERATOR_A * x2
        cc_rec = x0 + OPERATOR_A * x1 + OPERATOR_A2 * x2
    elif seq == PhaseSequence.ACB:
        # Reverse-sequence ACB rotation
        x0 = (c_a + c_b + c_c) / 3.0
        x1 = (c_a + OPERATOR_A2 * c_b + OPERATOR_A * c_c) / 3.0
        x2 = (c_a + OPERATOR_A * c_b + OPERATOR_A2 * c_c) / 3.0

        ca_rec = x0 + x1 + x2
        cb_rec = x0 + OPERATOR_A * x1 + OPERATOR_A2 * x2
        cc_rec = x0 + OPERATOR_A2 * x1 + OPERATOR_A * x2
    else:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_INVALID_PHASE_SEQUENCE,
                message=f"Unsupported phase sequence '{seq}'. Supported: ABC, ACB.",
                field_name="phase_sequence",
                timestamp=ts,
            )
        )
        return None, issues

    # 5. Reconstruction fidelity verification (scale-aware numerical tolerance)
    err_a = abs(c_a - ca_rec)
    err_b = abs(c_b - cb_rec)
    err_c = abs(c_c - cc_rec)
    max_recon_err = max(err_a, err_b, err_c)
    max_input_mag = max(abs(c_a), abs(c_b), abs(c_c))
    effective_tolerance = RECONSTRUCTION_TOLERANCE + RECONSTRUCTION_REL_TOLERANCE * max_input_mag

    if (
        not math.isfinite(max_recon_err)
        or not math.isfinite(max_input_mag)
        or not math.isfinite(effective_tolerance)
        or max_recon_err > effective_tolerance
    ):
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_RECONSTRUCTION_TOLERANCE_EXCEEDED,
                message=(
                    f"Symmetrical component reconstruction residual ({max_recon_err:.6e} {unit}) "
                    f"exceeds effective tolerance ({effective_tolerance:.6e} {unit} = "
                    f"{RECONSTRUCTION_TOLERANCE:.1e} + {RECONSTRUCTION_REL_TOLERANCE:.1e} * "
                    f"{max_input_mag:.6e}). Sequence transformation invalid."
                ),
                field_name=f"{quantity_type.lower()}_symmetrical_reconstruction",
                timestamp=ts,
            )
        )
        return None, issues

    # 6. Magnitudes and Phase Angles
    mag_0 = abs(x0)
    mag_1 = abs(x1)
    mag_2 = abs(x2)

    ev_list: List[EvidenceClassification] = []
    qual_list: List[MeasurementQuality] = []
    for _, pq in phases_named:
        ev_list.append(pq.magnitude.evidence)
        qual_list.append(pq.magnitude.quality)
        if pq.angle_deg is not None:
            ev_list.append(pq.angle_deg.evidence)
            qual_list.append(pq.angle_deg.quality)

    evidence = _propagate_evidence(ev_list)
    quality = _propagate_quality(qual_list)

    cp_0 = ComplexPhasor.from_complex(x0, unit=unit)
    cp_1 = ComplexPhasor.from_complex(x1, unit=unit)
    cp_2 = ComplexPhasor.from_complex(x2, unit=unit)

    meas_mag_0 = Measurement(
        value=mag_0,
        unit=unit,
        evidence=evidence,
        quality=quality,
        timestamp=ts,
        metadata={"sequence": "ZERO", "component": "X0"},
    )
    meas_mag_1 = Measurement(
        value=mag_1,
        unit=unit,
        evidence=evidence,
        quality=quality,
        timestamp=ts,
        metadata={"sequence": "POSITIVE", "component": "X1"},
    )
    meas_mag_2 = Measurement(
        value=mag_2,
        unit=unit,
        evidence=evidence,
        quality=quality,
        timestamp=ts,
        metadata={"sequence": "NEGATIVE", "component": "X2"},
    )

    # 7. Sequence Ratios (Negative-sequence ratio VUF / CUF, Zero-sequence ratio)
    vuf_cuf_meas: Optional[Measurement[float]] = None
    v0_c0_meas: Optional[Measurement[float]] = None

    if mag_1 <= NEAR_ZERO_SEQUENCE_THRESHOLD:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.WARNING,
                code=ERR_DEGENERATE_POSITIVE_SEQUENCE,
                message=(
                    f"Positive-sequence component magnitude ({mag_1:.6e} {unit}) is below numerical "
                    f"safety threshold ({NEAR_ZERO_SEQUENCE_THRESHOLD}). Sequence ratios cannot be calculated. "
                    f"Division by zero avoided."
                ),
                field_name=f"{quantity_type.lower()}_positive_sequence",
                timestamp=ts,
            )
        )
    else:
        neg_ratio = (mag_2 / mag_1) * 100.0
        zero_ratio = (mag_0 / mag_1) * 100.0

        vuf_cuf_meas = Measurement(
            value=neg_ratio,
            unit="percent",
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={
                "formula": "(|X2| / |X1|) * 100",
                "standard": "IEC 61000-4-30 / IEC 60076",
                "metric_name": "VUF" if quantity_type == "VOLTAGE" else "CUF",
                "denominator": "POSITIVE_SEQUENCE_MAGNITUDE",
            },
        )
        v0_c0_meas = Measurement(
            value=zero_ratio,
            unit="percent",
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={
                "formula": "(|X0| / |X1|) * 100",
                "metric_name": "V0UF" if quantity_type == "VOLTAGE" else "C0UF",
                "denominator": "POSITIVE_SEQUENCE_MAGNITUDE",
            },
        )

    # 8. Neutral current calculation for 4-wire current systems
    neutral_cp: Optional[ComplexPhasor] = None
    neutral_mag_meas: Optional[Measurement[float]] = None
    if quantity_type == "CURRENT":
        # In = -(Ia + Ib + Ic) = -3 * I0
        in_complex = -3.0 * x0
        neutral_cp = ComplexPhasor.from_complex(in_complex, unit=unit)
        neutral_mag_meas = Measurement(
            value=abs(in_complex),
            unit=unit,
            evidence=evidence,
            quality=quality,
            timestamp=ts,
            metadata={
                "formula": "-3 * I0",
                "definition": "Calculated 4-wire neutral return current phasor magnitude",
            },
        )

    return (
        SymmetricalComponentsResult(
            quantity_type=quantity_type,
            zero_sequence=cp_0,
            positive_sequence=cp_1,
            negative_sequence=cp_2,
            zero_sequence_magnitude=meas_mag_0,
            positive_sequence_magnitude=meas_mag_1,
            negative_sequence_magnitude=meas_mag_2,
            negative_sequence_ratio_percent=vuf_cuf_meas,
            zero_sequence_ratio_percent=v0_c0_meas,
            neutral_current=neutral_cp,
            neutral_current_magnitude=neutral_mag_meas,
            phase_sequence=seq,
            reconstruction_max_error=max_recon_err,
            is_valid=True,
            evidence=evidence,
        ),
        issues,
    )


def calculate_transformer_derating(
    current_imbalance: Optional[PhaseMagnitudeImbalance],
    current_symmetrical: Optional[SymmetricalComponentsResult],
    voltage_imbalance: Optional[PhaseMagnitudeImbalance],
    voltage_symmetrical: Optional[SymmetricalComponentsResult],
    asset_spec: TransformerAssetSpec,
    operational_limits: Optional[OperationalLimits] = None,
    derating_config: Optional[DeratingConfiguration] = None,
    timestamp: Optional[datetime] = None,
    current_three_phase: Optional[ThreePhaseQuantity] = None,
    stage_name: str = "derating_analysis",
) -> Tuple[Optional[DeratingAssessmentResult], List[ProcessingIssue]]:
    """
    Evidence-grounded transformer derating calculation under unbalanced loading.
    Evaluates:
    1. Maximum phase current capacity method (deterministic conductor throughput constraint).
    2. Operational limit violations for voltage and current unbalance.
    Explicitly refuses to evaluate unverified negative-sequence loss formulations or motor derating curves.
    """
    issues: List[ProcessingIssue] = []
    config = derating_config or DeratingConfiguration()
    recs: List[str] = []

    # Deterministic timestamp validation (F-06): no wall-clock fallback
    if timestamp is None:
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISSING_TIMESTAMP,
                message="Derating calculation requires a valid deterministic timestamp. Wall-clock fallback prohibited.",
                field_name="timestamp",
                timestamp=None,
            )
        )
        return (
            DeratingAssessmentResult(
                derating_factor_pu=None,
                method_applied=config.method,
                is_derated=False,
                status="UNKNOWN",
                applicability_notes="Missing deterministic timestamp; calculation aborted.",
                limitations="Chronology cannot be manufactured from wall-clock time.",
                engineering_recommendations=recs,
            ),
            issues,
        )
    ts = timestamp

    # 1. Operational limit checks
    limits = operational_limits or asset_spec.operational_limits
    if limits is not None:
        # Check voltage unbalance limit
        v_unbalance_pct = None
        if voltage_symmetrical and voltage_symmetrical.negative_sequence_ratio_percent:
            v_unbalance_pct = voltage_symmetrical.negative_sequence_ratio_percent.value
        elif voltage_imbalance and voltage_imbalance.max_deviation_percent:
            v_unbalance_pct = voltage_imbalance.max_deviation_percent.value

        if v_unbalance_pct is not None and v_unbalance_pct > limits.max_voltage_unbalance_percent:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.WARNING,
                    code=WARN_VOLTAGE_UNBALANCE_EXCEEDS_LIMIT,
                    message=(
                        f"Voltage unbalance ({v_unbalance_pct:.2f}%) exceeds operational limit "
                        f"({limits.max_voltage_unbalance_percent:.2f}%)."
                    ),
                    field_name="voltage_unbalance",
                    timestamp=ts,
                )
            )
            recs.append(
                f"Voltage unbalance ({v_unbalance_pct:.2f}%) exceeds operational threshold ({limits.max_voltage_unbalance_percent:.2f}%). Investigate upstream phase balance."
            )

        # Check current unbalance limit
        c_unbalance_pct = None
        if current_symmetrical and current_symmetrical.negative_sequence_ratio_percent:
            c_unbalance_pct = current_symmetrical.negative_sequence_ratio_percent.value
        elif current_imbalance and current_imbalance.max_deviation_percent:
            c_unbalance_pct = current_imbalance.max_deviation_percent.value

        if c_unbalance_pct is not None and c_unbalance_pct > limits.max_current_unbalance_percent:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.WARNING,
                    code=WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT,
                    message=(
                        f"Current unbalance ({c_unbalance_pct:.2f}%) exceeds operational limit "
                        f"({limits.max_current_unbalance_percent:.2f}%)."
                    ),
                    field_name="current_unbalance",
                    timestamp=ts,
                )
            )
            recs.append(
                f"Current unbalance ({c_unbalance_pct:.2f}%) exceeds operational threshold ({limits.max_current_unbalance_percent:.2f}%). Redistribute single-phase feeder loads."
            )

    # 2. Method evaluation
    method = config.method

    if method == DeratingMethod.MAX_PHASE_CURRENT_CAPACITY:
        if current_imbalance is None or not current_imbalance.is_valid:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.WARNING,
                    code=WARN_DERATING_METHOD_UNAVAILABLE,
                    message="Current magnitude imbalance is unavailable; cannot compute conductor throughput constraint.",
                    field_name="derating_factor",
                    timestamp=ts,
                )
            )
            return (
                DeratingAssessmentResult(
                    derating_factor_pu=None,
                    method_applied=DeratingMethod.MAX_PHASE_CURRENT_CAPACITY,
                    is_derated=False,
                    status="UNKNOWN",
                    applicability_notes="Conductor throughput constraint requires valid three-phase current telemetry.",
                    limitations="Missing current measurements prevent evaluating phase conductor loading.",
                    engineering_recommendations=recs,
                ),
                issues,
            )

        mean_i = current_imbalance.mean_magnitude.value

        # Calculate true maximum phase current from validated phase currents (F-01)
        if current_three_phase is not None and current_three_phase.is_complete_three_phase:
            i_max = max(
                current_three_phase.phase_a.magnitude.value,
                current_three_phase.phase_b.magnitude.value,
                current_three_phase.phase_c.magnitude.value,
            )
        elif current_imbalance.max_phase_magnitude is not None:
            i_max = current_imbalance.max_phase_magnitude.value
        elif current_imbalance.deviations_signed and len(current_imbalance.deviations_signed) == 3:
            i_max = max(
                mean_i + current_imbalance.deviations_signed[p].value
                for p in ("A", "B", "C")
            )
        else:
            i_max = mean_i + current_imbalance.max_absolute_deviation.value

        if not math.isfinite(i_max) or i_max < 0.0:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_PHYSICAL_BOUNDARY",
                    message=f"Non-finite or negative maximum phase current ({i_max} A).",
                    field_name="derating_factor",
                    timestamp=ts,
                )
            )
            return (
                DeratingAssessmentResult(
                    derating_factor_pu=None,
                    method_applied=DeratingMethod.MAX_PHASE_CURRENT_CAPACITY,
                    is_derated=False,
                    status="UNKNOWN",
                    applicability_notes="Invalid current inputs.",
                    limitations="Non-physical phase current.",
                    engineering_recommendations=recs,
                ),
                issues,
            )

        if mean_i <= 0.0 or i_max <= 0.0:
            # S-08: Indeterminate 0/0 conductor throughput ratio — return UNKNOWN with warning
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.WARNING,
                    code=WARN_ZERO_MEAN_MAGNITUDE,
                    message=(
                        "All-zero phase currents encountered (mean=0.0 A, max=0.0 A). "
                        "Conductor throughput derating ratio (mean / max) is indeterminate; "
                        "returning UNKNOWN rather than assuming 1.0 pu."
                    ),
                    field_name="derating_factor",
                    timestamp=ts,
                )
            )
            return (
                DeratingAssessmentResult(
                    derating_factor_pu=None,
                    method_applied=DeratingMethod.MAX_PHASE_CURRENT_CAPACITY,
                    is_derated=False,
                    status="UNKNOWN",
                    applicability_notes=(
                        "Phase currents are all zero; conductor throughput derating ratio cannot be "
                        "established without nonzero reference current."
                    ),
                    limitations="Indeterminate ratio 0 / 0; does not assert a verified derating factor.",
                    engineering_recommendations=recs,
                ),
                issues,
            )

        # Conductor-current throughput constraint: k_derate = mean_i / max(Ia, Ib, Ic)
        derate_pu = min(1.0, mean_i / i_max)
        is_derated = derate_pu < 0.999

        # Conservative evidence & quality propagation (S-06 / F-07)
        ev_inputs: List[EvidenceClassification] = []
        qual_inputs: List[MeasurementQuality] = []
        if current_three_phase is not None:
            ev_inputs.extend([
                current_three_phase.phase_a.magnitude.evidence,
                current_three_phase.phase_b.magnitude.evidence,
                current_three_phase.phase_c.magnitude.evidence,
            ])
            qual_inputs.extend([
                current_three_phase.phase_a.magnitude.quality,
                current_three_phase.phase_b.magnitude.quality,
                current_three_phase.phase_c.magnitude.quality,
            ])
        elif current_imbalance is not None:
            ev_inputs.append(current_imbalance.mean_magnitude.evidence)
            qual_inputs.append(current_imbalance.mean_magnitude.quality)

        # Reject unusable qualities before producing any derating factor
        dq_issue = _check_unusable_quality(
            [(f"current_input_{idx}", q) for idx, q in enumerate(qual_inputs)],
            stage_name=stage_name,
            field_name="derating_factor",
            timestamp=ts,
        )
        if dq_issue is not None:
            issues.append(dq_issue)
            return (
                DeratingAssessmentResult(
                    derating_factor_pu=None,
                    method_applied=DeratingMethod.MAX_PHASE_CURRENT_CAPACITY,
                    is_derated=False,
                    status="UNKNOWN",
                    applicability_notes="Current inputs carry unusable quality; derating factor withheld.",
                    limitations="Invalid or untrusted current telemetry cannot produce a derating recommendation.",
                    engineering_recommendations=recs,
                ),
                issues,
            )

        derate_evidence = _propagate_evidence(ev_inputs)
        derate_quality = _propagate_quality(qual_inputs)

        meas_derate = Measurement(
            value=derate_pu,
            unit="pu",
            evidence=derate_evidence,
            quality=derate_quality,
            timestamp=ts,
            metadata={
                "method": "MAX_PHASE_CURRENT_CAPACITY",
                "formula": "mean_current / max(Ia, Ib, Ic)",
                "constraint_type": "CONDUCTOR_CURRENT_THROUGHPUT_LIMIT",
                "is_universal_thermal_derating": False,
                "mean_current_a": mean_i,
                "max_phase_current_a": i_max,
                "rationale": "Prevents individual phase conductor thermal limit exceedance under asymmetrical load.",
            },
        )

        if is_derated:
            recs.append(
                f"Constrain transformer three-phase throughput to {derate_pu * 100:.1f}% ({derate_pu:.3f} pu) "
                f"so that Phase with {i_max:.1f} A does not exceed rated single-conductor current rating."
            )

        return (
            DeratingAssessmentResult(
                derating_factor_pu=meas_derate,
                method_applied=DeratingMethod.MAX_PHASE_CURRENT_CAPACITY,
                is_derated=is_derated,
                status="CALCULATED",
                applicability_notes=(
                    "Conductor-current throughput constraint under asymmetrical loading. "
                    "Constrains total three-phase throughput so the most heavily loaded phase does not exceed rated current. "
                    "This is a conductor throughput limit, NOT a universal transformer nameplate thermal derating recommendation."
                ),
                limitations=(
                    "Evaluates fundamental-frequency phase current magnitude only; does not model localized stray flux, "
                    "core saturation, or zero-sequence tank heating."
                ),
                engineering_recommendations=recs,
            ),
            issues,
        )

    elif method == DeratingMethod.LOSS_BASED_NEGATIVE_SEQUENCE:
        # Validate parameter provenance if supplied (F-03)
        r_param = config.loss_ratio_r
        pec_param = config.eddy_loss_factor_pec

        if r_param is not None or pec_param is not None:
            for p_obj, p_name in [(r_param, "loss_ratio_r"), (pec_param, "eddy_loss_factor_pec")]:
                if p_obj is not None:
                    if not isinstance(p_obj, ParameterWithProvenance):
                        issues.append(
                            ProcessingIssue(
                                stage=stage_name,
                                severity=IssueSeverity.CRITICAL,
                                code=ERR_UNVALIDATED_DERATING_PARAMETERS,
                                message=f"Parameter '{p_name}' must be encapsulated in ParameterWithProvenance; bare floats prohibited.",
                                field_name=p_name,
                                timestamp=ts,
                            )
                        )
                    else:
                        src = (
                            p_obj.source_class.value
                            if isinstance(p_obj.source_class, ParameterSourceClass)
                            else str(p_obj.source_class)
                        )
                        # Check suitability: loss ratio and eddy factor cannot be established by nameplates
                        if src == "NAMEPLATE":
                            issues.append(
                                ProcessingIssue(
                                    stage=stage_name,
                                    severity=IssueSeverity.CRITICAL,
                                    code=ERR_UNVALIDATED_DERATING_PARAMETERS,
                                    message=f"Source 'NAMEPLATE' is unsuitable for '{p_name}'. Loss parameters must originate from FACTORY_TEST or MANUFACTURER_DOCUMENT.",
                                    field_name=p_name,
                                    timestamp=ts,
                                )
                            )
                        elif not p_obj.is_approved_for_provenance():
                            issues.append(
                                ProcessingIssue(
                                    stage=stage_name,
                                    severity=IssueSeverity.WARNING,
                                    code=WARN_UNVERIFIED_DERATING_PARAMETERS,
                                    message=f"Parameter '{p_name}' lacks verified test provenance (source={src}, is_verified={p_obj.is_verified}).",
                                    field_name=p_name,
                                    timestamp=ts,
                                )
                            )
        else:
            issues.append(
                ProcessingIssue(
                    stage=stage_name,
                    severity=IssueSeverity.WARNING,
                    code=WARN_UNVERIFIED_DERATING_PARAMETERS,
                    message="Loss-based negative-sequence derating parameters (R, PEC) were not provided.",
                    field_name="derating_parameters",
                    timestamp=ts,
                )
            )

        # Immediate disablement of numerical recommendation (F-02)
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.WARNING,
                code=WARN_DERATING_METHOD_UNAVAILABLE,
                message=(
                    "Loss-based negative-sequence derating is disabled by GridPulse scientific safety policy: "
                    "no authoritative transformer standard (IEEE C57.110 applies exclusively to harmonic currents, "
                    "not fundamental negative sequence) authorizes this formulation for static transformers. "
                    "Numerical derating recommendation withheld."
                ),
                field_name="derating_method",
                timestamp=ts,
            )
        )
        recs.append("Negative-sequence loss-based derating is unverified for static transformers; withhold numerical recommendation.")
        return (
            DeratingAssessmentResult(
                derating_factor_pu=None,
                method_applied=DeratingMethod.LOSS_BASED_NEGATIVE_SEQUENCE,
                is_derated=False,
                status="UNKNOWN",
                applicability_notes="Negative-sequence loss-based derating is disabled and classified as UNVERIFIED.",
                limitations="Standard transformer standards (IEEE C57 / IEC 60076) do not authorize negative-sequence derating curves without empirical winding test models.",
                engineering_recommendations=recs,
            ),
            issues,
        )

    else:
        # Unsupported or unconfigured method
        issues.append(
            ProcessingIssue(
                stage=stage_name,
                severity=IssueSeverity.INFO,
                code=WARN_DERATING_METHOD_UNAVAILABLE,
                message=f"Derating method '{method}' is not configured or unsupported.",
                field_name="derating_method",
                timestamp=ts,
            )
        )
        return (
            DeratingAssessmentResult(
                derating_factor_pu=None,
                method_applied=method,
                is_derated=False,
                status="UNKNOWN",
                applicability_notes="No applicable derating method configured.",
                limitations="Generic or unverified derating curves are excluded by GridPulse safety policy.",
                engineering_recommendations=recs,
            ),
            issues,
        )
