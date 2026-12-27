/**
 * GridPulse — Provider-Neutral Operational Workflow Transition Engine (Stage 6.4)
 *
 * Pure deterministic validators returning an immutable OperationalAuditEvent.
 * No fake persistent storage, no localStorage, no silent privilege upgrades.
 * Callers must persist returned state + audit atomically inside a real repository
 * once the founder selects the Stage 7 database provider.
 */

import crypto from 'node:crypto';
import { HttpError } from '@/lib/api/errors';
import {
  requirePermission,
  requireTenantAccess,
  type VerifiedActor,
} from '@/lib/permissions/roles';
import { requireStrictUtcIso, ValidationError } from '@/lib/validation/schemas';
import {
  ANOMALY_REVIEW_TRANSITIONS,
  ASSET_LIFECYCLE_TRANSITIONS,
  INSPECTION_WORKFLOW_TRANSITIONS,
  TELEMETRY_REVIEW_TRANSITIONS,
  WORKFLOW_AUDIT_SCHEMA_VERSION,
  type AnomalyReviewState,
  type AssetLifecycleState,
  type InspectionWorkflowState,
  type OperationalAuditEvent,
  type TelemetryReviewState,
  type WorkflowDomain,
  type WorkflowPersistenceUnavailable,
} from '@/lib/workflows/contracts';

export interface GenericTransitionInput<S extends string> {
  actor: VerifiedActor;
  tenantId: string;
  entityId: string;
  currentState: S;
  targetState: S;
  reason?: string | null;
  notes?: string | null;
  evidenceRefs?: readonly string[];
  idempotencyKey?: string | null;
  nowUtc?: string;
}

export interface GenericTransitionResult<S extends string> {
  previousState: S;
  newState: S;
  audit: OperationalAuditEvent;
}

function cleanText(val: string | null | undefined, maxLen = 4000): string | null {
  if (val === null || val === undefined) return null;
  if (typeof val !== 'string') throw new ValidationError('Text field must be a string or null.');
  const trimmed = val.trim();
  if (!trimmed) return null;
  if (trimmed.length > maxLen) {
    throw new ValidationError(`Text field exceeds max length (${maxLen}).`);
  }
  return trimmed;
}

function cleanEvidenceRefs(refs: readonly string[] | undefined): string[] {
  if (!refs) return [];
  if (!Array.isArray(refs)) throw new ValidationError('evidenceRefs must be an array of strings.');
  const out: string[] = [];
  for (const r of refs) {
    if (typeof r !== 'string' || !r.trim()) {
      throw new ValidationError('Every evidence reference must be a non-empty string.');
    }
    const trimmed = r.trim();
    if (trimmed.length > 256) {
      throw new ValidationError('Evidence reference exceeds max length (256).');
    }
    if (!out.includes(trimmed)) out.push(trimmed);
  }
  return out;
}

function buildAudit<S extends string>(
  domain: WorkflowDomain,
  input: GenericTransitionInput<S>,
  reason: string | null,
  notes: string | null,
  evidenceRefs: string[],
): OperationalAuditEvent {
  if (!input.entityId || !input.entityId.trim()) {
    throw new ValidationError('entityId must be a non-empty string.');
  }
  const timestampUtc = input.nowUtc
    ? requireStrictUtcIso(input.nowUtc, 'nowUtc')
    : new Date().toISOString();
  return {
    auditId: `waud-${crypto.randomUUID()}`,
    schemaVersion: WORKFLOW_AUDIT_SCHEMA_VERSION,
    tenantId: input.tenantId,
    domain,
    entityId: input.entityId.trim(),
    actorUid: input.actor.uid,
    actorRole: input.actor.role,
    previousState: input.currentState,
    newState: input.targetState,
    reason,
    notes,
    evidenceRefs,
    idempotencyKey: cleanText(input.idempotencyKey, 128),
    timestampUtc,
  };
}

export function transitionAssetLifecycle(
  input: GenericTransitionInput<AssetLifecycleState>,
): GenericTransitionResult<AssetLifecycleState> {
  requireTenantAccess(input.actor, input.tenantId);
  requirePermission(input.actor, 'asset:write');

  const allowed = ASSET_LIFECYCLE_TRANSITIONS[input.currentState];
  if (!allowed || !allowed.includes(input.targetState)) {
    throw new HttpError(
      409,
      'INVALID_TRANSITION',
      `Asset lifecycle transition '${input.currentState}' -> '${input.targetState}' is not permitted.`,
    );
  }
  const reason = cleanText(input.reason, 2000);
  if (
    (input.targetState === 'MAINTENANCE_HOLD' || input.targetState === 'DECOMMISSIONED') &&
    !reason
  ) {
    throw new HttpError(
      400,
      'REASON_REQUIRED',
      `Transitioning an asset to '${input.targetState}' requires a documented reason.`,
    );
  }
  return {
    previousState: input.currentState,
    newState: input.targetState,
    audit: buildAudit(
      'asset_lifecycle',
      input,
      reason,
      cleanText(input.notes),
      cleanEvidenceRefs(input.evidenceRefs),
    ),
  };
}

