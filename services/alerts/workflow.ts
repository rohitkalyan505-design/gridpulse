/**
 * GridPulse — Controlled Recommendation Operational Workflow (Stage 5.6)
 *
 * Enforces every lifecycle safety invariant:
 * - Explicit state machine: OPEN -> ACKNOWLEDGED -> UNDER_REVIEW -> ACTION_PLANNED -> RESOLVED / DISMISSED.
 * - Recommendations never auto-close themselves.
 * - Scientific recommendation fields (priority, evidence, quality, source events,
 *   rule/policy lineage, explanation, limitations) are strictly IMMUTABLE.
 * - Dismissal requires a non-empty reason.
 * - Resolution requires an authorized human actor and documented resolutionNotes.
 * - Assignment requires an existing active user belonging to the SAME tenant.
 * - Enforces RBAC, strict tenant isolation, optimistic concurrency (expectedVersion),
 *   and duplicate-request idempotency.
 */

import crypto from 'node:crypto';
import { HttpError } from '@/lib/api/errors';
import {
  OPERATIONAL_SCHEMA_VERSION,
  type OperationalRepository,
  type RecommendationRecord,
  type WorkflowTransitionAuditRecord,
} from '@/lib/firebase/repository';
import {
  requirePermission,
  requireTenantAccess,
  type Permission,
  type VerifiedActor,
} from '@/lib/permissions/roles';
import type { TransitionRequest, WorkflowState } from '@/lib/validation/schemas';
import { ALLOWED_WORKFLOW_TRANSITIONS } from '@/lib/validation/workflow-transitions';

export const ALLOWED_TRANSITIONS: Record<WorkflowState, ReadonlySet<WorkflowState>> = {
  OPEN: new Set<WorkflowState>(ALLOWED_WORKFLOW_TRANSITIONS.OPEN),
  ACKNOWLEDGED: new Set<WorkflowState>(ALLOWED_WORKFLOW_TRANSITIONS.ACKNOWLEDGED),
  UNDER_REVIEW: new Set<WorkflowState>(ALLOWED_WORKFLOW_TRANSITIONS.UNDER_REVIEW),
  ACTION_PLANNED: new Set<WorkflowState>(ALLOWED_WORKFLOW_TRANSITIONS.ACTION_PLANNED),
  RESOLVED: new Set<WorkflowState>(ALLOWED_WORKFLOW_TRANSITIONS.RESOLVED),
  DISMISSED: new Set<WorkflowState>(ALLOWED_WORKFLOW_TRANSITIONS.DISMISSED),
};

const STATE_PERMISSION: Record<WorkflowState, Permission> = {
  OPEN: 'recommendation:read',
  ACKNOWLEDGED: 'recommendation:acknowledge',
  UNDER_REVIEW: 'recommendation:review',
  ACTION_PLANNED: 'recommendation:plan',
  RESOLVED: 'recommendation:resolve',
  DISMISSED: 'recommendation:dismiss',
};

export interface TransitionResult {
  recommendation: RecommendationRecord;
  audit: WorkflowTransitionAuditRecord;
  idempotentReplay: boolean;
}

