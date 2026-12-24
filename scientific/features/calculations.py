"""
GridPulse — Deterministic Electrical Engineering Calculations
Part of scientific.features.

Closed-form electrical formulations strictly adhering to Phase 2 Step 3 principles:
1. Apparent power from active and reactive power: S = sqrt(P² + Q²)
2. GridPulse Signed Power Factor: PF = P / S  (P > 0: Import/Consumption, P < 0: Export/Generation, S >= 0)
3. Three-phase average phase RMS voltage: V_avg = (V_A + V_B + V_C) / 3
4. Three-phase average phase RMS current: I_avg = (I_A + I_B + I_C) / 3

Scientific Invariants:
- Output evidence is strictly CALCULATED.
- No Large Language Model (LLM) participation.
- Zero fabrication: missing telemetry yields insufficient telemetry without assumptions.
- Unit-independent numerical safety: near-zero threshold is evaluated in canonical units.
- No silent clamping of out-of-domain results.
"""

from datetime import datetime
import math
from typing import Any, Dict, List, Optional, Tuple

from scientific.contracts.enums import EvidenceClassification, IssueSeverity, MeasurementQuality
from scientific.contracts.issues import (
    ERR_CALIBRATION_EXPIRED,
    ERR_INVALID_INPUT_QUALITY,
    ERR_MISSING_TIMESTAMP,
    ProcessingIssue,
)
from scientific.contracts.measurement import Measurement, _validate_strict_utc_timestamp
from scientific.validation.rules import MeasurementType, UNIT_NORMALIZATION_TO_CANONICAL

_UNUSABLE_QUALITIES = frozenset({
    MeasurementQuality.BAD,
    MeasurementQuality.OUT_OF_RANGE,
    MeasurementQuality.MISSING,
    MeasurementQuality.CALIBRATION_EXPIRED,
})


