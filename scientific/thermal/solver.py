"""
GridPulse — Scientific Thermal & Aging Solvers
Part of scientific.thermal.

Implements verified, standard-specific differential thermal state solvers
and insulation aging degradation equations for:
1. IEEE Std C57.91-2011 (Annex G & Clause 5).
2. IEC 60076-7:2018 (Clause 7 & Clause 6).

SCIENTIFIC CONTRACT RULES:
- Reconciled IEEE K^(2y) and IEC K^y exponents.
- Exponential recurrence requires an established prior state; never manufactures initial conditions.
- Zero arbitrary Arrhenius clamping; safe numerical domain validation.
- Emits ERR_UNSAFE_ARRHENIUS_EVALUATION on domain or overflow failures.
"""

from datetime import datetime
import math
from typing import Optional, Tuple

from scientific.contracts.enums import (
    InsulationSystemType,
    IssueSeverity,
    ThermalModelStandard,
)
from scientific.contracts.issues import (
    ERR_UNSAFE_ARRHENIUS_EVALUATION,
    ProcessingIssue,
)


# ==============================================================================
# Reference Hot-Spot Temperatures (°C)
# ==============================================================================

IEEE_REF_TEMP_UPGRADED_C = 110.0       # IEEE C57.91 120°C insulation class (65°C rise)
IEEE_REF_TEMP_NON_UPGRADED_C = 95.0    # IEEE C57.91 105°C insulation class (55°C rise)

IEC_REF_TEMP_UPGRADED_C = 110.0        # IEC 60076-7 thermally upgraded paper
IEC_REF_TEMP_NON_UPGRADED_C = 98.0     # IEC 60076-7 non-thermally upgraded paper

ARRHENIUS_ACTIVATION_CONSTANT_B = 15000.0  # Activation energy constant (Kelvin)
KELVIN_OFFSET = 273.15


# ==============================================================================
# Standard-Specific Thermal Rise Formulations
# ==============================================================================

IEEE_WINDING_EXPONENT_MIN = 0.5
IEEE_WINDING_EXPONENT_MAX = 1.2
IEC_WINDING_EXPONENT_MIN = 1.0
IEC_WINDING_EXPONENT_MAX = 2.2


