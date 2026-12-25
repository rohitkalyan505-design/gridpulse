"""
GridPulse — Anomaly Detector Interface & Execution Context
Defines the deterministic detector contract shared by M1–M7 without coupling
algorithms to orchestration, persistence, serialization, or LLMs.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional, Tuple

from scientific.anomaly.contracts import (
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
)
from scientific.contracts.enums import DetectorMethodType
from scientific.contracts.issues import ProcessingIssue


@dataclass(frozen=True)
class DetectionContext:
    """Resolved execution context shared across all detectors in a single run."""

    asset_id: str
    nominal_interval_seconds: Optional[float]
    max_gap_seconds: Optional[float]
    include_suspect_in_monitoring: bool


class AnomalyDetector(ABC):
    """Abstract base interface for deterministic and statistical anomaly detectors."""

    detector_id: str
    method_type: DetectorMethodType

    @abstractmethod
    def evaluate(
        self,
        input_data: AnomalyDetectionInput,
        context: DetectionContext,
    ) -> Tuple[List[AnomalyEvent], AnomalyDetectorStatus, List[ProcessingIssue]]:
        """Executes detection deterministically without mutating input_data."""
        raise NotImplementedError
