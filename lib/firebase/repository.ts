/**
 * GridPulse — Operational Persistence Contracts (Firestore-Aligned)
 * Stage 5.5 Operational Backend Foundation
 *
 * Defines strict tenant-scoped repository interfaces matching Firestore collections
 * (tenants, assets, scientificRuns, recommendations, workflowTransitions, auditLogs).
 *
 * Includes InMemoryOperationalRepository strictly for isolated testing and local
 * non-production execution — never presented as live Firestore persistence.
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

/**
 * Isolated in-memory OperationalRepository strictly for automated tests and
 * local non-production sandboxes. Every operation enforces tenantId scoping.
 */
export class InMemoryOperationalRepository implements OperationalRepository {
  readonly isPersistent = false;
  readonly backendName = 'in_memory_non_persistent';

  private readonly users = new Map<string, TenantUserRecord>();
  private readonly assets = new Map<string, AssetSummaryRecord>();
  private readonly runs = new Map<string, StoredScientificRunRecord>();
  private readonly recommendations = new Map<string, RecommendationRecord>();
  private readonly audits: WorkflowTransitionAuditRecord[] = [];

  private static key(tenantId: string, id: string): string {
    return `${tenantId}::${id}`;
  }

  seedUser(user: TenantUserRecord): void {
    this.users.set(InMemoryOperationalRepository.key(user.tenantId, user.uid), { ...user });
  }

  async getUser(tenantId: string, uid: string): Promise<TenantUserRecord | null> {
    const rec = this.users.get(InMemoryOperationalRepository.key(tenantId, uid));
    return rec ? { ...rec } : null;
  }

  async listUsers(tenantId: string): Promise<TenantUserRecord[]> {
    return [...this.users.values()]
      .filter((u) => u.tenantId === tenantId)
      .map((u) => ({ ...u }));
  }

  async listAssets(tenantId: string): Promise<AssetSummaryRecord[]> {
    return [...this.assets.values()]
      .filter((a) => a.tenantId === tenantId)
      .sort((a, b) => a.assetId.localeCompare(b.assetId))
      .map((a) => ({ ...a }));
  }

  async getAsset(tenantId: string, assetId: string): Promise<AssetSummaryRecord | null> {
    const rec = this.assets.get(InMemoryOperationalRepository.key(tenantId, assetId));
    return rec ? { ...rec } : null;
  }

  async upsertAsset(record: AssetSummaryRecord): Promise<void> {
    this.assets.set(InMemoryOperationalRepository.key(record.tenantId, record.assetId), {
      ...record,
    });
  }

  async getLatestRun(tenantId: string, assetId: string): Promise<StoredScientificRunRecord | null> {
    const matching = [...this.runs.values()]
      .filter((r) => r.tenantId === tenantId && r.assetId === assetId)
      .sort((a, b) => b.executionTimestampUtc.localeCompare(a.executionTimestampUtc));
    return matching[0] ? { ...matching[0] } : null;
  }

  async upsertRun(record: StoredScientificRunRecord): Promise<void> {
    this.runs.set(InMemoryOperationalRepository.key(record.tenantId, record.runId), {
      ...record,
      stageStatus: { ...record.stageStatus },
      limitations: [...record.limitations],
    });
  }

  async listRecommendations(
    tenantId: string,
    filter?: { assetId?: string; state?: WorkflowState },
  ): Promise<RecommendationRecord[]> {
    const prioRank: Record<RecommendationPriority, number> = {
      URGENT: 4,
      HIGH: 3,
      MEDIUM: 2,
      LOW: 1,
      INFO: 0,
    };
    return [...this.recommendations.values()]
      .filter((r) => r.tenantId === tenantId)
      .filter((r) => (filter?.assetId ? r.assetId === filter.assetId : true))
      .filter((r) => (filter?.state ? r.workflowState === filter.state : true))
      .sort((a, b) => {
        const pd = prioRank[b.priority] - prioRank[a.priority];
        if (pd !== 0) return pd;
        return a.recommendationId.localeCompare(b.recommendationId);
      })
      .map((r) => ({ ...r }));
  }

  async getRecommendation(
    tenantId: string,
    recommendationId: string,
  ): Promise<RecommendationRecord | null> {
    const rec = this.recommendations.get(
      InMemoryOperationalRepository.key(tenantId, recommendationId),
    );
    return rec ? { ...rec } : null;
  }

  async upsertRecommendation(record: RecommendationRecord): Promise<void> {
    this.recommendations.set(
      InMemoryOperationalRepository.key(record.tenantId, record.recommendationId),
      { ...record },
    );
  }

  async findTransitionByIdempotencyKey(
    tenantId: string,
    recommendationId: string,
    idempotencyKey: string,
  ): Promise<WorkflowTransitionAuditRecord | null> {
    const found = this.audits.find(
      (a) =>
        a.tenantId === tenantId &&
        a.recommendationId === recommendationId &&
        a.idempotencyKey === idempotencyKey,
    );
    return found ? { ...found } : null;
  }

  async appendTransitionAndUpdateRecommendation(
    expectedVersion: number,
    updated: RecommendationRecord,
    audit: WorkflowTransitionAuditRecord,
  ): Promise<'OK' | 'VERSION_CONFLICT'> {
    const k = InMemoryOperationalRepository.key(updated.tenantId, updated.recommendationId);
    const current = this.recommendations.get(k);
    if (!current || current.workflowVersion !== expectedVersion) {
      return 'VERSION_CONFLICT';
    }
    this.recommendations.set(k, { ...updated });
    this.audits.push({ ...audit });
    return 'OK';
  }

  async listTransitions(
    tenantId: string,
    recommendationId: string,
  ): Promise<WorkflowTransitionAuditRecord[]> {
    return this.audits
      .filter((a) => a.tenantId === tenantId && a.recommendationId === recommendationId)
      .map((a) => ({ ...a }));
  }
}
