"""
GridPulse — Anomaly Detectors Package (Stages 4.5–4.6)
Exports deterministic (M1, M2, M3, M5), hybrid thermal residual (M4),
and statistical (M6, M7) detector implementations.
"""

from scientific.anomaly.detectors.base import AnomalyDetector, DetectionContext
from scientific.anomaly.detectors.baseline import RobustBaselineDetector
from scientific.anomaly.detectors.consistency import ElectricalConsistencyDetector
from scientific.anomaly.detectors.drift import (
    DriftDetector,
    compute_theil_sen_and_mann_kendall,
    detect_page_hinkley_shifts,
)
from scientific.anomaly.detectors.excursions import ExcursionPersistenceDetector
from scientific.anomaly.detectors.rate_of_change import RateOfChangeDetector
from scientific.anomaly.detectors.telemetry import TelemetryIntegrityDetector
from scientific.anomaly.detectors.thermal_residual import ThermalResidualDetector

__all__ = [
    "AnomalyDetector",
    "DetectionContext",
    "ExcursionPersistenceDetector",
    "RateOfChangeDetector",
    "ElectricalConsistencyDetector",
    "ThermalResidualDetector",
    "TelemetryIntegrityDetector",
    "RobustBaselineDetector",
    "DriftDetector",
    "compute_theil_sen_and_mann_kendall",
    "detect_page_hinkley_shifts",
]