export function transitionTelemetryReview(
  input: GenericTransitionInput<TelemetryReviewState>,
): GenericTransitionResult<TelemetryReviewState> {
  requireTenantAccess(input.actor, input.tenantId);
  requirePermission(input.actor, 'pipeline:run');

  const allowed = TELEMETRY_REVIEW_TRANSITIONS[input.currentState];
  if (!allowed || !allowed.includes(input.targetState)) {
    throw new HttpError(
      409,
      'INVALID_TRANSITION',
      `Telemetry review transition '${input.currentState}' -> '${input.targetState}' is not permitted.`,
    );
  }
  const reason = cleanText(input.reason, 2000);
  const notes = cleanText(input.notes);
  const evidenceRefs = cleanEvidenceRefs(input.evidenceRefs);

  if ((input.targetState === 'QUARANTINED' || input.targetState === 'REJECTED') && !reason) {
    throw new HttpError(
      400,
      'REASON_REQUIRED',
      `Marking telemetry '${input.targetState}' requires a documented reason.`,
    );
  }
  if (input.currentState === 'QUARANTINED' && input.targetState === 'VALIDATED' && !notes) {
    throw new HttpError(
      400,
      'REVIEW_NOTES_REQUIRED',
      'Promoting QUARANTINED telemetry to VALIDATED requires documented engineer review notes.',
    );
  }
  return {
    previousState: input.currentState,
    newState: input.targetState,
    audit: buildAudit('telemetry_review', input, reason, notes, evidenceRefs),
  };
}

export function transitionAnomalyReview(
  input: GenericTransitionInput<AnomalyReviewState>,
): GenericTransitionResult<AnomalyReviewState> {
  requireTenantAccess(input.actor, input.tenantId);

  const allowed = ANOMALY_REVIEW_TRANSITIONS[input.currentState];
  if (!allowed || !allowed.includes(input.targetState)) {
    throw new HttpError(
      409,
      'INVALID_TRANSITION',
      `Anomaly review transition '${input.currentState}' -> '${input.targetState}' is not permitted.`,
    );
  }

  const reason = cleanText(input.reason, 2000);
  const notes = cleanText(input.notes);
  const evidenceRefs = cleanEvidenceRefs(input.evidenceRefs);

  if (input.targetState === 'ACKNOWLEDGED') {
    requirePermission(input.actor, 'recommendation:acknowledge');
  } else if (input.targetState === 'UNDER_INVESTIGATION') {
    requirePermission(input.actor, 'recommendation:review');
  } else if (input.targetState === 'CONFIRMED_BY_ENGINEER') {
    requirePermission(input.actor, 'recommendation:resolve');
    // Mandatory evidence + review note gate: never allow unverified confirmation.
    if (evidenceRefs.length === 0) {
      throw new HttpError(
        400,
        'EVIDENCE_REQUIRED',
        'Confirming an anomaly as CONFIRMED_BY_ENGINEER requires at least one evidence reference.',
      );
    }
    if (!notes) {
      throw new HttpError(
        400,
        'REVIEW_NOTES_REQUIRED',
        'Confirming an anomaly as CONFIRMED_BY_ENGINEER requires documented engineering review notes.',
      );
    }
  } else if (input.targetState === 'FALSE_POSITIVE' || input.targetState === 'DISMISSED') {
    requirePermission(input.actor, 'recommendation:dismiss');
    if (!reason) {
      throw new HttpError(
        400,
        'REASON_REQUIRED',
        `Marking an anomaly '${input.targetState}' requires a documented reason.`,
      );
    }
  }

  return {
    previousState: input.currentState,
    newState: input.targetState,
    audit: buildAudit('anomaly_review', input, reason, notes, evidenceRefs),
  };
}

export function transitionInspectionWorkflow(
  input: GenericTransitionInput<InspectionWorkflowState>,
): GenericTransitionResult<InspectionWorkflowState> {
  requireTenantAccess(input.actor, input.tenantId);

  const allowed = INSPECTION_WORKFLOW_TRANSITIONS[input.currentState];
  if (!allowed || !allowed.includes(input.targetState)) {
    throw new HttpError(
      409,
      'INVALID_TRANSITION',
      `Inspection workflow transition '${input.currentState}' -> '${input.targetState}' is not permitted.`,
    );
  }
  const reason = cleanText(input.reason, 2000);
  const notes = cleanText(input.notes);
  const evidenceRefs = cleanEvidenceRefs(input.evidenceRefs);

  if (input.targetState === 'REQUESTED' || input.targetState === 'SCHEDULED') {
    requirePermission(input.actor, 'recommendation:plan');
  } else if (input.targetState === 'COMPLETED') {
    requirePermission(input.actor, 'recommendation:resolve');
    if (!notes || evidenceRefs.length === 0) {
      throw new HttpError(
        400,
        'COMPLETION_EVIDENCE_REQUIRED',
        'Completing an inspection requires documented notes and at least one evidence reference.',
      );
    }
  } else if (input.targetState === 'CANCELLED') {
    requirePermission(input.actor, 'recommendation:dismiss');
    if (!reason) {
      throw new HttpError(
        400,
        'REASON_REQUIRED',
        'Cancelling an inspection requires a documented reason.',
      );
    }
  }

  return {
    previousState: input.currentState,
    newState: input.targetState,
    audit: buildAudit('inspection_review', input, reason, notes, evidenceRefs),
  };
}

export function persistenceUnavailableResponse(capability: string): WorkflowPersistenceUnavailable {
  return {
    ok: false,
    error_code: 'PERSISTENCE_NOT_CONFIGURED',
    message: `${capability} requires a persistent database provider, which is deferred pending founder selection (Stage 7).`,
    deferredTo: 'Stage 7',
  };
}
