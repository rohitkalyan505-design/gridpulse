"""
GridPulse — Asset-Agnostic Deterministic Decision Support Engine (Stage 5.3)
Orchestrates policy validation, fail-closed asset identity guards, and an
injected DecisionRuleAdapter without importing any transformer-specific
contracts or engineering formulas (Decision J5).

Architectural Guarantees:
- Zero external I/O, zero LLM calls, zero wall-clock timestamps.
- Explicit DecisionPolicyConfig required (no silent defaults — Decision J3).
- Upstream pipeline failures NEVER become successful decision recommendations.
- Preserves legacy AssetDecisionResult untouched (Decision J2).
"""

from typing import Dict, List, Optional

from scientific.contracts.enums import EvaluationStatus, IssueSeverity
from scientific.contracts.issues import ERR_ASSET_ID_MISMATCH, ProcessingIssue
from scientific.decisions.adapters.base import (
    DecisionContext,
    DecisionRuleAdapter,
    sort_recommendations_deterministically,
)
from scientific.decisions.contracts import (
    DecisionAssessmentInput,
    DecisionAssessmentResult,
    DecisionPolicyConfig,
    DecisionRuleStatus,
)


def _resolve_overall_decision_status(
    rule_statuses: Dict[str, DecisionRuleStatus],
    has_insufficient_reasons: bool,
    upstream_failed: bool,
) -> EvaluationStatus:
    if upstream_failed:
        return EvaluationStatus.FAILED_CLOSED
    active = [s for s in rule_statuses.values() if s.status != EvaluationStatus.SKIPPED_DISABLED]
    if not active:
        return EvaluationStatus.SKIPPED_DISABLED
    if any(s.status == EvaluationStatus.FAILED_CLOSED for s in active):
        if any(s.status == EvaluationStatus.EVALUATED for s in active):
            return EvaluationStatus.PARTIAL
        return EvaluationStatus.FAILED_CLOSED
    if has_insufficient_reasons or any(s.status == EvaluationStatus.INSUFFICIENT_EVIDENCE for s in active):
        if any(s.emitted_recommendations > 0 for s in active):
            return EvaluationStatus.PARTIAL
        return EvaluationStatus.INSUFFICIENT_EVIDENCE
    return EvaluationStatus.EVALUATED


