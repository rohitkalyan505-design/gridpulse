"""
GridPulse — Thermal Analysis Module Contracts
Part of scientific.thermal.

Boundary contracts for transformer thermal dynamics and insulation degradation.
Phase 2 Step 5: Complete Scientific Contracts (v2.5.0 Specification).
Enforces:
1. ParameterSourceClass provenance for all physical thermal parameters.
2. Mandatory explicit ThermalModelStandard (IEEE vs IEC) with zero defaults.
3. Mandatory explicit AgingStandardPreference (IEEE vs IEC) with zero defaults.
4. Rigid validation rejecting generic engineering assumptions for high-consequence calculations.
5. Forward-interval semantics and typed inputs/results.
"""

from dataclasses import dataclass, field
from datetime import datetime
import math
from typing import Any, Dict, List, Optional, Union

from scientific.contracts.asset import TransformerAssetSpec
from scientific.contracts.enums import (
    AgingStandardPreference,
    EvidenceClassification,
    InsulationSystemType,
    IssueSeverity,
    MeasurementQuality,
    ParameterSourceClass,
    ThermalModelStandard,
)
from scientific.contracts.issues import (
    ERR_ASSET_ID_MISMATCH,
    ERR_INVALID_EXPONENT_RANGE,
    ERR_INVALID_PARAMETER_VALUE,
    ERR_UNVALIDATED_THERMAL_PARAMETERS,
    ProcessingIssue,
)
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import (
    ElectricalFeaturesResult,
    ThermalIntervalResult,
    ThermalStateResult,
    TransformerLoadingResult,
)


@dataclass(frozen=True)
class ProvenancedParameter:
    """
    Encapsulates a single engineering thermal parameter with immutable provenance.
    Enforces that high-consequence modeled calculations only consume parameters
    derived from verified test documentation or verified asset records.
    """
    parameter_name: str
    value: float
    unit: str
    source_class: ParameterSourceClass
    reference_document: str
    is_verified: bool
    applicable_asset_id: str
    validity_conditions: Dict[str, Any] = field(default_factory=dict)

    def is_approved_for_high_consequence(self) -> bool:
        """
        Returns True only if the parameter originates from an approved verified source.
        ENGINEERING_ASSUMPTION and UNKNOWN are strictly rejected.
        """
        return self.is_verified and self.source_class in {
            ParameterSourceClass.FACTORY_TEST,
            ParameterSourceClass.MANUFACTURER_DOCUMENT,
            ParameterSourceClass.ASSET_VERIFIED,
        }


