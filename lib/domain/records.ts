/**
 * GridPulse — Provider-Neutral Operational Domain Records (Stage 8I, M8-02)
 *
 * Shared record interfaces independent of any database, authentication, or
 * storage vendor SDK. Re-exported from lib/firebase/repository.ts solely for
 * backward compatibility with earlier Stage 5–7 imports.
 */

import type { UserRole } from '@/lib/permissions/roles';
import type { WorkflowState } from '@/lib/validation/schemas';

export const OPERATIONAL_SCHEMA_VERSION = 'gridpulse.ops.v1';

export type RecommendationPriority = 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'URGENT';
export type DataFreshnessState =
  | 'NO_DATA'
  | 'INSUFFICIENT_EVIDENCE'
  | 'PENDING'
  | 'FAILED'
  | 'SUCCEEDED'
  | 'STALE';

export interface TenantUserRecord {
  uid: string;
  tenantId: string;
  displayName: string;
  email: string;
  role: UserRole;
  active: boolean;
}

export interface AssetSummaryRecord {
  schemaVersion: string;
  tenantId: string;
  assetId: string;
  assetClass: string;
  displayName: string;
  substationId: string | null;
  feederId: string | null;
  ratedPowerKva: number | null;
  assessmentState: DataFreshnessState;
  latestRunId: string | null;
  lastUpdatedUtc: string | null;
  isSynthetic: boolean;
}

export interface StoredScientificRunRecord {
  schemaVersion: string;
  tenantId: string;
  runId: string;
  assetId: string;
  pipelineVersion: string;
  configDigest: string | null;
  executionTimestampUtc: string;
  timeWindowStartUtc: string | null;
  timeWindowEndUtc: string | null;
  stageStatus: Record<string, string>;
  anomalyDetected: boolean | null;
  driftDetected: boolean | null;
  evaluationStatus: string;
  auditArtifactRef: string | null; // null until externally uploaded & verified
  limitations: string[];
  isSynthetic: boolean;
}

export interface RecommendationRecord {
  schemaVersion: string;
  tenantId: string;
  recommendationId: string;
  assetId: string;
  assetClass: string;
  runId: string;
  policyId: string;
  policyDigest: string;
  ruleId: string;
  ruleVersion: string;
  actionType: string;
  priority: RecommendationPriority; // strictly separate from workflowState
  title: string;
  explanation: string;
  quality: string;
  evidence: string;
  sourceEventIds: string[];
  sourceMeasurementRefs: string[];
  limitations: string[];
  missingInformation: string[];
  alternativeExplanations: string[];
  requiresHumanReview: true;
  suggestedReviewRole: string;
  anchorStartTimeUtc: string | null;
  endTimeUtc: string | null;
  createdAtUtc: string;
  updatedAtUtc: string;
  // Mutable workflow state (never mutates scientific fields above!)
  workflowState: WorkflowState;
  workflowVersion: number;
  assigneeUid: string | null;
  actionPlanSummary: string | null;
  resolutionNotes: string | null;
  dismissalReason: string | null;
  isSynthetic: boolean;
}

export interface WorkflowTransitionAuditRecord {
  auditId: string;
  schemaVersion: string;
  tenantId: string;
  recommendationId: string;
  assetId: string;
  actorUid: string;
  actorRole: UserRole;
  previousState: WorkflowState;
  newState: WorkflowState;
  reason: string | null;
  resolutionNotes: string | null;
  actionPlanSummary: string | null;
  assigneeUid: string | null;
  idempotencyKey: string | null;
  timestampUtc: string;
}

export interface OperationalRepository {
  readonly isPersistent: boolean;
  readonly backendName: string;

  getUser(tenantId: string, uid: string): Promise<TenantUserRecord | null>;
  listUsers(tenantId: string): Promise<TenantUserRecord[]>;

  listAssets(tenantId: string): Promise<AssetSummaryRecord[]>;
  getAsset(tenantId: string, assetId: string): Promise<AssetSummaryRecord | null>;
  upsertAsset(record: AssetSummaryRecord): Promise<void>;

  getLatestRun(tenantId: string, assetId: string): Promise<StoredScientificRunRecord | null>;
  upsertRun(record: StoredScientificRunRecord): Promise<void>;

  listRecommendations(
    tenantId: string,
    filter?: { assetId?: string; state?: WorkflowState },
  ): Promise<RecommendationRecord[]>;
  getRecommendation(tenantId: string, recommendationId: string): Promise<RecommendationRecord | null>;
  upsertRecommendation(record: RecommendationRecord): Promise<void>;

  findTransitionByIdempotencyKey(
    tenantId: string,
    recommendationId: string,
    idempotencyKey: string,
  ): Promise<WorkflowTransitionAuditRecord | null>;
  appendTransitionAndUpdateRecommendation(
    expectedVersion: number,
    updated: RecommendationRecord,
    audit: WorkflowTransitionAuditRecord,
  ): Promise<'OK' | 'VERSION_CONFLICT'>;
  listTransitions(tenantId: string, recommendationId: string): Promise<WorkflowTransitionAuditRecord[]>;
}
