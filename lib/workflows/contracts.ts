/**
 * GridPulse — Provider-Neutral Operational Workflow Contracts (Stage 6.4)
 *
 * Covers:
 * - Asset lifecycle states
 * - Telemetry review & validation states
 * - Anomaly review & acknowledgement states (with evidence-gated confirmation)
 * - Inspection & engineering review states
 * - Immutable audit-event contract
 *
 * Independent of any future database, auth provider, or storage backend.
 * Existing recommendation review workflow stays in services/alerts/workflow.ts.
 */

import type { UserRole } from '@/lib/permissions/roles';

export const WORKFLOW_AUDIT_SCHEMA_VERSION = 'gridpulse.workflow.audit.v1';

export type AssetLifecycleState =
  | 'ONBOARDING'
  | 'ACTIVE'
  | 'MAINTENANCE_HOLD'
  | 'DECOMMISSIONED';

export type TelemetryReviewState =
  | 'RECEIVED'
  | 'VALIDATING'
  | 'VALIDATED'
  | 'QUARANTINED'
  | 'REJECTED';

export type AnomalyReviewState =
  | 'NEW'
  | 'ACKNOWLEDGED'
  | 'UNDER_INVESTIGATION'
  | 'CONFIRMED_BY_ENGINEER'
  | 'FALSE_POSITIVE'
  | 'DISMISSED';

export type InspectionWorkflowState =
  | 'NOT_REQUESTED'
  | 'REQUESTED'
  | 'SCHEDULED'
  | 'COMPLETED'
  | 'CANCELLED';

export type WorkflowDomain =
  | 'asset_lifecycle'
  | 'telemetry_review'
  | 'anomaly_review'
  | 'inspection_review'
  | 'recommendation_review';

export interface OperationalAuditEvent {
  auditId: string;
  schemaVersion: string;
  tenantId: string;
  domain: WorkflowDomain;
  entityId: string;
  actorUid: string;
  actorRole: UserRole;
  previousState: string;
  newState: string;
  reason: string | null;
  notes: string | null;
  evidenceRefs: string[];
  idempotencyKey: string | null;
  timestampUtc: string;
}

export interface WorkflowPersistenceUnavailable {
  ok: false;
  error_code: 'PERSISTENCE_NOT_CONFIGURED';
  message: string;
  deferredTo: 'Stage 7';
}

export const ASSET_LIFECYCLE_TRANSITIONS: Record<
  AssetLifecycleState,
  readonly AssetLifecycleState[]
> = {
  ONBOARDING: ['ACTIVE', 'DECOMMISSIONED'],
  ACTIVE: ['MAINTENANCE_HOLD', 'DECOMMISSIONED'],
  MAINTENANCE_HOLD: ['ACTIVE', 'DECOMMISSIONED'],
  DECOMMISSIONED: [],
};

export const TELEMETRY_REVIEW_TRANSITIONS: Record<
  TelemetryReviewState,
  readonly TelemetryReviewState[]
> = {
  RECEIVED: ['VALIDATING', 'REJECTED'],
  VALIDATING: ['VALIDATED', 'QUARANTINED', 'REJECTED'],
  QUARANTINED: ['VALIDATED', 'REJECTED'],
  VALIDATED: [],
  REJECTED: [],
};

export const ANOMALY_REVIEW_TRANSITIONS: Record<
  AnomalyReviewState,
  readonly AnomalyReviewState[]
> = {
  NEW: ['ACKNOWLEDGED', 'UNDER_INVESTIGATION', 'DISMISSED'],
  ACKNOWLEDGED: ['UNDER_INVESTIGATION', 'FALSE_POSITIVE', 'DISMISSED'],
  UNDER_INVESTIGATION: ['CONFIRMED_BY_ENGINEER', 'FALSE_POSITIVE', 'DISMISSED'],
  CONFIRMED_BY_ENGINEER: [],
  FALSE_POSITIVE: [],
  DISMISSED: [],
};

export const INSPECTION_WORKFLOW_TRANSITIONS: Record<
  InspectionWorkflowState,
  readonly InspectionWorkflowState[]
> = {
  NOT_REQUESTED: ['REQUESTED'],
  REQUESTED: ['SCHEDULED', 'CANCELLED'],
  SCHEDULED: ['COMPLETED', 'CANCELLED'],
  COMPLETED: [],
  CANCELLED: [],
};
