"""
GridPulse — Diagnostic Issues & Scientific Exceptions
Part of scientific.contracts (Source of Truth)

Defines:
1. ProcessingIssue: Structured diagnostics, alerts, and warnings collected during
   pipeline execution without crashing fault-tolerant operations.
2. Scientific Engine Exceptions: Formal typed exception hierarchy for strict
   validation and contract violations.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from scientific.contracts.enums import IssueSeverity


@dataclass(frozen=True)
class ProcessingIssue:
    """
    Structured issue recorded during scientific pipeline execution.
    Preserves diagnostic context when handling degraded or invalid telemetry.
    """
    stage: str
    severity: IssueSeverity
    code: str
    message: str
    field_name: Optional[str] = None
    timestamp: Optional[datetime] = None

    def __post_init__(self) -> None:
        if not self.stage or not self.stage.strip():
            raise ValueError("stage must be non-empty.")
        if not self.code or not self.code.strip():
            raise ValueError("code must be non-empty.")
        if not self.message or not self.message.strip():
            raise ValueError("message must be non-empty.")
        if self.timestamp is not None:
            if not isinstance(self.timestamp, datetime):
                raise ValueError(
                    f"ProcessingIssue timestamp must be a datetime or None, got {type(self.timestamp).__name__}."
                )
            if self.timestamp.tzinfo is None:
                raise ValueError(
                    f"ProcessingIssue timestamp '{self.timestamp}' must be timezone-aware strictly UTC (offset +00:00)."
                )
            offset = self.timestamp.tzinfo.utcoffset(self.timestamp)
            if offset is None or offset != timedelta(0):
                raise ValueError(
                    f"ProcessingIssue timestamp '{self.timestamp}' must be strictly UTC (offset +00:00), "
                    f"got offset {offset!r}."
                )


# ==============================================================================
# Domain Exception Hierarchy
# ==============================================================================

class ScientificEngineError(Exception):
    """Base exception for all GridPulse Scientific Engine errors."""
    pass


class TelemetryValidationError(ScientificEngineError):
    """Raised when raw telemetry fails schema, formatting, or parsing rules."""
    pass


class PhysicalBoundaryError(ScientificEngineError):
    """Raised when telemetry or computed quantities violate immutable physical laws."""
    pass


class InsufficientTelemetryError(ScientificEngineError):
    """Raised when observable telemetry is insufficient to compute an engineering metric."""
    pass


class ContractViolationError(ScientificEngineError):
    """Raised when data passed between scientific modules violates pipeline contracts."""
    pass


class AssetSpecError(ScientificEngineError):
    """Raised when a transformer asset specification is invalid or physically impossible."""
    pass


class ThermalModelError(ScientificEngineError):
    """Raised when thermal model parameters or state transitions violate scientific rules."""
    pass


# ==============================================================================
# Phase 2 Step 5: Thermal & Aging Diagnostic Issue Codes
# ==============================================================================

ERR_UNSPECIFIED_AGING_STANDARD = "ERR_UNSPECIFIED_AGING_STANDARD"
ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD = "ERR_UNSPECIFIED_THERMAL_MODEL_STANDARD"
ERR_UNVALIDATED_THERMAL_PARAMETERS = "ERR_UNVALIDATED_THERMAL_PARAMETERS"
ERR_INVALID_PARAMETER_VALUE = "ERR_INVALID_PARAMETER_VALUE"
ERR_INVALID_EXPONENT_RANGE = "ERR_INVALID_EXPONENT_RANGE"
ERR_UNESTABLISHED_INITIAL_THERMAL_STATE = "ERR_UNESTABLISHED_INITIAL_THERMAL_STATE"
ERR_UNSAFE_ARRHENIUS_EVALUATION = "ERR_UNSAFE_ARRHENIUS_EVALUATION"
WARN_UNCONFIGURED_REFERENCE_LIFE = "WARN_UNCONFIGURED_REFERENCE_LIFE"
WARN_ANOMALOUS_MEASURED_GRADIENT = "WARN_ANOMALOUS_MEASURED_GRADIENT"
WARN_TELEMETRY_GAP = "WARN_TELEMETRY_GAP"
WARN_INCOMPLETE_INTEGRATION_WINDOW = "WARN_INCOMPLETE_INTEGRATION_WINDOW"
WARN_NON_MONOTONIC_TIMESTAMPS = "WARN_NON_MONOTONIC_TIMESTAMPS"
ERR_ASSET_ID_MISMATCH = "ERR_ASSET_ID_MISMATCH"
ERR_INVALID_LOADING_QUALITY = "ERR_INVALID_LOADING_QUALITY"
ERR_INVALID_INPUT_QUALITY = "ERR_INVALID_INPUT_QUALITY"
ERR_CALIBRATION_EXPIRED = "ERR_CALIBRATION_EXPIRED"
WARN_UNKNOWN_RAW_STATUS_FLAG = "WARN_UNKNOWN_RAW_STATUS_FLAG"
ERR_MISSING_UNIT = "ERR_MISSING_UNIT"
WARN_MIXED_VOLTAGE_SEMANTICS = "WARN_MIXED_VOLTAGE_SEMANTICS"
WARN_READING_TIMESTAMP_MISMATCH = "WARN_READING_TIMESTAMP_MISMATCH"
INFO_MISSING_TELEMETRY = "INFO_MISSING_TELEMETRY"
INFO_ASSET_SPEC_UNAVAILABLE = "INFO_ASSET_SPEC_UNAVAILABLE"


# ==============================================================================
# Phase 2 Step 6: Phase Imbalance & Symmetrical Component Issue Codes
# ==============================================================================

ERR_INCOMPLETE_THREE_PHASE_TELEMETRY = "ERR_INCOMPLETE_THREE_PHASE_TELEMETRY"
ERR_MISMATCHED_PHASE_TIMESTAMPS = "ERR_MISMATCHED_PHASE_TIMESTAMPS"
ERR_MISSING_PHASOR_ANGLES = "ERR_MISSING_PHASOR_ANGLES"
ERR_INVALID_PHASE_IDENTIFICATION = "ERR_INVALID_PHASE_IDENTIFICATION"
ERR_INVALID_PHASE_SEQUENCE = "ERR_INVALID_PHASE_SEQUENCE"
ERR_DEGENERATE_POSITIVE_SEQUENCE = "ERR_DEGENERATE_POSITIVE_SEQUENCE"
ERR_MISSING_TIMESTAMP = "ERR_MISSING_TIMESTAMP"
ERR_RECONSTRUCTION_TOLERANCE_EXCEEDED = "ERR_RECONSTRUCTION_TOLERANCE_EXCEEDED"
ERR_UNVALIDATED_DERATING_PARAMETERS = "ERR_UNVALIDATED_DERATING_PARAMETERS"
ERR_UNSUPPORTED_ANGLE_UNIT = "ERR_UNSUPPORTED_ANGLE_UNIT"
ERR_INVALID_PHASOR_CONVENTION = "ERR_INVALID_PHASOR_CONVENTION"
WARN_ZERO_MEAN_MAGNITUDE = "WARN_ZERO_MEAN_MAGNITUDE"
WARN_DERATING_METHOD_UNAVAILABLE = "WARN_DERATING_METHOD_UNAVAILABLE"
WARN_UNVERIFIED_DERATING_PARAMETERS = "WARN_UNVERIFIED_DERATING_PARAMETERS"
WARN_VOLTAGE_UNBALANCE_EXCEEDS_LIMIT = "WARN_VOLTAGE_UNBALANCE_EXCEEDS_LIMIT"
WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT = "WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT"


