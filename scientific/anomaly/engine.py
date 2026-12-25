"""
GridPulse — Transformer Anomaly Detection Engine (Stage 4.7)
Orchestrates deterministic (M5, M1, M2, M3), hybrid physics-statistical (M4),
and statistical (M6, M7) detectors over a full ScientificPipelineResult.

Architectural Guarantees:
- Zero mutation of upstream pipeline or measurement objects.
- Zero wall-clock fallback, zero network/DB calls, zero LLM usage.
- Deterministic detector order and event order.
- anomaly_detected=True ONLY when >= 1 non-data-quality event qualifies.
- Pure M5 DATA_QUALITY_OBSERVATION events NEVER set anomaly_detected=True.
- drift_detected=True ONLY when >= 1 DRIFT_OBSERVATION event qualifies.
- anomaly_score and drift_score remain None when no qualifying score exists.
- confidence remains None (never fabricated).
- Every CRITICAL event is preserved individually.
"""

from typing import Dict, List, Optional, Sequence, Tuple

from scientific.anomaly.contracts import (
    AnomalyDetectionInput,
    AnomalyDetectorStatus,
    AnomalyEvent,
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
from scientific.anomaly.grouping import sort_events_deterministically
from scientific.anomaly.quality import resolve_max_gap_seconds
from scientific.contracts.enums import (
    AnomalyAttribution,
    EvaluationStatus,
    IssueSeverity,
)
from scientific.contracts.issues import ProcessingIssue
from scientific.contracts.measurement import Measurement
from scientific.contracts.results import AnomalyAssessmentResult


def _default_detectors() -> Tuple[AnomalyDetector, ...]:
    """Fixed deterministic execution order: integrity -> deterministic -> thermal -> statistical."""
    return (
        TelemetryIntegrityDetector(),
        ExcursionPersistenceDetector(),
        RateOfChangeDetector(),
        ElectricalConsistencyDetector(),
        ThermalResidualDetector(),
        RobustBaselineDetector(),
        DriftDetector(),
    )


def _max_abs_score(events: Sequence[AnomalyEvent]) -> Optional[Measurement[float]]:
    best: Optional[Measurement[float]] = None
    for ev in events:
        sc = ev.peak_score
        if sc is not None and sc.value is not None:
            if best is None or abs(sc.value) > abs(best.value):
                best = sc
    return best


def _resolve_overall_status(
    statuses: Dict[str, AnomalyDetectorStatus],
) -> EvaluationStatus:
    """
    Aggregates per-detector statuses honestly:
    - Any FAILED_CLOSED with zero EVALUATED/PARTIAL -> FAILED_CLOSED
    - Any FAILED_CLOSED alongside EVALUATED/PARTIAL -> PARTIAL
    - All enabled EVALUATED -> EVALUATED
    - Mix of EVALUATED/PARTIAL and INSUFFICIENT/SKIPPED -> PARTIAL
    - All enabled SKIPPED_DISABLED -> SKIPPED_DISABLED
    - Otherwise -> INSUFFICIENT_EVIDENCE
    """
    active = [s for s in statuses.values() if s.status != EvaluationStatus.SKIPPED_DISABLED]
    if not active:
        return EvaluationStatus.SKIPPED_DISABLED

    has_failed = any(s.status == EvaluationStatus.FAILED_CLOSED for s in active)
    has_eval = any(s.status == EvaluationStatus.EVALUATED for s in active)
    has_partial = any(s.status == EvaluationStatus.PARTIAL for s in active)
    all_eval = all(s.status == EvaluationStatus.EVALUATED for s in active)

    if all_eval:
        return EvaluationStatus.EVALUATED
    if has_failed and not (has_eval or has_partial):
        return EvaluationStatus.FAILED_CLOSED
    if has_eval or has_partial:
        return EvaluationStatus.PARTIAL
    return EvaluationStatus.INSUFFICIENT_EVIDENCE


class TransformerAnomalyEngine:
    """Stateless, deterministic orchestrator for GridPulse anomaly detectors M1–M7."""

    def __init__(
        self,
        detectors: Optional[Sequence[AnomalyDetector]] = None,
        engine_version: str = "4.7.0",
    ) -> None:
        self._detectors: Tuple[AnomalyDetector, ...] = (
            tuple(detectors) if detectors is not None else _default_detectors()
        )
        self.engine_version = engine_version

    def assess(self, input_data: AnomalyDetectionInput) -> AnomalyAssessmentResult:
        """
        Executes all configured detectors against the full ScientificPipelineResult
        and returns an immutable AnomalyAssessmentResult.
        """
        if not isinstance(input_data, AnomalyDetectionInput):
            raise TypeError(
                f"TransformerAnomalyEngine.assess requires an AnomalyDetectionInput instance, "
                f"got {type(input_data).__name__}."
            )

        pipe = input_data.pipeline_result
        cfg = input_data.config
        asset_id = pipe.asset_id

        if asset_id is None:
            issue = ProcessingIssue(
                stage="anomaly",
                severity=IssueSeverity.CRITICAL,
                code="ERR_MISSING_ASSET_ID",
                message="Cannot execute anomaly detection: ScientificPipelineResult has asset_id=None.",
                field_name="asset_id",
                timestamp=None,
            )
            return AnomalyAssessmentResult(
                is_computed=False,
                anomaly_detected=False,
                drift_detected=False,
                confidence=None,
                evaluation_status=EvaluationStatus.FAILED_CLOSED.value,
                config_digest=pipe.config_digest,
                issues=[issue],
                calculation_provenance={
                    "engine_version": self.engine_version,
                    "status": "FAILED_CLOSED_MISSING_ASSET_ID",
                },
            )

        nominal = (
            input_data.nominal_interval_seconds
            if input_data.nominal_interval_seconds is not None
            else pipe.nominal_interval_seconds
        )
        max_gap = resolve_max_gap_seconds(
            cfg.max_gap_seconds,
            cfg.gap_multiplier,
            nominal,
        )
        context = DetectionContext(
            asset_id=asset_id,
            nominal_interval_seconds=nominal,
            max_gap_seconds=max_gap,
            include_suspect_in_monitoring=cfg.include_suspect_in_monitoring,
        )

        all_events: List[AnomalyEvent] = []
        statuses: Dict[str, AnomalyDetectorStatus] = {}
        all_issues: List[ProcessingIssue] = []

        for detector in self._detectors:
            try:
                det_events, det_status, det_issues = detector.evaluate(input_data, context)
                all_events.extend(det_events)
                statuses[detector.detector_id] = det_status
                all_issues.extend(det_issues)
            except Exception as ex:
                all_issues.append(
                    ProcessingIssue(
                        stage="anomaly",
                        severity=IssueSeverity.CRITICAL,
                        code="ERR_DETECTOR_EXECUTION_FAILED",
                        message=(
                            f"Detector '{detector.detector_id}' failed closed with "
                            f"{type(ex).__name__}: {ex}"
                        ),
                        field_name=detector.detector_id,
                        timestamp=None,
                    )
                )
                statuses[detector.detector_id] = AnomalyDetectorStatus(
                    detector_id=detector.detector_id,
                    method_type=detector.method_type,
                    status=EvaluationStatus.FAILED_CLOSED,
                    evaluated_samples=0,
                    excluded_unusable_samples=0,
                    event_count=0,
                    reason=f"Unhandled {type(ex).__name__}: {ex}",
                )

        sorted_events = sort_events_deterministically(all_events)
        dq_events = [
            e for e in sorted_events if e.attribution == AnomalyAttribution.DATA_QUALITY_OBSERVATION
        ]
        qualifying_events = [
            e for e in sorted_events if e.attribution != AnomalyAttribution.DATA_QUALITY_OBSERVATION
        ]
        drift_events = [
            e for e in qualifying_events if e.attribution == AnomalyAttribution.DRIFT_OBSERVATION
        ]

        anomaly_detected = len(qualifying_events) > 0
        drift_detected = len(drift_events) > 0
        anomaly_score = _max_abs_score(qualifying_events)
        drift_score = _max_abs_score(drift_events)
        flagged_dims = sorted({e.channel_name for e in qualifying_events})
        overall_status = _resolve_overall_status(statuses)

        # Deduplicate diagnostic issues raised by detectors while preserving order
        dedup_issues: List[ProcessingIssue] = []
        seen_issues = set()
        for iss in all_issues:
            key = (
                iss.stage,
                iss.severity.value,
                iss.code,
                iss.field_name or "",
                iss.timestamp.isoformat() if iss.timestamp is not None else "",
                iss.message,
            )
            if key not in seen_issues:
                seen_issues.add(key)
                dedup_issues.append(iss)

        return AnomalyAssessmentResult(
            is_computed=overall_status in (EvaluationStatus.EVALUATED, EvaluationStatus.PARTIAL),
            anomaly_detected=anomaly_detected,
            anomaly_score=anomaly_score,
            drift_detected=drift_detected,
            drift_score=drift_score,
            flagged_dimensions=flagged_dims,
            confidence=None,
            asset_id=asset_id,
            evaluation_status=overall_status.value,
            time_window_start=pipe.time_window_start,
            time_window_end=pipe.time_window_end,
            events=sorted_events,
            detector_statuses=statuses,
            data_quality_event_count=len(dq_events),
            qualifying_anomaly_event_count=len(qualifying_events),
            baseline_id=input_data.baseline_spec.baseline_id if input_data.baseline_spec else None,
            config_digest=pipe.config_digest,
            issues=dedup_issues,
            calculation_provenance={
                "engine_version": self.engine_version,
                "detector_order": [d.detector_id for d in self._detectors],
                "threshold_provenance": cfg.threshold_provenance,
                "nominal_interval_seconds": nominal,
                "max_gap_seconds": max_gap,
                "include_suspect_in_monitoring": cfg.include_suspect_in_monitoring,
                "limitations": [
                    "Anomaly outputs are screening observations only, never confirmed equipment fault diagnoses.",
                    "No LLM or autonomous control logic operates inside the scientific engine.",
                ],
            },
        )