@dataclass(frozen=True)
class ThermalModelParameters:
    """
    Physical parameters required for thermal differential models (IEEE C57.91 / IEC 60076-7).
    All fields are backed by ProvenancedParameter records.
    """
    rated_top_oil_rise_k: ProvenancedParameter
    loss_ratio_r: ProvenancedParameter
    oil_exponent_x: ProvenancedParameter
    time_constant_oil_hours: ProvenancedParameter
    time_constant_winding_hours: ProvenancedParameter
    winding_exponent_y: ProvenancedParameter  # IEEE: y_ieee in K^(2y) | IEC: y_iec in K^y
    rated_hot_spot_rise_k: Optional[ProvenancedParameter] = None  # IEEE delta_theta_hs_rated or IEC H*g
    hot_spot_factor_h: Optional[ProvenancedParameter] = None       # IEC H factor
    winding_to_oil_gradient_g: Optional[ProvenancedParameter] = None  # IEC g_rated in K
    reference_life_hours: Optional[ProvenancedParameter] = None

    def validate_for_high_consequence(
        self,
        model_standard: ThermalModelStandard,
        stage: str = "thermal_parameter_validation",
        expected_asset_id: Optional[str] = None,
    ) -> List[ProcessingIssue]:
        """
        Validates all mandatory thermal parameters against high-consequence requirements,
        asset association, finite numerical domains, and model-specific formulations.
        """
        issues: List[ProcessingIssue] = []

        # Common mandatory parameters
        mandatory_params = [
            self.rated_top_oil_rise_k,
            self.loss_ratio_r,
            self.oil_exponent_x,
            self.time_constant_oil_hours,
            self.time_constant_winding_hours,
            self.winding_exponent_y,
        ]

        # Model-specific parameters
        if model_standard == ThermalModelStandard.IEEE:
            if self.rated_hot_spot_rise_k is None:
                issues.append(
                    ProcessingIssue(
                        stage=stage,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_UNVALIDATED_THERMAL_PARAMETERS,
                        message="IEEE thermal model profile requires 'rated_hot_spot_rise_k'.",
                        field_name="rated_hot_spot_rise_k",
                    )
                )
            else:
                mandatory_params.append(self.rated_hot_spot_rise_k)
        elif model_standard == ThermalModelStandard.IEC:
            if self.rated_hot_spot_rise_k is None:
                if self.hot_spot_factor_h is None or self.winding_to_oil_gradient_g is None:
                    issues.append(
                        ProcessingIssue(
                            stage=stage,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_UNVALIDATED_THERMAL_PARAMETERS,
                            message=(
                                "IEC thermal model profile requires either 'rated_hot_spot_rise_k' "
                                "or both 'hot_spot_factor_h' and 'winding_to_oil_gradient_g'."
                            ),
                            field_name="rated_hot_spot_rise_k",
                        )
                    )
                else:
                    mandatory_params.extend([self.hot_spot_factor_h, self.winding_to_oil_gradient_g])
            else:
                mandatory_params.append(self.rated_hot_spot_rise_k)

        # Check asset association, source class, finiteness, and positive value for all required parameters
        for p in mandatory_params:
            if expected_asset_id is not None:
                if not p.applicable_asset_id or not p.applicable_asset_id.strip():
                    issues.append(
                        ProcessingIssue(
                            stage=stage,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_ASSET_ID_MISMATCH,
                            message=(
                                f"Thermal parameter '{p.parameter_name}' is missing 'applicable_asset_id'. "
                                f"Expected '{expected_asset_id}'."
                            ),
                            field_name=p.parameter_name,
                        )
                    )
                elif p.applicable_asset_id != expected_asset_id:
                    issues.append(
                        ProcessingIssue(
                            stage=stage,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_ASSET_ID_MISMATCH,
                            message=(
                                f"Thermal parameter '{p.parameter_name}' belongs to asset "
                                f"'{p.applicable_asset_id}', which does not match target asset "
                                f"'{expected_asset_id}'."
                            ),
                            field_name=p.parameter_name,
                        )
                    )

            if not p.is_approved_for_high_consequence():
                issues.append(
                    ProcessingIssue(
                        stage=stage,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_UNVALIDATED_THERMAL_PARAMETERS,
                        message=(
                            f"Thermal parameter '{p.parameter_name}' has unapproved source class "
                            f"'{p.source_class.value}' or is_verified=False. Generic engineering "
                            f"assumptions are strictly prohibited for high-consequence thermal calculations."
                        ),
                        field_name=p.parameter_name,
                    )
                )
            if isinstance(p.value, bool) or not isinstance(p.value, (int, float)) or not math.isfinite(p.value):
                issues.append(
                    ProcessingIssue(
                        stage=stage,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_INVALID_PARAMETER_VALUE,
                        message=f"Thermal parameter '{p.parameter_name}' must be a finite numeric value (got {p.value!r}).",
                        field_name=p.parameter_name,
                    )
                )
            elif p.value <= 0.0:
                issues.append(
                    ProcessingIssue(
                        stage=stage,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_INVALID_PARAMETER_VALUE,
                        message=f"Thermal parameter '{p.parameter_name}' value must be positive (got {p.value}).",
                        field_name=p.parameter_name,
                    )
                )

        # Physical domain constraint: winding thermal time constant must be strictly less than oil time constant
        tau_w = self.time_constant_winding_hours.value
        tau_o = self.time_constant_oil_hours.value
        if (
            not isinstance(tau_w, bool)
            and not isinstance(tau_o, bool)
            and math.isfinite(tau_w)
            and math.isfinite(tau_o)
            and tau_w > 0.0
            and tau_o > 0.0
            and tau_w >= tau_o
        ):
            issues.append(
                ProcessingIssue(
                    stage=stage,
                    severity=IssueSeverity.CRITICAL,
                    code=ERR_INVALID_PARAMETER_VALUE,
                    message=(
                        f"Winding time constant ({tau_w} h) must be strictly less than "
                        f"top-oil time constant ({tau_o} h)."
                    ),
                    field_name="time_constant_winding_hours",
                )
            )

        # Validate standard-specific exponent ranges (skip if non-finite already reported)
        y_val = self.winding_exponent_y.value
        if not isinstance(y_val, bool) and isinstance(y_val, (int, float)) and math.isfinite(y_val):
            if model_standard == ThermalModelStandard.IEEE:
                # IEEE winding exponent y_ieee (standard symbol m) in K^(2y): typical 0.8, valid range [0.5, 1.2]
                if not (0.5 <= y_val <= 1.2):
                    issues.append(
                        ProcessingIssue(
                            stage=stage,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_INVALID_EXPONENT_RANGE,
                            message=(
                                f"IEEE winding exponent y={y_val} is outside valid "
                                f"range [0.5, 1.2] (applicable to K^(2y)). Verify parameter mapping."
                            ),
                            field_name="winding_exponent_y",
                        )
                    )
            elif model_standard == ThermalModelStandard.IEC:
                # IEC winding exponent y_iec in K^y: typical 1.3 - 1.6, valid range [1.0, 2.2]
                if not (1.0 <= y_val <= 2.2):
                    issues.append(
                        ProcessingIssue(
                            stage=stage,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_INVALID_EXPONENT_RANGE,
                            message=(
                                f"IEC winding exponent y={y_val} is outside valid "
                                f"range [1.0, 2.2] (applicable to K^y). Verify parameter mapping."
                            ),
                            field_name="winding_exponent_y",
                        )
                    )

        # Note (Founder Decision — Option A):
        # Range enforcement for oil_exponent_x (previously [0.5, 1.2]) is deferred until
        # a verified engineering reference is established. Safe numeric validation above
        # already enforces numeric, non-bool, finite, and strictly positive (> 0.0) values.

        # Validate optional reference life if supplied
        if self.reference_life_hours is not None:
            ref_p = self.reference_life_hours
            if expected_asset_id is not None:
                if not ref_p.applicable_asset_id or not ref_p.applicable_asset_id.strip() or ref_p.applicable_asset_id != expected_asset_id:
                    issues.append(
                        ProcessingIssue(
                            stage=stage,
                            severity=IssueSeverity.CRITICAL,
                            code=ERR_ASSET_ID_MISMATCH,
                            message=(
                                f"Reference life parameter '{ref_p.parameter_name}' asset "
                                f"'{ref_p.applicable_asset_id}' does not match target asset '{expected_asset_id}'."
                            ),
                            field_name="reference_life_hours",
                        )
                    )
            if not ref_p.is_approved_for_high_consequence():
                issues.append(
                    ProcessingIssue(
                        stage=stage,
                        severity=IssueSeverity.WARNING,
                        code=ERR_UNVALIDATED_THERMAL_PARAMETERS,
                        message=(
                            f"Reference life parameter '{ref_p.parameter_name}' "
                            f"has unapproved source class '{ref_p.source_class.value}'. "
                            f"Loss-of-life percentage will remain UNKNOWN."
                        ),
                        field_name="reference_life_hours",
                    )
                )
            elif isinstance(ref_p.value, bool) or not isinstance(ref_p.value, (int, float)) or not math.isfinite(ref_p.value) or ref_p.value <= 0.0:
                issues.append(
                    ProcessingIssue(
                        stage=stage,
                        severity=IssueSeverity.CRITICAL,
                        code=ERR_INVALID_PARAMETER_VALUE,
                        message=(
                            f"Reference life parameter value must be finite and positive "
                            f"(got {ref_p.value!r})."
                        ),
                        field_name="reference_life_hours",
                    )
                )

        return issues


