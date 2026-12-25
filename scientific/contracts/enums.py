"""
GridPulse — Scientific Engine Shared Enumerations
Part of scientific.contracts (Source of Truth)

All scientific enumerations locked for Phase 2:
- EvidenceClassification: The 5-level scientific evidence classification.
- MeasurementQuality: Standardized telemetry quality states.
- IssueSeverity: Severity classification for processing issues.
- Transformer Asset Parameters: Cooling, insulation, winding material, and phases.
"""

from enum import Enum


class EvidenceClassification(str, Enum):
    """
    Locked 5-level scientific evidence classification.
    Every calculated, measured, or derived metric in GridPulse must carry
    one of these explicit evidence tags. Under no circumstances may an
    evidence level be upgraded to a higher level without legitimate physical instrumentation.
    """
    MEASURED = "MEASURED"
    CALCULATED = "CALCULATED"
    MODELED = "MODELED"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"


class MeasurementQuality(str, Enum):
    """
    Standardized telemetry data quality states.
    Applied to individual measurement points to reflect hardware validity,
    communication fidelity, and sanity boundaries.
    """
    GOOD = "GOOD"
    SUSPECT = "SUSPECT"
    BAD = "BAD"
    MISSING = "MISSING"
    OUT_OF_RANGE = "OUT_OF_RANGE"
    CALIBRATION_EXPIRED = "CALIBRATION_EXPIRED"


class IssueSeverity(str, Enum):
    """Severity levels for pipeline diagnostic issues and exceptions."""
    CRITICAL = "CRITICAL"
    WARNING = "WARNING"
    INFO = "INFO"


class CoolingType(str, Enum):
    """Standard transformer cooling classes (IEC 60076 / IEEE C57)."""
    ONAN = "ONAN"  # Oil Natural Air Natural
    ONAF = "ONAF"  # Oil Natural Air Forced
    OFAF = "OFAF"  # Oil Forced Air Forced
    OFWF = "OFWF"  # Oil Forced Water Forced
    AN = "AN"      # Dry-type Air Natural
    AF = "AF"      # Dry-type Air Forced


class InsulationClass(str, Enum):
    """Thermal insulation classes defining temperature index (IEC / IEEE)."""
    CLASS_A_105 = "CLASS_A_105"  # 105°C (Standard mineral oil immersed)
    CLASS_E_120 = "CLASS_E_120"  # 120°C
    CLASS_B_130 = "CLASS_B_130"  # 130°C
    CLASS_F_155 = "CLASS_F_155"  # 155°C
    CLASS_H_180 = "CLASS_H_180"  # 180°C


class WindingMaterial(str, Enum):
    """Conductor material for transformer windings."""
    COPPER = "COPPER"
    ALUMINUM = "ALUMINUM"


class PhaseIdentification(str, Enum):
    """Phase identification for multi-phase electrical networks."""
    PHASE_A = "A"
    PHASE_B = "B"
    PHASE_C = "C"
    NEUTRAL = "N"
    THREE_PHASE = "3P"


class LoadingState(str, Enum):
    """
    Deterministic transformer loading screening bands.
    The 0.30 and 0.80 boundaries are GridPulse configurable screening conventions.
    """
    LIGHT = "LIGHT"                              # 0.00 <= L < 0.30
    NORMAL = "NORMAL"                            # 0.30 <= L <= 0.80
    ELEVATED = "ELEVATED"                        # 0.80 < L <= continuous_threshold
    CONTINUOUS_OVERLOAD = "CONTINUOUS_OVERLOAD"  # continuous_threshold < L <= emergency_threshold
    EMERGENCY_OVERLOAD = "EMERGENCY_OVERLOAD"    # L > emergency_threshold


class OverloadSeverity(str, Enum):
    """Classification of an individual overload cycle."""
    CONTINUOUS_OVERLOAD = "CONTINUOUS_OVERLOAD"
    EMERGENCY_OVERLOAD = "EMERGENCY_OVERLOAD"


class ThermalModelStandard(str, Enum):
    """
    Standard formulation governing transformer thermal differential equations.
    Phase 2 Step 5: Explicitly selected with no default fallback.
    """
    IEEE = "IEEE"
    IEC = "IEC"


class AgingStandardPreference(str, Enum):
    """
    Explicit standard selection for insulation loss-of-life integration.
    Phase 2 Step 5: Mandatory configuration with no default fallback.
    """
    IEEE = "IEEE"
    IEC = "IEC"