class DecisionSupportEngine:
    """Stateless, deterministic, asset-agnostic orchestrator for Stage 5 decision support."""

    def __init__(
        self,
        adapter: DecisionRuleAdapter,
        engine_version: str = "5.3.0",
    ) -> None:
        if not isinstance(adapter, DecisionRuleAdapter):
            raise TypeError(
                f"adapter must be a DecisionRuleAdapter instance, got {type(adapter).__name__}."
            )
        self._adapter = adapter
        self.engine_version = engine_version

    def assess(self, input_data: DecisionAssessmentInput) -> DecisionAssessmentResult:
        if not isinstance(input_data, DecisionAssessmentInput):
            raise TypeError(
                f"DecisionSupportEngine.assess requires DecisionAssessmentInput, "
                f"got {type(input_data).__name__}."
            )
        pipe = input_data.pipeline_result
        policy: DecisionPolicyConfig = input_data.policy
        policy_digest = policy.compute_policy_digest()
        exec_ts = pipe.provenance.execution_timestamp  # authoritative strict UTC
        asset_id = pipe.asset_id

        # L-01: Reject future inspection/maintenance timestamps relative to execution_timestamp
        if input_data.operational_context is not None:
            ctx_dates = (
                ("last_inspection_utc", input_data.operational_context.last_inspection_utc),
                ("last_maintenance_utc", input_data.operational_context.last_maintenance_utc),
            )
            for fname, dt_val in ctx_dates:
                if dt_val is not None and dt_val > exec_ts:
                    issue = ProcessingIssue(
                        stage="decision_support",
                        severity=IssueSeverity.CRITICAL,
                        code="ERR_FUTURE_OPERATIONAL_CONTEXT_DATE",
                        message=(
                            f"OperationalContext.{fname} ({dt_val.isoformat()}) cannot be later than "
                            f"authoritative execution_timestamp ({exec_ts.isoformat()})."
                        ),
                        field_name=f"operational_context.{fname}",
                        timestamp=dt_val,
                    )
                    return DecisionAssessmentResult(
                        is_computed=False,
                        asset_id=asset_id,
                        asset_class=self._adapter.asset_class,
                        evaluation_status=EvaluationStatus.FAILED_CLOSED,
                        run_id=pipe.run_id,
                        config_digest=pipe.config_digest,
                        policy_id=policy.policy_id,
                        policy_version=policy.policy_version,
                        policy_digest=policy_digest,
                        execution_timestamp=exec_ts,
                        time_window_start=pipe.time_window_start,
                        time_window_end=pipe.time_window_end,
                        insufficient_evidence_reasons=(issue.message,),
                        issues=(issue,),
                        tenant_id=input_data.tenant_id,
                        calculation_provenance={
                            "engine_version": self.engine_version,
                            "adapter_class": type(self._adapter).__name__,
                            "adapter_version": self._adapter.adapter_version,
                            "policy_provenance": policy.policy_provenance,
                        },
                    )

        if asset_id is None:
            issue = ProcessingIssue(
                stage="decision_support",
                severity=IssueSeverity.CRITICAL,
                code="ERR_MISSING_ASSET_ID",
                message="Cannot execute decision support: ScientificPipelineResult has asset_id=None.",
                field_name="asset_id",
                timestamp=None,
            )
            return DecisionAssessmentResult(
                is_computed=False,
                asset_id=None,
                asset_class=self._adapter.asset_class,
                evaluation_status=EvaluationStatus.FAILED_CLOSED,
                run_id=pipe.run_id,
                config_digest=pipe.config_digest,
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                policy_digest=policy_digest,
                execution_timestamp=exec_ts,
                insufficient_evidence_reasons=("Pipeline result has asset_id=None.",),
                issues=(issue,),
                tenant_id=input_data.tenant_id,
                calculation_provenance={
                    "engine_version": self.engine_version,
                    "adapter_class": type(self._adapter).__name__,
                    "adapter_version": self._adapter.adapter_version,
                    "policy_provenance": policy.policy_provenance,
                },
            )

        # Fail closed if upstream ingestion/validation failed completely
        if pipe.stage_status.get("ingestion") == "FAILED_CLOSED" or pipe.stage_status.get("validation") == "FAILED_CLOSED":
            issue = ProcessingIssue(
                stage="decision_support",
                severity=IssueSeverity.CRITICAL,
                code="ERR_UPSTREAM_PIPELINE_FAILED",
                message="Cannot generate operational recommendations from a failed-closed scientific pipeline run.",
                field_name="stage_status",
                timestamp=None,
            )
            return DecisionAssessmentResult(
                is_computed=False,
                asset_id=asset_id,
                asset_class=self._adapter.asset_class,
                evaluation_status=EvaluationStatus.FAILED_CLOSED,
                run_id=pipe.run_id,
                config_digest=pipe.config_digest,
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                policy_digest=policy_digest,
                execution_timestamp=exec_ts,
                time_window_start=pipe.time_window_start,
                time_window_end=pipe.time_window_end,
                insufficient_evidence_reasons=("Upstream scientific pipeline failed closed.",),
                issues=(issue,),
                tenant_id=input_data.tenant_id,
                calculation_provenance={
                    "engine_version": self.engine_version,
                    "adapter_class": type(self._adapter).__name__,
                    "adapter_version": self._adapter.adapter_version,
                    "policy_provenance": policy.policy_provenance,
                },
            )

        spec_issue = self._adapter.validate_asset_spec(input_data.asset_spec, asset_id)
        if spec_issue is not None:
            return DecisionAssessmentResult(
                is_computed=False,
                asset_id=asset_id,
                asset_class=self._adapter.asset_class,
                evaluation_status=EvaluationStatus.FAILED_CLOSED,
                run_id=pipe.run_id,
                config_digest=pipe.config_digest,
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                policy_digest=policy_digest,
                execution_timestamp=exec_ts,
                time_window_start=pipe.time_window_start,
                time_window_end=pipe.time_window_end,
                insufficient_evidence_reasons=(spec_issue.message,),
                issues=(spec_issue,),
                tenant_id=input_data.tenant_id,
                calculation_provenance={
                    "engine_version": self.engine_version,
                    "adapter_class": type(self._adapter).__name__,
                    "adapter_version": self._adapter.adapter_version,
                    "policy_provenance": policy.policy_provenance,
                    "error_code": ERR_ASSET_ID_MISMATCH if spec_issue.code == ERR_ASSET_ID_MISMATCH else spec_issue.code,
                },
            )

        context = DecisionContext(
            asset_id=asset_id,
            run_id=pipe.run_id,
            policy_digest=policy_digest,
            execution_timestamp=exec_ts,
            is_synthetic=bool(
                policy.is_synthetic_preset
                or (input_data.operational_context is not None and input_data.operational_context.is_synthetic)
            ),
        )

        try:
            recs, rule_statuses, insuff_reasons, issues = self._adapter.evaluate(input_data, context)
        except Exception as ex:
            err_issue = ProcessingIssue(
                stage="decision_support",
                severity=IssueSeverity.CRITICAL,
                code="ERR_DECISION_ADAPTER_FAILED",
                message=f"Decision adapter '{type(self._adapter).__name__}' failed closed: {type(ex).__name__}: {ex}",
                field_name=type(self._adapter).__name__,
                timestamp=None,
            )
            return DecisionAssessmentResult(
                is_computed=False,
                asset_id=asset_id,
                asset_class=self._adapter.asset_class,
                evaluation_status=EvaluationStatus.FAILED_CLOSED,
                run_id=pipe.run_id,
                config_digest=pipe.config_digest,
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                policy_digest=policy_digest,
                execution_timestamp=exec_ts,
                time_window_start=pipe.time_window_start,
                time_window_end=pipe.time_window_end,
                insufficient_evidence_reasons=(err_issue.message,),
                issues=(err_issue,),
                tenant_id=input_data.tenant_id,
                calculation_provenance={
                    "engine_version": self.engine_version,
                    "adapter_class": type(self._adapter).__name__,
                    "adapter_version": self._adapter.adapter_version,
                },
            )

        sorted_recs = sort_recommendations_deterministically(recs)
        overall_status = _resolve_overall_decision_status(
            rule_statuses=rule_statuses,
            has_insufficient_reasons=bool(insuff_reasons),
            upstream_failed=False,
        )
        is_computed = overall_status in (
            EvaluationStatus.EVALUATED,
            EvaluationStatus.PARTIAL,
            EvaluationStatus.INSUFFICIENT_EVIDENCE,
        )

        return DecisionAssessmentResult(
            is_computed=is_computed,
            asset_id=asset_id,
            asset_class=self._adapter.asset_class,
            evaluation_status=overall_status,
            run_id=pipe.run_id,
            config_digest=pipe.config_digest,
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            policy_digest=policy_digest,
            execution_timestamp=exec_ts,
            time_window_start=pipe.time_window_start,
            time_window_end=pipe.time_window_end,
            recommendations=sorted_recs,
            rule_statuses=rule_statuses,
            insufficient_evidence_reasons=tuple(insuff_reasons),
            issues=tuple(issues),
            tenant_id=input_data.tenant_id,
            calculation_provenance={
                "engine_version": self.engine_version,
                "adapter_class": type(self._adapter).__name__,
                "adapter_version": self._adapter.adapter_version,
                "policy_provenance": policy.policy_provenance,
                "policy_is_verified": policy.is_verified,
                "policy_is_synthetic_preset": policy.is_synthetic_preset,
                "operational_context_supplied": input_data.operational_context is not None,
                "limitations": [
                    "Recommendations are human-review decision support only; never autonomous electrical control.",
                    "Anomalies do not establish confirmed physical equipment faults.",
                    "No failure probability, health index, or remaining useful life is computed.",
                ],
            },
        )