export async function transitionRecommendationState(params: {
  repo: OperationalRepository;
  actor: VerifiedActor;
  tenantId: string;
  recommendationId: string;
  request: TransitionRequest;
  nowUtc?: string;
}): Promise<TransitionResult> {
  const { repo, actor, tenantId, recommendationId, request } = params;
  const nowUtc = params.nowUtc ?? new Date().toISOString();

  // 1. Strict tenant isolation & RBAC before reading or mutating
  requireTenantAccess(actor, tenantId);
  requirePermission(actor, STATE_PERMISSION[request.targetState]);
  if (request.assigneeUid !== null) {
    requirePermission(actor, 'recommendation:assign');
  }

  // 2. Idempotency check (safe duplicate-request replay within tenant scope)
  if (request.idempotencyKey) {
    const existingAudit = await repo.findTransitionByIdempotencyKey(
      tenantId,
      recommendationId,
      request.idempotencyKey,
    );
    if (existingAudit) {
      const current = await repo.getRecommendation(tenantId, recommendationId);
      if (!current) {
        throw new HttpError(404, 'NOT_FOUND', 'Recommendation not found.');
      }
      return {
        recommendation: current,
        audit: existingAudit,
        idempotentReplay: true,
      };
    }
  }

  const current = await repo.getRecommendation(tenantId, recommendationId);
  if (!current) {
    throw new HttpError(404, 'NOT_FOUND', 'Recommendation not found for this tenant.');
  }

  // 3. Optimistic concurrency check
  if (current.workflowVersion !== request.expectedVersion) {
    throw new HttpError(
      409,
      'VERSION_CONFLICT',
      `Recommendation version mismatch (expected ${request.expectedVersion}, current ${current.workflowVersion}).`,
    );
  }

  // 4. Allowed transition guard (no skipping directly from OPEN -> RESOLVED, no reopening terminals)
  const allowed = ALLOWED_TRANSITIONS[current.workflowState];
  if (!allowed.has(request.targetState)) {
    throw new HttpError(
      409,
      'INVALID_TRANSITION',
      `Transition from '${current.workflowState}' to '${request.targetState}' is not permitted.`,
    );
  }

  // 5. Mandatory human-accountability fields
  if (request.targetState === 'DISMISSED' && !request.reason) {
    throw new HttpError(400, 'REASON_REQUIRED', 'Dismissing a recommendation requires a documented reason.');
  }
  if (request.targetState === 'RESOLVED' && !request.resolutionNotes) {
    throw new HttpError(
      400,
      'RESOLUTION_NOTES_REQUIRED',
      'Resolving a recommendation requires documented resolution notes.',
    );
  }
  if (request.targetState === 'ACTION_PLANNED' && !request.actionPlanSummary) {
    throw new HttpError(
      400,
      'ACTION_PLAN_REQUIRED',
      'Moving to ACTION_PLANNED requires an action plan summary.',
    );
  }

  // 6. Validate assignee belongs to the SAME tenant and is active
  let nextAssignee = current.assigneeUid;
  if (request.assigneeUid !== null) {
    const assignee = await repo.getUser(tenantId, request.assigneeUid);
    if (!assignee || !assignee.active) {
      throw new HttpError(
        400,
        'INVALID_ASSIGNEE',
        'Assignee must be an active authorized user within the same tenant.',
      );
    }
    nextAssignee = assignee.uid;
  }

  // 7. Build immutable-scientific update (ONLY workflow fields change!)
  const updated: RecommendationRecord = {
    ...current,
    workflowState: request.targetState,
    workflowVersion: current.workflowVersion + 1,
    updatedAtUtc: nowUtc,
    assigneeUid: nextAssignee,
    actionPlanSummary: request.actionPlanSummary ?? current.actionPlanSummary,
    resolutionNotes: request.resolutionNotes ?? current.resolutionNotes,
    dismissalReason:
      request.targetState === 'DISMISSED' ? request.reason : current.dismissalReason,
  };

  const audit: WorkflowTransitionAuditRecord = {
    auditId: `aud-${crypto.randomUUID()}`,
    schemaVersion: OPERATIONAL_SCHEMA_VERSION,
    tenantId,
    recommendationId,
    assetId: current.assetId,
    actorUid: actor.uid,
    actorRole: actor.role,
    previousState: current.workflowState,
    newState: request.targetState,
    reason: request.reason,
    resolutionNotes: request.resolutionNotes,
    actionPlanSummary: request.actionPlanSummary,
    assigneeUid: nextAssignee,
    idempotencyKey: request.idempotencyKey,
    timestampUtc: nowUtc,
  };

  const outcome = await repo.appendTransitionAndUpdateRecommendation(
    request.expectedVersion,
    updated,
    audit,
  );
  if (outcome === 'VERSION_CONFLICT') {
    throw new HttpError(
      409,
      'VERSION_CONFLICT',
      'Concurrent modification detected; reload recommendation before retrying.',
    );
  }

  return { recommendation: updated, audit, idempotentReplay: false };
}
