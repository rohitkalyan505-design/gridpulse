"""
GridPulse — Core Measurement Representation & Unit Metadata
Part of scientific.contracts (Source of Truth)

Defines:
1. Measurement[T]: Generic container encapsulating physical observations and metrics
   with strict unit, evidence classification, data quality, and UTC timestamp metadata.
2. UnitMetadata: Representation of engineering units, physical dimensions, and canonical bases.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
from typing import Any, Dict, Generic, Optional, TypeVar

from scientific.contracts.enums import EvidenceClassification, MeasurementQuality

T = TypeVar("T")


def _validate_strict_utc_timestamp(ts: datetime, label: str) -> None:
    """Enforces that ts is a timezone-aware datetime with UTC offset strictly timedelta(0)."""
    if not isinstance(ts, datetime):
        raise ValueError(f"{label} must be a datetime instance, got {type(ts).__name__}.")
    if ts.tzinfo is None:
        raise ValueError(f"{label} '{ts}' must be timezone-aware strictly UTC (offset +00:00).")
    offset = ts.tzinfo.utcoffset(ts)
    if offset is None or offset != timedelta(0):
        raise ValueError(
            f"{label} '{ts}' must be strictly UTC (offset +00:00), got offset {offset!r}."
        )


@dataclass(frozen=True)
class UnitMetadata:
    """
    Representation of engineering measurement units and dimensional metadata.
    Establishes canonical baseline units for internal consistency across modules.
    Does not perform active unit conversion arithmetic (reserved for future steps).
    """
    unit_symbol: str
    dimension: str
    canonical_unit: str
    description: str

    def __post_init__(self) -> None:
        if not self.unit_symbol or not self.unit_symbol.strip():
            raise ValueError("unit_symbol must be non-empty.")
        if not self.dimension or not self.dimension.strip():
            raise ValueError("dimension must be non-empty.")
        if not self.canonical_unit or not self.canonical_unit.strip():
            raise ValueError("canonical_unit must be non-empty.")


# Canonical engineering unit registry baseline
# Note: temperature_difference ("K") is intentionally distinct from absolute
# temperature ("degC") so temperature rises/gradients are never conflated with
# absolute Celsius readings.
CANONICAL_UNITS: Dict[str, UnitMetadata] = {
    "V": UnitMetadata(unit_symbol="V", dimension="voltage", canonical_unit="V", description="RMS Voltage (Volts)"),
    "kV": UnitMetadata(unit_symbol="kV", dimension="voltage", canonical_unit="V", description="Kilovolts"),
    "A": UnitMetadata(unit_symbol="A", dimension="current", canonical_unit="A", description="RMS Current (Amperes)"),
    "mA": UnitMetadata(unit_symbol="mA", dimension="current", canonical_unit="A", description="Milliamperes"),
    "kA": UnitMetadata(unit_symbol="kA", dimension="current", canonical_unit="A", description="Kiloamperes"),
    "W": UnitMetadata(unit_symbol="W", dimension="active_power", canonical_unit="kW", description="Active Power (Watts)"),
    "kW": UnitMetadata(unit_symbol="kW", dimension="active_power", canonical_unit="kW", description="Active Power (Kilowatts)"),
    "MW": UnitMetadata(unit_symbol="MW", dimension="active_power", canonical_unit="kW", description="Active Power (Megawatts)"),
    "VAR": UnitMetadata(unit_symbol="VAR", dimension="reactive_power", canonical_unit="kVAR", description="Reactive Power (Volt-Amperes Reactive)"),
    "kVAR": UnitMetadata(unit_symbol="kVAR", dimension="reactive_power", canonical_unit="kVAR", description="Reactive Power (kVAR)"),
    "MVAR": UnitMetadata(unit_symbol="MVAR", dimension="reactive_power", canonical_unit="kVAR", description="Reactive Power (MVAR)"),
    "VA": UnitMetadata(unit_symbol="VA", dimension="apparent_power", canonical_unit="kVA", description="Apparent Power (Volt-Amperes)"),
    "kVA": UnitMetadata(unit_symbol="kVA", dimension="apparent_power", canonical_unit="kVA", description="Apparent Power (Kilovolt-Amperes)"),
    "MVA": UnitMetadata(unit_symbol="MVA", dimension="apparent_power", canonical_unit="kVA", description="Apparent Power (Megavolt-Amperes)"),
    "degC": UnitMetadata(unit_symbol="degC", dimension="temperature", canonical_unit="degC", description="Temperature in degrees Celsius"),
    "C": UnitMetadata(unit_symbol="C", dimension="temperature", canonical_unit="degC", description="Alias for temperature in degrees Celsius"),
    "°C": UnitMetadata(unit_symbol="°C", dimension="temperature", canonical_unit="degC", description="Alias for temperature in degrees Celsius"),
    "K": UnitMetadata(unit_symbol="K", dimension="temperature_difference", canonical_unit="K", description="Temperature difference / rise in Kelvin"),
    "Hz": UnitMetadata(unit_symbol="Hz", dimension="frequency", canonical_unit="Hz", description="Grid Frequency in Hertz"),
    "pu": UnitMetadata(unit_symbol="pu", dimension="dimensionless", canonical_unit="pu", description="Per-Unit normalized value"),
    "percent": UnitMetadata(unit_symbol="percent", dimension="dimensionless", canonical_unit="percent", description="Percentage (0-100)"),
    "%": UnitMetadata(unit_symbol="%", dimension="dimensionless", canonical_unit="percent", description="Alias for percentage (0-100)"),
    "ratio": UnitMetadata(unit_symbol="ratio", dimension="dimensionless", canonical_unit="ratio", description="Dimensionless ratio"),
    "hours": UnitMetadata(unit_symbol="hours", dimension="time", canonical_unit="hours", description="Duration in hours"),
    "h": UnitMetadata(unit_symbol="h", dimension="time", canonical_unit="hours", description="Alias for duration in hours"),
    "seconds": UnitMetadata(unit_symbol="seconds", dimension="time", canonical_unit="seconds", description="Duration in seconds"),
    "degrees": UnitMetadata(unit_symbol="degrees", dimension="angle", canonical_unit="degrees", description="Phase angle in degrees"),
    "deg": UnitMetadata(unit_symbol="deg", dimension="angle", canonical_unit="degrees", description="Alias for phase angle in degrees"),
    "degree": UnitMetadata(unit_symbol="degree", dimension="angle", canonical_unit="degrees", description="Alias for phase angle in degrees"),
    "°": UnitMetadata(unit_symbol="°", dimension="angle", canonical_unit="degrees", description="Alias for phase angle in degrees"),
}


def is_finite_real(value: Any) -> bool:
    """
    Returns True iff value is a non-bool int or float convertible to a finite float.
    Safely catches OverflowError for oversized integers.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