def _validate_finite_number(value: float, name: str) -> float:
    """Validates a real, non-bool numeric value convertible to a finite float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite numeric value (not bool), got {value!r}.")
    try:
        numeric = float(value)
    except OverflowError as ex:
        raise ValueError(
            f"{name} could not be converted to a finite float (got {value!r})."
        ) from ex
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be a finite numeric value (got {value!r}).")
    return numeric


def _validate_non_negative_finite(value: float, name: str) -> float:
    """Validates a finite non-negative numeric value (>= 0.0)."""
    numeric = _validate_finite_number(value, name)
    if numeric < 0.0:
        raise ValueError(f"{name} must be non-negative (got {value!r}).")
    return numeric


def _validate_positive_finite(value: float, name: str) -> float:
    """Validates a finite strictly positive numeric value (> 0.0)."""
    numeric = _validate_finite_number(value, name)
    if numeric <= 0.0:
        raise ValueError(f"{name} must be strictly positive (got {value!r}).")
    return numeric


def _require_finite_result(value: float, context: str) -> float:
    """Ensures an intermediate or final thermal solver value is finite."""
    if not math.isfinite(value):
        raise OverflowError(f"Numerical overflow or non-finite result in {context} (got {value!r}).")
    return value


def _validate_aging_temperature(
    hot_spot_temp_c: float,
    stage: str,
) -> Tuple[Optional[float], Optional[ProcessingIssue]]:
    """
    Validates hot_spot_temp_c for aging equations without coercing bool or raising
    uncaught TypeError/OverflowError.
    """
    if (
        isinstance(hot_spot_temp_c, bool)
        or not isinstance(hot_spot_temp_c, (int, float))
    ):
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=(
                f"Invalid hot-spot temperature type {type(hot_spot_temp_c).__name__} "
                f"({hot_spot_temp_c!r}); expected a finite real number (not bool)."
            ),
            field_name="hot_spot_temp_c",
        )
    try:
        temp_c = float(hot_spot_temp_c)
    except OverflowError:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=(
                f"Hot-spot temperature {hot_spot_temp_c!r} could not be converted "
                f"to a finite float."
            ),
            field_name="hot_spot_temp_c",
        )
    if not math.isfinite(temp_c):
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=f"Non-finite hot-spot temperature ({hot_spot_temp_c}°C) encountered.",
            field_name="hot_spot_temp_c",
        )
    return temp_c, None


def calculate_ieee_ultimate_top_oil_rise(
    loading_pu: float,
    rated_top_oil_rise_k: float,
    loss_ratio_r: float,
    oil_exponent_x: float,
) -> float:
    """
    IEEE Std C57.91-2011 ultimate top-oil temperature rise over ambient.
    delta_theta_oil,u = delta_theta_oil,rated * ((K^2 * R + 1) / (R + 1))^x
    """
    k = _validate_non_negative_finite(loading_pu, "loading_pu")
    rise = _validate_positive_finite(rated_top_oil_rise_k, "rated_top_oil_rise_k")
    r = _validate_non_negative_finite(loss_ratio_r, "loss_ratio_r")
    exp_x = _validate_positive_finite(oil_exponent_x, "oil_exponent_x")

    try:
        k_sq = _require_finite_result(k * k, "IEEE ultimate top-oil rise (K^2)")
        load_term = _require_finite_result(k_sq * r, "IEEE ultimate top-oil rise (K^2 * R)")
        numerator = _require_finite_result(load_term + 1.0, "IEEE ultimate top-oil rise (K^2 * R + 1)")
        denominator = _require_finite_result(r + 1.0, "IEEE ultimate top-oil rise (R + 1)")
        loss_factor = _require_finite_result(numerator / denominator, "IEEE ultimate top-oil rise (loss factor)")
        factor_pow = _require_finite_result(loss_factor ** exp_x, "IEEE ultimate top-oil rise (loss_factor^x)")
        return _require_finite_result(rise * factor_pow, "IEEE ultimate top-oil rise")
    except OverflowError as ex:
        raise OverflowError(f"Numerical overflow in IEEE ultimate top-oil rise calculation: {ex}") from ex


def calculate_ieee_ultimate_hot_spot_rise(
    loading_pu: float,
    rated_hot_spot_rise_k: float,
    winding_exponent_y: float,
) -> float:
    """
    IEEE Std C57.91-2011 ultimate hot-spot temperature rise over top oil.
    delta_theta_hs,u = delta_theta_hs,rated * K^(2 * y_ieee)
    """
    k = _validate_non_negative_finite(loading_pu, "loading_pu")
    rise = _validate_positive_finite(rated_hot_spot_rise_k, "rated_hot_spot_rise_k")
    exp_y = _validate_positive_finite(winding_exponent_y, "winding_exponent_y")
    if not (IEEE_WINDING_EXPONENT_MIN <= exp_y <= IEEE_WINDING_EXPONENT_MAX):
        raise ValueError(
            f"IEEE winding_exponent_y must be in [{IEEE_WINDING_EXPONENT_MIN}, "
            f"{IEEE_WINDING_EXPONENT_MAX}] (got {winding_exponent_y!r})."
        )
    if k == 0.0:
        return 0.0
    try:
        exponent = _require_finite_result(2.0 * exp_y, "IEEE ultimate hot-spot rise (2 * y)")
        factor = _require_finite_result(k ** exponent, "IEEE ultimate hot-spot rise (K^(2y))")
        return _require_finite_result(rise * factor, "IEEE ultimate hot-spot rise")
    except OverflowError as ex:
        raise OverflowError(f"Numerical overflow in IEEE ultimate hot-spot rise calculation: {ex}") from ex


def calculate_iec_ultimate_top_oil_rise(
    loading_pu: float,
    rated_top_oil_rise_k: float,
    loss_ratio_r: float,
    oil_exponent_x: float,
) -> float:
    """
    IEC 60076-7:2018 ultimate top-oil temperature rise over ambient.
    delta_theta_oil,u = delta_theta_oil,rated * ((1 + K^2 * R) / (1 + R))^x
    """
    k = _validate_non_negative_finite(loading_pu, "loading_pu")
    rise = _validate_positive_finite(rated_top_oil_rise_k, "rated_top_oil_rise_k")
    r = _validate_non_negative_finite(loss_ratio_r, "loss_ratio_r")
    exp_x = _validate_positive_finite(oil_exponent_x, "oil_exponent_x")

    try:
        k_sq = _require_finite_result(k * k, "IEC ultimate top-oil rise (K^2)")
        load_term = _require_finite_result(k_sq * r, "IEC ultimate top-oil rise (K^2 * R)")
        numerator = _require_finite_result(1.0 + load_term, "IEC ultimate top-oil rise (1 + K^2 * R)")
        denominator = _require_finite_result(1.0 + r, "IEC ultimate top-oil rise (1 + R)")
        loss_factor = _require_finite_result(numerator / denominator, "IEC ultimate top-oil rise (loss factor)")
        factor_pow = _require_finite_result(loss_factor ** exp_x, "IEC ultimate top-oil rise (loss_factor^x)")
        return _require_finite_result(rise * factor_pow, "IEC ultimate top-oil rise")
    except OverflowError as ex:
        raise OverflowError(f"Numerical overflow in IEC ultimate top-oil rise calculation: {ex}") from ex


def calculate_iec_ultimate_hot_spot_rise(
    loading_pu: float,
    rated_hot_spot_rise_k: float,
    winding_exponent_y: float,
) -> float:
    """
    IEC 60076-7:2018 ultimate hot-spot temperature rise over top oil.
    delta_theta_hs,u = (H * g_rated) * K^(y_iec) = delta_theta_hs,rated * K^(y_iec)
    Note: In IEC, exponent y_iec is applied directly to current ratio K.
    """
    k = _validate_non_negative_finite(loading_pu, "loading_pu")
    rise = _validate_positive_finite(rated_hot_spot_rise_k, "rated_hot_spot_rise_k")
    exp_y = _validate_positive_finite(winding_exponent_y, "winding_exponent_y")
    if not (IEC_WINDING_EXPONENT_MIN <= exp_y <= IEC_WINDING_EXPONENT_MAX):
        raise ValueError(
            f"IEC winding_exponent_y must be in [{IEC_WINDING_EXPONENT_MIN}, "
            f"{IEC_WINDING_EXPONENT_MAX}] (got {winding_exponent_y!r})."
        )
    if k == 0.0:
        return 0.0
    try:
        factor = _require_finite_result(k ** exp_y, "IEC ultimate hot-spot rise (K^y)")
        return _require_finite_result(rise * factor, "IEC ultimate hot-spot rise")
    except OverflowError as ex:
        raise OverflowError(f"Numerical overflow in IEC ultimate hot-spot rise calculation: {ex}") from ex


def solve_exponential_recurrence(
    prior_rise_k: float,
    ultimate_rise_k: float,
    duration_hours: float,
    time_constant_hours: float,
) -> float:
    """
    Exact analytical solution to the first-order linear thermal differential equation
    under piecewise constant loading over interval delta_t:
    delta_theta(t + dt) = delta_theta(t) * exp(-dt / tau) + delta_theta_u * (1 - exp(-dt / tau))
    """
    prior = _validate_finite_number(prior_rise_k, "prior_rise_k")
    ultimate = _validate_finite_number(ultimate_rise_k, "ultimate_rise_k")
    dt = _validate_non_negative_finite(duration_hours, "duration_hours")
    tau = _validate_positive_finite(time_constant_hours, "time_constant_hours")
    if dt == 0.0:
        return prior

    decay = math.exp(-dt / tau)
    _require_finite_result(decay, "exponential recurrence (decay)")
    term1 = _require_finite_result(prior * decay, "exponential recurrence (prior term)")
    term2 = _require_finite_result(ultimate * (1.0 - decay), "exponential recurrence (ultimate term)")
    return _require_finite_result(term1 + term2, "exponential recurrence")


# ==============================================================================
# Aging Rate & Degradation Kinetics
# ==============================================================================

def _safe_arrhenius_factor(
    temp_c: float,
    t_ref_c: float,
    field_name: str,
    stage: str,
) -> Tuple[Optional[float], Optional[ProcessingIssue]]:
    t_abs_k = temp_c + KELVIN_OFFSET
    if not math.isfinite(t_abs_k) or t_abs_k <= 0.0:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=(
                f"Hot-spot temperature {temp_c}°C violates absolute zero "
                f"({t_abs_k:.2f} K <= 0 K). Thermodynamic violation."
            ),
            field_name="hot_spot_temp_c",
        )

    t_ref_k = t_ref_c + KELVIN_OFFSET
    exponent = (ARRHENIUS_ACTIVATION_CONSTANT_B / t_ref_k) - (ARRHENIUS_ACTIVATION_CONSTANT_B / t_abs_k)
    if not math.isfinite(exponent) or exponent >= 700.0:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=(
                f"Arrhenius exponent {exponent:.2f} at hot-spot temperature {temp_c}°C "
                f"would cause numerical float overflow."
            ),
            field_name=field_name,
        )
    if exponent <= -700.0:
        return 0.0, None
    try:
        result = math.exp(exponent)
    except OverflowError:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=f"Arrhenius exponential overflow at hot-spot temperature {temp_c}°C.",
            field_name=field_name,
        )
    if not math.isfinite(result):
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=f"Non-finite Arrhenius aging factor at hot-spot temperature {temp_c}°C.",
            field_name=field_name,
        )
    return result, None


def calculate_ieee_aging_acceleration_factor(
    hot_spot_temp_c: float,
    insulation_system: InsulationSystemType,
    stage: str = "thermal_aging_solver",
) -> Tuple[Optional[float], Optional[ProcessingIssue], float]:
    """
    Evaluates IEEE Std C57.91-2011 Aging Acceleration Factor (F_AA).
    F_AA = exp(15000 / (T_ref + 273.15) - 15000 / (theta_hs + 273.15))

    Returns:
        (f_aa, issue, ref_temp_c)
        If calculation violates thermodynamics or causes numerical overflow,
        returns (None, ProcessingIssue, ref_temp_c).
    """
    if insulation_system == InsulationSystemType.THERMALLY_UPGRADED_PAPER:
        t_ref_c = IEEE_REF_TEMP_UPGRADED_C
    else:
        t_ref_c = IEEE_REF_TEMP_NON_UPGRADED_C

    temp_c, temp_issue = _validate_aging_temperature(hot_spot_temp_c, stage)
    if temp_issue is not None or temp_c is None:
        return None, temp_issue, t_ref_c

    f_aa, issue = _safe_arrhenius_factor(temp_c, t_ref_c, "aging_acceleration_factor_faa", stage)
    return f_aa, issue, t_ref_c


def calculate_iec_relative_ageing_rate(
    hot_spot_temp_c: float,
    insulation_system: InsulationSystemType,
    stage: str = "thermal_aging_solver",
) -> Tuple[Optional[float], Optional[ProcessingIssue], float]:
    """
    Evaluates IEC 60076-7:2018 Relative Ageing Rate (V).
    For non-upgraded paper:
        V = 2^((theta_hs - 98.0) / 6.0)
    For thermally upgraded paper:
        V = exp(15000 / (110.0 + 273.15) - 15000 / (theta_hs + 273.15))

    Returns:
        (v, issue, ref_temp_c)
    """
    if insulation_system == InsulationSystemType.THERMALLY_UPGRADED_PAPER:
        t_ref_c = IEC_REF_TEMP_UPGRADED_C
        temp_c, temp_issue = _validate_aging_temperature(hot_spot_temp_c, stage)
        if temp_issue is not None or temp_c is None:
            return None, temp_issue, t_ref_c
        v_val, issue = _safe_arrhenius_factor(temp_c, t_ref_c, "relative_ageing_rate_v", stage)
        return v_val, issue, t_ref_c

    # Non-thermally upgraded paper: IEC 2^((theta_hs - 98) / 6)
    t_ref_c = IEC_REF_TEMP_NON_UPGRADED_C
    temp_c, temp_issue = _validate_aging_temperature(hot_spot_temp_c, stage)
    if temp_issue is not None or temp_c is None:
        return None, temp_issue, t_ref_c

    t_abs_k = temp_c + KELVIN_OFFSET
    if not math.isfinite(t_abs_k) or t_abs_k <= 0.0:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=f"Hot-spot temperature {temp_c}°C violates absolute zero.",
            field_name="hot_spot_temp_c",
        ), t_ref_c

    power = (temp_c - t_ref_c) / 6.0
    if not math.isfinite(power) or power >= 1020.0:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=(
                f"IEC aging power 2^{power:.2f} at hot-spot temperature {temp_c}°C "
                f"would cause numerical float overflow."
            ),
            field_name="relative_ageing_rate_v",
        ), t_ref_c

    if power <= -1020.0:
        return 0.0, None, t_ref_c

    try:
        result = 2.0 ** power
    except OverflowError:
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=f"IEC aging exponential overflow at hot-spot temperature {temp_c}°C.",
            field_name="relative_ageing_rate_v",
        ), t_ref_c
    if not math.isfinite(result):
        return None, ProcessingIssue(
            stage=stage,
            severity=IssueSeverity.CRITICAL,
            code=ERR_UNSAFE_ARRHENIUS_EVALUATION,
            message=f"Non-finite IEC relative ageing rate at hot-spot temperature {temp_c}°C.",
            field_name="relative_ageing_rate_v",
        ), t_ref_c
    return result, None, t_ref_c