class InsulationSystemType(str, Enum):
    """
    Transformer paper insulation thermal upgrade classification.
    Governs reference hot-spot temperatures and degradation kinetics.
    """
    THERMALLY_UPGRADED_PAPER = "THERMALLY_UPGRADED_PAPER"
    NON_THERMALLY_UPGRADED_PAPER = "NON_THERMALLY_UPGRADED_PAPER"


class ParameterSourceClass(str, Enum):
    """
    Scientific provenance classification for asset thermal model parameters.
    Only approved verified sources are admitted for production high-consequence calculations.
    """
    FACTORY_TEST = "FACTORY_TEST"
    MANUFACTURER_DOCUMENT = "MANUFACTURER_DOCUMENT"
    ASSET_VERIFIED = "ASSET_VERIFIED"
    ENGINEERING_ASSUMPTION = "ENGINEERING_ASSUMPTION"
    UNKNOWN = "UNKNOWN"


# ==============================================================================
# Phase 2 Step 6: Phase Imbalance & Symmetrical Components Enumerations
# ==============================================================================

class PhaseSequence(str, Enum):
    """
    Three-phase sequence rotation convention.
    Default standard positive sequence is ABC.
    """
    ABC = "ABC"
    ACB = "ACB"


class AngleUnit(str, Enum):
    """Angular unit for AC phasor phase angles."""
    DEGREES = "DEGREES"
    RADIANS = "RADIANS"


class PhasorAngleConvention(str, Enum):
    """
    Phasor angle reference convention.
    COSINE_REFERENCE: standard v(t) = sqrt(2)*V_rms*cos(omega*t + theta).
    """
    COSINE_REFERENCE = "COSINE_REFERENCE"


class DeratingMethod(str, Enum):
    """
    Supported methodology for transformer derating assessment under unbalanced loading.
    """
    MAX_PHASE_CURRENT_CAPACITY = "MAX_PHASE_CURRENT_CAPACITY"
    LOSS_BASED_NEGATIVE_SEQUENCE = "LOSS_BASED_NEGATIVE_SEQUENCE"
    MANUFACTURER_CURVE = "MANUFACTURER_CURVE"
    NONE = "NONE"


# ==============================================================================
# Stage 4.4: Anomaly Detection Contract Enumerations
# ==============================================================================

class AnomalyCategory(str, Enum):
    """High-level physical or telemetry category of an anomaly observation."""
    LOADING = "LOADING"
    PHASE_IMBALANCE = "PHASE_IMBALANCE"
    VOLTAGE_ELECTRICAL = "VOLTAGE_ELECTRICAL"
    THERMAL = "THERMAL"
    TELEMETRY_SENSOR = "TELEMETRY_SENSOR"
    TEMPORAL_DRIFT = "TEMPORAL_DRIFT"
    MULTIVARIATE = "MULTIVARIATE"


class AnomalyAttribution(str, Enum):
    """
    Causal attribution class separating data-quality diagnostics from
    operational excursions, behavioral deviations, residuals, and drift.
    DATA_QUALITY_OBSERVATION must never independently set anomaly_detected=True.
    """
    DATA_QUALITY_OBSERVATION = "DATA_QUALITY_OBSERVATION"
    MEASUREMENT_INCONSISTENCY = "MEASUREMENT_INCONSISTENCY"
    OPERATIONAL_EXCURSION = "OPERATIONAL_EXCURSION"
    BEHAVIORAL_DEVIATION = "BEHAVIORAL_DEVIATION"
    MODEL_RESIDUAL_OBSERVATION = "MODEL_RESIDUAL_OBSERVATION"
    DRIFT_OBSERVATION = "DRIFT_OBSERVATION"


class EvaluationStatus(str, Enum):
    """Explicit evaluation outcome for an anomaly detector or overall assessment."""
    EVALUATED = "EVALUATED"
    PARTIAL = "PARTIAL"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    SKIPPED_DISABLED = "SKIPPED_DISABLED"
    SKIPPED_MISSING_ASSET_SPEC = "SKIPPED_MISSING_ASSET_SPEC"
    SKIPPED_MISSING_BASELINE = "SKIPPED_MISSING_BASELINE"
    SKIPPED_MISSING_THERMAL = "SKIPPED_MISSING_THERMAL"
    FAILED_CLOSED = "FAILED_CLOSED"


class DetectorMethodType(str, Enum):
    """Mathematical methodology class of an anomaly detector."""
    DETERMINISTIC = "DETERMINISTIC"
    STATISTICAL = "STATISTICAL"
    HYBRID_PHYSICS_STATISTICAL = "HYBRID_PHYSICS_STATISTICAL"
    ML = "ML"  # Reserved; deferred until validated field data exists