@dataclass(frozen=True)
class Measurement(Generic[T]):
    """
    Fundamental unit of physical observation in GridPulse.
    Wraps an electrical or physical value with its scientific context:
    unit, evidence classification, data quality status, and UTC timestamp.

    Scientific Invariant:
    If quality is MISSING, value must be None and evidence must be UNKNOWN.
    Missing telemetry must never be silently fabricated with numerical defaults.
    """
    value: Optional[T]
    unit: str
    evidence: EvidenceClassification
    quality: MeasurementQuality
    timestamp: datetime
    sensor_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Validate timestamp is timezone-aware strictly UTC (offset == 0)
        _validate_strict_utc_timestamp(self.timestamp, "Measurement timestamp")

        # Validate unit is a non-empty, non-whitespace string (never infer units)
        if not isinstance(self.unit, str) or not self.unit.strip():
            raise ValueError(f"Measurement unit must be a non-empty string, got {self.unit!r}.")

        # Validate numeric values (reject booleans, NaN, +/- infinity, and overflowing integers)
        if isinstance(self.value, bool):
            raise ValueError(f"Measurement value must not be a boolean, got {self.value!r}.")
        if isinstance(self.value, (int, float)) and not is_finite_real(self.value):
            raise ValueError(f"Measurement numeric value must be finite, got {self.value!r}.")

        # Enforce missing-data representation contract
        if self.quality == MeasurementQuality.MISSING:
            if self.value is not None:
                raise ValueError("Measurement with quality MISSING must have value=None.")
            if self.evidence != EvidenceClassification.UNKNOWN:
                raise ValueError(
                    f"Measurement with quality MISSING must carry evidence=UNKNOWN, got '{self.evidence}'."
                )

        if self.value is None and self.quality not in (MeasurementQuality.MISSING, MeasurementQuality.BAD):
            raise ValueError(
                f"Measurement with None value must have quality MISSING or BAD, got '{self.quality}'."
            )

    @classmethod
    def create_missing(
        cls,
        unit: str,
        timestamp: datetime,
        sensor_id: Optional[str] = None,
        reason: str = "Telemetry not provided"
    ) -> "Measurement[None]":
        """Factory for explicitly creating a missing measurement conforming to scientific invariants."""
        _validate_strict_utc_timestamp(timestamp, "Measurement.create_missing timestamp")
        return cls(
            value=None,
            unit=unit,
            evidence=EvidenceClassification.UNKNOWN,
            quality=MeasurementQuality.MISSING,
            timestamp=timestamp,
            sensor_id=sensor_id,
            metadata={"missing_reason": reason}
        )