def _is_finite_number(val: Any) -> bool:
    """Returns True only for non-bool real numbers that are finite as float."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    try:
        return math.isfinite(float(val))
    except OverflowError:
        return False


def _validate_calc_timestamp(
    ts: Any,
    field_name: str,
) -> Optional[ProcessingIssue]:
    """Validates strict UTC timestamp without silent coercion or wall-clock synthesis."""
    try:
        _validate_strict_utc_timestamp(ts, f"{field_name} timestamp")
        return None
    except ValueError as ex:
        msg = str(ex)
        code = "ERR_NON_UTC_TIMESTAMP" if "offset" in msg and "naive" not in msg and "timezone-aware" not in msg else "ERR_TIMEZONE_NAIVE"
        if not isinstance(ts, datetime):
            code = "ERR_INVALID_TIMESTAMP_TYPE"
        return ProcessingIssue(
            stage="features",
            severity=IssueSeverity.CRITICAL,
            code=code,
            message=msg,
            field_name=field_name,
            timestamp=None,
        )


def _validate_input_timestamps(
    named_inputs: List[Tuple[str, Optional[Measurement[float]]]],
    explicit_ts: Optional[datetime],
    field_name: str,
    issue_ts: Optional[datetime],
) -> Optional[ProcessingIssue]:
    """
    Validates strict UTC timestamps on all participating inputs, pairwise synchronization,
    and consistency against any explicitly supplied calculation timestamp.
    """
    present: List[Tuple[str, datetime]] = []
    for label, meas in named_inputs:
        if meas is None:
            continue
        ts_err = _validate_calc_timestamp(meas.timestamp, field_name)
        if ts_err is not None:
            return ts_err
        present.append((label, meas.timestamp))

    if len(present) > 1:
        ref_label, ref_ts = present[0]
        for label, ts in present[1:]:
            if ts != ref_ts:
                details = ", ".join(f"{l}={t.isoformat()}" for l, t in present)
                return ProcessingIssue(
                    stage="features",
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_MISMATCHED_TIMESTAMPS",
                    message=f"Cannot calculate {field_name}: mismatched input timestamps ({details}).",
                    field_name=field_name,
                    timestamp=issue_ts,
                )

    if explicit_ts is not None and present:
        ref_label, ref_ts = present[0]
        if explicit_ts != ref_ts:
            return ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_MISMATCHED_TIMESTAMPS",
                message=(
                    f"Cannot calculate {field_name}: explicit timestamp {explicit_ts.isoformat()} "
                    f"conflicts with input timestamp {ref_label}={ref_ts.isoformat()}."
                ),
                field_name=field_name,
                timestamp=issue_ts,
            )

    return None


def _safe_mean_of_three(a: float, b: float, c: float) -> Optional[float]:
    """
    Overflow-safe arithmetic mean of three finite floats.
    Uses (a + b + c) / 3.0 when the sum is finite to preserve standard rounding;
    falls back to (a / 3.0) + (b / 3.0) + (c / 3.0) when the intermediate sum overflows.
    """
    total = a + b + c
    mean = (total / 3.0) if math.isfinite(total) else ((a / 3.0) + (b / 3.0) + (c / 3.0))
    return mean if math.isfinite(mean) else None


def _propagate_evidence(evidences: List[EvidenceClassification]) -> EvidenceClassification:
    """
    Conservative evidence propagation lattice for deterministic feature calculations:
    - Any UNKNOWN  -> UNKNOWN (never upgrade UNKNOWN)
    - Else INFERRED -> INFERRED (never upgrade INFERRED to MODELED/CALCULATED)
    - Else MODELED  -> MODELED (never upgrade MODELED to CALCULATED)
    - Else (MEASURED / CALCULATED) -> CALCULATED
    """
    if any(e == EvidenceClassification.UNKNOWN for e in evidences):
        return EvidenceClassification.UNKNOWN
    if any(e == EvidenceClassification.INFERRED for e in evidences):
        return EvidenceClassification.INFERRED
    if any(e == EvidenceClassification.MODELED for e in evidences):
        return EvidenceClassification.MODELED
    return EvidenceClassification.CALCULATED


def _check_input_quality(
    inputs: List[Tuple[str, Measurement[float]]],
    field_name: str,
    timestamp: datetime,
) -> Tuple[Optional[MeasurementQuality], List[ProcessingIssue]]:
    """Checks input measurement qualities; rejects unusable inputs and propagates SUSPECT."""
    issues: List[ProcessingIssue] = []
    has_suspect = False
    for label, meas in inputs:
        if meas.quality in _UNUSABLE_QUALITIES or meas.evidence == EvidenceClassification.UNKNOWN:
            code = (
                ERR_CALIBRATION_EXPIRED
                if meas.quality == MeasurementQuality.CALIBRATION_EXPIRED
                else ("ERR_INSUFFICIENT_TELEMETRY" if meas.quality == MeasurementQuality.MISSING else ERR_INVALID_INPUT_QUALITY)
            )
            issues.append(
                ProcessingIssue(
                    stage="features",
                    severity=IssueSeverity.WARNING if meas.quality == MeasurementQuality.MISSING else IssueSeverity.CRITICAL,
                    code=code,
                    message=(
                        f"Cannot compute {field_name}: input '{label}' has "
                        f"quality={meas.quality.value}, evidence={meas.evidence.value}."
                    ),
                    field_name=field_name,
                    timestamp=timestamp,
                )
            )
            return None, issues
        if meas.quality == MeasurementQuality.SUSPECT:
            has_suspect = True
    return (MeasurementQuality.SUSPECT if has_suspect else MeasurementQuality.GOOD), issues


# Canonical near-zero threshold for apparent power, defined in canonical kVA:
# 1e-6 kVA = 0.001 VA = 1 mVA.
# Any apparent power is converted to its canonical kVA equivalent before comparison.
NEAR_ZERO_APPARENT_POWER_KVA: float = 1e-6

# Unit conversion factors to canonical base (kW, kVAR, kVA), derived directly
# from UNIT_NORMALIZATION_TO_CANONICAL to prevent competing conversion tables.
# Keys preserve exact SI case so milliwatt/millivar/milliVA ("m") are never
# conflated with megawatt/megavar/megaVA ("M").
POWER_SCALE_TO_CANONICAL: Dict[str, float] = {
    unit_symbol: scale
    for mtype in (
        MeasurementType.ACTIVE_POWER,
        MeasurementType.REACTIVE_POWER,
        MeasurementType.APPARENT_POWER,
    )
    for unit_symbol, (scale, _) in UNIT_NORMALIZATION_TO_CANONICAL[mtype].items()
}

# Derived apparent power unit matching exact SI input prefix
POWER_PREFIX_TO_APPARENT_UNIT: Dict[str, str] = {
    "W": "VA",
    "kW": "kVA",
    "MW": "MVA",
}


def normalize_power_to_canonical_kva(val: float, unit: str) -> Optional[float]:
    """Converts a power value in exact SI units (W/kW/MW/VAR/kVAR/MVAR/VA/kVA/MVA) to canonical kW/kVAR/kVA."""
    if not isinstance(unit, str):
        return None
    scale = POWER_SCALE_TO_CANONICAL.get(unit.strip())
    if scale is None:
        return None
    return val * scale


def calculate_apparent_power(
    p: Optional[Measurement[float]],
    q: Optional[Measurement[float]],
    asset_id: str,
    timestamp: datetime,
) -> Tuple[Optional[Measurement[float]], List[ProcessingIssue]]:
    """
    Computes apparent power from active and reactive power using overflow-safe math.hypot:
    S = hypot(P, Q) = sqrt(P² + Q²)

    Units:
    kW + kVAR -> kVA
    W + VAR -> VA
    MW + MVAR -> MVA

    Preserves conservative evidence and quality propagation from inputs.
    Rejects bool, NaN, infinity, and overflowed non-finite results.
    """
    issues: List[ProcessingIssue] = []

    # 0. Strict UTC Timestamp Check (no wall-clock synthesis or naive coercion)
    if timestamp is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISSING_TIMESTAMP,
                message="Cannot calculate apparent power: deterministic UTC timestamp is missing.",
                field_name="apparent_power",
                timestamp=None,
            )
        )
        return None, issues
    ts_issue = _validate_calc_timestamp(timestamp, "apparent_power")
    if ts_issue is not None:
        issues.append(ts_issue)
        return None, issues

    # 1. Missing Data Check
    if p is None or p.value is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="Cannot calculate apparent power: active power (P) is missing. Zero is not assumed.",
                field_name="active_power",
                timestamp=timestamp,
            )
        )
        return None, issues

    if q is None or q.value is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="Cannot calculate apparent power: reactive power (Q) is missing. Zero is not assumed.",
                field_name="reactive_power",
                timestamp=timestamp,
            )
        )
        return None, issues

    # 1b. Quality Check (reject BAD / OUT_OF_RANGE / CALIBRATION_EXPIRED / MISSING / UNKNOWN)
    quality, q_issues = _check_input_quality([("p", p), ("q", q)], "apparent_power", timestamp)
    if quality is None:
        issues.extend(q_issues)
        return None, issues

    # 1c. Timestamp synchronization & explicit timestamp consistency check
    ts_sync_issue = _validate_input_timestamps(
        [("P", p), ("Q", q)],
        explicit_ts=timestamp,
        field_name="apparent_power",
        issue_ts=timestamp,
    )
    if ts_sync_issue is not None:
        issues.append(ts_sync_issue)
        return None, issues

    # 2. Non-Finite / Boolean Checks
    if not _is_finite_number(p.value) or not _is_finite_number(q.value):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NON_FINITE_INPUT",
                message=f"Invalid or non-finite input encountered: P={p.value!r}, Q={q.value!r}.",
                field_name="apparent_power",
                timestamp=timestamp,
            )
        )
        return None, issues

    # 3. Unit Compatibility Verification (exact SI case; never conflate m vs M prefixes)
    p_unit = p.unit.strip() if isinstance(p.unit, str) else ""
    q_unit = q.unit.strip() if isinstance(q.unit, str) else ""

    # Determine output unit
    out_unit = "kVA"
    if p_unit == "kW" and q_unit == "kVAR":
        out_unit = "kVA"
        p_val = float(p.value)
        q_val = float(q.value)
    elif p_unit == "W" and q_unit == "VAR":
        out_unit = "VA"
        p_val = float(p.value)
        q_val = float(q.value)
    elif p_unit == "MW" and q_unit == "MVAR":
        out_unit = "MVA"
        p_val = float(p.value)
        q_val = float(q.value)
    else:
        # Cross-prefix normalization to canonical kW & kVAR -> kVA
        p_canon = normalize_power_to_canonical_kva(float(p.value), p.unit)
        q_canon = normalize_power_to_canonical_kva(float(q.value), q.unit)
        if p_canon is None or q_canon is None:
            issues.append(
                ProcessingIssue(
                    stage="features",
                    severity=IssueSeverity.CRITICAL,
                    code="ERR_INCOMPATIBLE_UNITS",
                    message=f"Incompatible power units for S calculation: P unit='{p.unit}', Q unit='{q.unit}'.",
                    field_name="apparent_power",
                    timestamp=timestamp,
                )
            )
            return None, issues
        p_val = p_canon
        q_val = q_canon
        out_unit = "kVA"

    # Guard post-scaling finiteness
    if not math.isfinite(p_val) or not math.isfinite(q_val):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message=f"Scaled power inputs exceed finite floating-point range: P={p.value} {p.unit}, Q={q.value} {q.unit}.",
                field_name="apparent_power",
                timestamp=timestamp,
            )
        )
        return None, issues

    # 4. Overflow-Safe Deterministic Calculation: S = hypot(P, Q)
    s_val = math.hypot(p_val, q_val)
    if not math.isfinite(s_val):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message=(
                    f"Calculated apparent power exceeds finite floating-point range "
                    f"(P={p.value} {p.unit}, Q={q.value} {q.unit})."
                ),
                field_name="apparent_power",
                timestamp=timestamp,
            )
        )
        return None, issues

    provenance_meta = {
        "formula_id": "APPARENT_POWER_FROM_P_Q",
        "equation": "hypot(P, Q)",
        "inputs": {
            "p": {"value": p.value, "unit": p.unit, "evidence": p.evidence.value},
            "q": {"value": q.value, "unit": q.unit, "evidence": q.evidence.value},
        },
        "asset_id": asset_id,
        "calculation_timestamp": timestamp.isoformat(),
    }

    measurement = Measurement(
        value=s_val,
        unit=out_unit,
        evidence=_propagate_evidence([p.evidence, q.evidence]),
        quality=quality,
        timestamp=timestamp,
        metadata=provenance_meta,
    )

    return measurement, issues


def calculate_power_factor(
    p: Optional[Measurement[float]],
    s: Optional[Measurement[float]],
    q: Optional[Measurement[float]] = None,
    asset_id: str = "",
    timestamp: Optional[datetime] = None,
) -> Tuple[Optional[Measurement[float]], List[ProcessingIssue]]:
    """
    Computes GridPulse Signed Power Factor from active and apparent power:
    PF = P / S

    GridPulse Signed Convention:
    - P > 0: Import / Consumption -> PF > 0
    - P < 0: Export / Generation  -> PF < 0
    - S >= 0
    - Domain: PF ∈ [-1.0, 1.0]

    Unit-independent numerical safety:
    - S is normalized to canonical kVA before comparing against NEAR_ZERO_APPARENT_POWER_KVA.

    No silent clamping:
    - If calculated |PF| > 1.0, domain validation fails with a structured issue.
    """
    issues: List[ProcessingIssue] = []

    # 0. Deterministic Strict UTC Timestamp Resolution (no wall-clock fallback)
    if timestamp is not None:
        ts_issue = _validate_calc_timestamp(timestamp, "power_factor")
        if ts_issue is not None:
            issues.append(ts_issue)
            return None, issues
        calc_ts: Optional[datetime] = timestamp
    else:
        ts_sync_early = _validate_input_timestamps(
            [("P", p), ("S", s)],
            explicit_ts=None,
            field_name="power_factor",
            issue_ts=None,
        )
        if ts_sync_early is not None:
            issues.append(ts_sync_early)
            return None, issues
        calc_ts = p.timestamp if (p is not None and p.timestamp is not None) else (
            s.timestamp if (s is not None and s.timestamp is not None) else None
        )
        if calc_ts is None:
            issues.append(
                ProcessingIssue(
                    stage="features",
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_MISSING_TIMESTAMP,
                    message=(
                        "Cannot calculate power factor: no authoritative UTC timestamp provided. "
                        "Wall-clock fallback is prohibited."
                    ),
                    field_name="power_factor",
                    timestamp=None,
                )
            )
            return None, issues

    # Verify input timestamp synchronization AND consistency with explicit timestamp
    ts_sync_issue = _validate_input_timestamps(
        [("P", p), ("S", s)],
        explicit_ts=timestamp,
        field_name="power_factor",
        issue_ts=calc_ts,
    )
    if ts_sync_issue is not None:
        issues.append(ts_sync_issue)
        return None, issues

    # 1. Missing Data Check
    if p is None or p.value is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="Cannot calculate power factor: active power (P) is missing. PF is not assumed to be 1.0.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    if s is None or s.value is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message="Cannot calculate power factor: apparent power (S) is missing. Zero is not assumed.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    # 1b. Quality Check
    quality, q_issues = _check_input_quality([("p", p), ("s", s)], "power_factor", calc_ts)
    if quality is None:
        issues.extend(q_issues)
        return None, issues

    # 2. Non-Finite / Boolean Check
    if not _is_finite_number(p.value) or not _is_finite_number(s.value):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NON_FINITE_INPUT",
                message=f"Invalid or non-finite input encountered: P={p.value!r}, S={s.value!r}.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    # 3. Unit-Independent Domain & Numerical Safety Checks on S
    # Normalize S to canonical kVA for unit-independent checks
    s_canon = normalize_power_to_canonical_kva(float(s.value), s.unit)
    if s_canon is None:
        # Fallback if unit unrecognized
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message=f"Unrecognized apparent power unit '{s.unit}' for power factor calculation.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    if not math.isfinite(s_canon):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message=f"Scaled apparent power S={s.value} {s.unit} exceeds finite floating-point range.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    if s_canon < 0.0:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_PHYSICAL_DOMAIN_VIOLATION",
                message=(
                    f"Apparent power magnitude cannot be negative (got S={s.value} {s.unit}). "
                    f"Silent conversion to abs(S) is prohibited."
                ),
                field_name="apparent_power",
                timestamp=calc_ts,
            )
        )
        return None, issues

    if s_canon <= NEAR_ZERO_APPARENT_POWER_KVA:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="WARN_NEAR_ZERO_APPARENT_POWER",
                message=(
                    f"Cannot compute power factor: apparent power S={s.value} {s.unit} "
                    f"({s_canon:.9f} kVA canonical) is below numerical safety threshold "
                    f"{NEAR_ZERO_APPARENT_POWER_KVA} kVA (1 mVA). Division by zero avoided."
                ),
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    # 4. Normalize P and S to identical units (canonical kW and kVA)
    p_canon = normalize_power_to_canonical_kva(float(p.value), p.unit)
    if p_canon is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message=f"Unrecognized active power unit '{p.unit}' for power factor calculation.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    if not math.isfinite(p_canon):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message=f"Scaled active power P={p.value} {p.unit} exceeds finite floating-point range.",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    # 5. Deterministic Calculation: PF = P / S
    raw_pf = p_canon / s_canon
    if not math.isfinite(raw_pf):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message=f"Calculated power factor is non-finite (P={p.value} {p.unit}, S={s.value} {s.unit}).",
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    # 6. Domain Validation (No Silent Clamping!)
    # Floating-point tolerance for exact unity comparison:
    # A difference within 1e-12 is accepted as mathematically 1.0 / -1.0
    if abs(raw_pf) > 1.0 + 1e-12:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_CALCULATED_PF_DOMAIN_VIOLATION",
                message=(
                    f"Calculated power factor {raw_pf:.6f} violates physical domain [-1.0, 1.0] "
                    f"(P={p.value} {p.unit}, S={s.value} {s.unit}). Silent clamping is prohibited; calculation rejected."
                ),
                field_name="power_factor",
                timestamp=calc_ts,
            )
        )
        return None, issues

    # If within floating-point tolerance of unity (e.g. 1.0000000000001), exact-clamp to 1.0
    pf_val = max(min(raw_pf, 1.0), -1.0)

    provenance_meta = {
        "formula_id": "POWER_FACTOR_FROM_P_S",
        "equation": "P / S",
        "convention": "GRIDPULSE_SIGNED_PF_P_DIV_S",
        "inputs": {
            "p": {"value": p.value, "unit": p.unit, "evidence": p.evidence.value},
            "s": {"value": s.value, "unit": s.unit, "evidence": s.evidence.value},
        },
        "asset_id": asset_id,
        "calculation_timestamp": calc_ts.isoformat(),
    }
    if q and q.value is not None:
        provenance_meta["reactive_quadrant"] = "INDUCTIVE_LAGGING" if q.value >= 0 else "CAPACITIVE_LEADING"

    measurement = Measurement(
        value=pf_val,
        unit="ratio",
        evidence=_propagate_evidence([p.evidence, s.evidence]),
        quality=quality,
        timestamp=calc_ts,
        metadata=provenance_meta,
    )

    return measurement, issues


def calculate_three_phase_average_voltage(
    va: Optional[Measurement[float]],
    vb: Optional[Measurement[float]],
    vc: Optional[Measurement[float]],
    asset_id: str,
    timestamp: datetime,
) -> Tuple[Optional[Measurement[float]], List[ProcessingIssue]]:
    """
    Computes three-phase average phase RMS voltage:
    V_avg = (V_A + V_B + V_C) / 3

    Explicitly identified as: average phase RMS voltage.
    Not line-to-line, not total voltage, not phase balance.
    All three phases must be present; missing phases are never invented.
    """
    issues: List[ProcessingIssue] = []

    # 0. Strict UTC Timestamp Check (no wall-clock synthesis or naive coercion)
    if timestamp is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISSING_TIMESTAMP,
                message="Cannot calculate three-phase average voltage: deterministic UTC timestamp is missing.",
                field_name="average_phase_voltage",
                timestamp=None,
            )
        )
        return None, issues
    ts_issue = _validate_calc_timestamp(timestamp, "average_phase_voltage")
    if ts_issue is not None:
        issues.append(ts_issue)
        return None, issues

    # Check that all three phases exist
    missing_phases = []
    if va is None or va.value is None:
        missing_phases.append("Phase A")
    if vb is None or vb.value is None:
        missing_phases.append("Phase B")
    if vc is None or vc.value is None:
        missing_phases.append("Phase C")

    if missing_phases:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message=(
                    f"Cannot calculate three-phase average voltage: missing telemetry for {', '.join(missing_phases)}. "
                    f"Missing phase voltages are never fabricated."
                ),
                field_name="average_phase_voltage",
                timestamp=timestamp,
            )
        )
        return None, issues

    # Quality check
    quality, q_issues = _check_input_quality([("va", va), ("vb", vb), ("vc", vc)], "average_phase_voltage", timestamp)
    if quality is None:
        issues.extend(q_issues)
        return None, issues

    # Timestamp synchronization & explicit timestamp consistency check
    ts_sync_issue = _validate_input_timestamps(
        [("VA", va), ("VB", vb), ("VC", vc)],
        explicit_ts=timestamp,
        field_name="average_phase_voltage",
        issue_ts=timestamp,
    )
    if ts_sync_issue is not None:
        issues.append(ts_sync_issue)
        return None, issues

    # Non-finite / boolean check
    if not (_is_finite_number(va.value) and _is_finite_number(vb.value) and _is_finite_number(vc.value)):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NON_FINITE_INPUT",
                message="Invalid or non-finite input encountered in phase voltages.",
                field_name="average_phase_voltage",
                timestamp=timestamp,
            )
        )
        return None, issues

    # Unit consistency check
    if not (va.unit == vb.unit == vc.unit):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message=f"Mismatched phase voltage units: VA='{va.unit}', VB='{vb.unit}', VC='{vc.unit}'.",
                field_name="average_phase_voltage",
                timestamp=timestamp,
            )
        )
        return None, issues

    v_avg = _safe_mean_of_three(float(va.value), float(vb.value), float(vc.value))
    if v_avg is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message="Calculated three-phase average voltage exceeds finite floating-point range.",
                field_name="average_phase_voltage",
                timestamp=timestamp,
            )
        )
        return None, issues

    provenance_meta = {
        "formula_id": "AVERAGE_PHASE_VOLTAGE_3P",
        "equation": "(V_A + V_B + V_C) / 3",
        "definition": "Average Phase RMS Voltage",
        "inputs": {
            "v_a": {"value": va.value, "unit": va.unit, "evidence": va.evidence.value},
            "v_b": {"value": vb.value, "unit": vb.unit, "evidence": vb.evidence.value},
            "v_c": {"value": vc.value, "unit": vc.unit, "evidence": vc.evidence.value},
        },
        "asset_id": asset_id,
        "calculation_timestamp": timestamp.isoformat(),
    }

    measurement = Measurement(
        value=v_avg,
        unit=va.unit,
        evidence=_propagate_evidence([va.evidence, vb.evidence, vc.evidence]),
        quality=quality,
        timestamp=timestamp,
        metadata=provenance_meta,
    )

    return measurement, issues


def calculate_three_phase_average_current(
    ia: Optional[Measurement[float]],
    ib: Optional[Measurement[float]],
    ic: Optional[Measurement[float]],
    asset_id: str,
    timestamp: datetime,
) -> Tuple[Optional[Measurement[float]], List[ProcessingIssue]]:
    """
    Computes three-phase average phase RMS current:
    I_avg = (I_A + I_B + I_C) / 3

    Explicitly identified as: average phase RMS current.
    Not total current, not phase balance.
    All three phases must be present; missing phases are never invented.
    """
    issues: List[ProcessingIssue] = []

    # 0. Strict UTC Timestamp Check (no wall-clock synthesis or naive coercion)
    if timestamp is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code=ERR_MISSING_TIMESTAMP,
                message="Cannot calculate three-phase average current: deterministic UTC timestamp is missing.",
                field_name="average_phase_current",
                timestamp=None,
            )
        )
        return None, issues
    ts_issue = _validate_calc_timestamp(timestamp, "average_phase_current")
    if ts_issue is not None:
        issues.append(ts_issue)
        return None, issues

    # Check that all three phases exist
    missing_phases = []
    if ia is None or ia.value is None:
        missing_phases.append("Phase A")
    if ib is None or ib.value is None:
        missing_phases.append("Phase B")
    if ic is None or ic.value is None:
        missing_phases.append("Phase C")

    if missing_phases:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.WARNING,
                code="ERR_INSUFFICIENT_TELEMETRY",
                message=(
                    f"Cannot calculate three-phase average current: missing telemetry for {', '.join(missing_phases)}. "
                    f"Missing phase currents are never fabricated."
                ),
                field_name="average_phase_current",
                timestamp=timestamp,
            )
        )
        return None, issues

    # Quality check
    quality, q_issues = _check_input_quality([("ia", ia), ("ib", ib), ("ic", ic)], "average_phase_current", timestamp)
    if quality is None:
        issues.extend(q_issues)
        return None, issues

    # Timestamp synchronization & explicit timestamp consistency check
    ts_sync_issue = _validate_input_timestamps(
        [("IA", ia), ("IB", ib), ("IC", ic)],
        explicit_ts=timestamp,
        field_name="average_phase_current",
        issue_ts=timestamp,
    )
    if ts_sync_issue is not None:
        issues.append(ts_sync_issue)
        return None, issues

    # Non-finite / boolean check
    if not (_is_finite_number(ia.value) and _is_finite_number(ib.value) and _is_finite_number(ic.value)):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NON_FINITE_INPUT",
                message="Invalid or non-finite input encountered in phase currents.",
                field_name="average_phase_current",
                timestamp=timestamp,
            )
        )
        return None, issues

    # Unit consistency check
    if not (ia.unit == ib.unit == ic.unit):
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_INCOMPATIBLE_UNITS",
                message=f"Mismatched phase current units: IA='{ia.unit}', IB='{ib.unit}', IC='{ic.unit}'.",
                field_name="average_phase_current",
                timestamp=timestamp,
            )
        )
        return None, issues

    i_avg = _safe_mean_of_three(float(ia.value), float(ib.value), float(ic.value))
    if i_avg is None:
        issues.append(
            ProcessingIssue(
                stage="features",
                severity=IssueSeverity.CRITICAL,
                code="ERR_NUMERICAL_OVERFLOW",
                message="Calculated three-phase average current exceeds finite floating-point range.",
                field_name="average_phase_current",
                timestamp=timestamp,
            )
        )
        return None, issues

    provenance_meta = {
        "formula_id": "AVERAGE_PHASE_CURRENT_3P",
        "equation": "(I_A + I_B + I_C) / 3",
        "definition": "Average Phase RMS Current",
        "inputs": {
            "i_a": {"value": ia.value, "unit": ia.unit, "evidence": ia.evidence.value},
            "i_b": {"value": ib.value, "unit": ib.unit, "evidence": ib.evidence.value},
            "i_c": {"value": ic.value, "unit": ic.unit, "evidence": ic.evidence.value},
        },
        "asset_id": asset_id,
        "calculation_timestamp": timestamp.isoformat(),
    }

    measurement = Measurement(
        value=i_avg,
        unit=ia.unit,
        evidence=_propagate_evidence([ia.evidence, ib.evidence, ic.evidence]),
        quality=quality,
        timestamp=timestamp,
        metadata=provenance_meta,
    )

    return measurement, issues
