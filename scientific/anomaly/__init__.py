"""
GridPulse — Anomaly Module (Stages 4.4–4.8)
Contracts, deterministic/hybrid/statistical detectors (M1–M7),
orchestration engine, and compact critical-event-preserving serialization.
"""

from scientific.anomaly.contracts import (
    AnomalyBaselineSpec,
    AnomalyDetectionConfig,
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
    BaselineDetectorConfig,
    ConsistencyDetectorConfig,
    DriftDetectorConfig,
    ExcursionDetectorConfig,
    FeatureBaselineStats,
    RateLimitRule,
    RateOfChangeDetectorConfig,
    TelemetryIntegrityConfig,
    ThermalResidualConfig,
    compute_anomaly_event_id,
)
from scientific.anomaly.detectors import (
    AnomalyDetector,
    DetectionContext,
    DriftDetector,
    ElectricalConsistencyDetector,
    ExcursionPersistenceDetector,
    RateOfChangeDetector,
    RobustBaselineDetector,
    TelemetryIntegrityDetector,
    ThermalResidualDetector,
)
from scientific.anomaly.engine import TransformerAnomalyEngine
from scientific.anomaly.serialization import (
    COMPACT_ANOMALY_SCHEMA_VERSION,
    AuditArtifactStore,
    paginate_critical_events,
    serialize_compact_anomaly_assessment,
    serialize_compact_anomaly_event,
)

__all__ = [
    # Contracts
    "AnomalyBaselineSpec",
    "AnomalyDetectionConfig",
    "AnomalyDetectionInput",
    "AnomalyDetectorStatus",
    "AnomalyEvent",
    "BaselineDetectorConfig",
    "ConsistencyDetectorConfig",
    "DriftDetectorConfig",
    "ExcursionDetectorConfig",
    "FeatureBaselineStats",
    "RateLimitRule",
    "RateOfChangeDetectorConfig",
    "TelemetryIntegrityConfig",
    "ThermalResidualConfig",
    "compute_anomaly_event_id",
    # Detectors & Engine
    "AnomalyDetector",
    "DetectionContext",
    "ExcursionPersistenceDetector",
    "RateOfChangeDetector",
    "ElectricalConsistencyDetector",
    "ThermalResidualDetector",
    "TelemetryIntegrityDetector",
    "RobustBaselineDetector",
    "DriftDetector",
    "TransformerAnomalyEngine",
    # Serialization
    "COMPACT_ANOMALY_SCHEMA_VERSION",
    "AuditArtifactStore",
    "paginate_critical_events",
    "serialize_compact_anomaly_assessment",
    "serialize_compact_anomaly_event",
]