def validate_thermal_asset_id(asset_id: Any) -> str:
    """
    Strictly validates a thermal analysis asset identifier.
    Rejects non-strings, empty strings, whitespace-only strings, and leading/trailing whitespace.
    Never silently trims or substitutes a default identifier.
    """
    if not isinstance(asset_id, str):
        raise ValueError(
            f"asset_id must be a non-empty string (got {type(asset_id).__name__}: {asset_id!r})."
        )
    if not asset_id or not asset_id.strip():
        raise ValueError("asset_id must be a non-empty, non-whitespace string.")
    if asset_id != asset_id.strip():
        raise ValueError(
            f"asset_id must not contain leading or trailing whitespace (got {asset_id!r})."
        )
    return asset_id


def validate_continuity_tolerance_seconds(value: Any) -> float:
    """
    Strictly validates continuity_tolerance_seconds.
    Accepts finite non-negative numeric values (0.0 denotes strict continuity).
    Rejects bool, NaN, +/-Infinity, negative values, non-numeric types, and
    integers that overflow float conversion. No arbitrary upper bound is enforced.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"continuity_tolerance_seconds must be a finite non-negative numeric value "
            f"(not bool), got {value!r}."
        )
    try:
        numeric = float(value)
    except OverflowError as ex:
        raise ValueError(
            f"continuity_tolerance_seconds could not be converted to a finite float (got {value!r})."
        ) from ex
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(
            f"continuity_tolerance_seconds must be finite and >= 0.0 (got {value!r})."
        )
    if numeric == 0.0:
        return 0.0
    return numeric


@dataclass(frozen=True)
class ThermalAnalysisInput:
    """
    Contract defining input requirements for transformer thermal and aging analytics.
    Phase 2 Step 5: Forward-interval batch and step processing.
    """
    asset_id: str
    loading_results: List[TransformerLoadingResult]
    thermal_parameters: Optional[ThermalModelParameters]
    insulation_system: InsulationSystemType
    thermal_model_standard: Optional[ThermalModelStandard]  # Mandatory: No default permitted!
    aging_standard: Optional[AgingStandardPreference]       # Mandatory: No default permitted!
    ambient_temperature_series: Optional[List[Optional[float]]] = None
    measured_top_oil_series: Optional[List[Optional[float]]] = None
    measured_hot_spot_series: Optional[List[Optional[float]]] = None
    initial_prior_thermal_state: Optional[ThermalStateResult] = None
    continuity_tolerance_seconds: float = 900.0

    # Backward compatibility attributes
    features: Optional[ElectricalFeaturesResult] = None
    loading: Optional[TransformerLoadingResult] = None
    ambient_temp: Optional[Measurement[float]] = None
    asset_spec: Optional[TransformerAssetSpec] = None

    def __post_init__(self) -> None:
        validate_thermal_asset_id(self.asset_id)
        validate_continuity_tolerance_seconds(self.continuity_tolerance_seconds)
