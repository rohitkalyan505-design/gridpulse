/**
 * GridPulse — Provider-Neutral Domain Port Interfaces (Stage 8C)
 *
 * Establishes vendor-independent dependency-inversion contracts across auth,
 * session lifecycle, repositories, file storage, rate limiting, audit events,
 * and background job execution.
 *
 * IMPORTANT:
 * - Zero vendor SDK imports (no Firebase, Supabase, Neon, Convex, etc.).
 * - Provider selection remains PAUSED pending founder evaluation (Gate A).
 * - Included in-memory stores are strictly development/test-only and non-persistent.
 */

import type { RateLimitResult } from '@/lib/api/rate-limit';
import type {
  AssetSummaryRecord,
  RecommendationRecord,
  StoredScientificRunRecord,
  WorkflowTransitionAuditRecord,
} from '@/lib/domain/records';
import type { UserRole, VerifiedActor } from '@/lib/permissions/roles';
import type { WorkflowState } from '@/lib/validation/schemas';

export type PersistenceGuarantee = 'in_memory_development_only' | 'durable_persistent';

export interface ProviderMetadata {
  readonly providerName: string;
  readonly persistence: PersistenceGuarantee;
  readonly distributed: boolean;
}

// 1. AuthenticationProvider
export interface AuthenticationProvider extends ProviderMetadata {
  verifyCredential(bearerToken: string): Promise<VerifiedActor>;
  getHealthStatus(): Promise<{ configured: boolean; liveReady: boolean; reason: string }>;
}

// 2. SessionProvider
export interface SessionClaims {
  uid: string;
  email: string | null;
  tenantId: string;
  role: UserRole;
  jti: string;
  iat: number; // integer unix seconds
  exp: number; // integer unix seconds
}

export interface SessionProvider extends ProviderMetadata {
  issueSession(claims: Omit<SessionClaims, 'iat' | 'exp'>): Promise<{ token: string; expiresAtUtc: string }>;
  verifySession(token: string): Promise<VerifiedActor & { jti?: string; expiresAtUtc?: string }>;
}

// 3. SessionRevocationStore
export interface SessionRevocationStore extends ProviderMetadata {
  revoke(jti: string, expiresAtUnixSeconds: number): Promise<void>;
  isRevoked(jti: string, nowUnixSeconds?: number): Promise<boolean>;
}

// 4. AssetRepository
export interface AssetRepository extends ProviderMetadata {
  listAssets(tenantId: string): Promise<AssetSummaryRecord[]>;
  getAsset(tenantId: string, assetId: string): Promise<AssetSummaryRecord | null>;
  saveAsset(record: AssetSummaryRecord): Promise<void>;
}

// 5. TelemetryRepository
export interface TelemetryBatchMeta {
  batchId: string;
  tenantId: string;
  assetId: string;
  sourceFormat: 'CSV' | 'JSON';
  rawSourceSha256: string;
  rowsAccepted: number;
  rowsRejected: number;
  timeWindowStartUtc: string | null;
  timeWindowEndUtc: string | null;
  evidence: 'MEASURED' | 'UNKNOWN';
  isSynthetic: boolean;
  storedAtUtc: string;
}

export interface TelemetryRepository extends ProviderMetadata {
  recordBatchMeta(meta: TelemetryBatchMeta): Promise<void>;
  listBatchMeta(tenantId: string, assetId: string): Promise<TelemetryBatchMeta[]>;
}

// 6. AnomalyRepository
export interface AnomalyEventSummary {
  eventId: string;
  tenantId: string;
  assetId: string;
  runId: string;
  detectorId: string;
  severity: 'INFO' | 'WARNING' | 'CRITICAL';
  quality: string;
  evidence: string;
  startTimeUtc: string;
  endTimeUtc: string | null;
  isSynthetic: boolean;
}

export interface AnomalyRepository extends ProviderMetadata {
  saveEvents(tenantId: string, events: readonly AnomalyEventSummary[]): Promise<void>;
  listEvents(tenantId: string, filter?: { assetId?: string; runId?: string }): Promise<AnomalyEventSummary[]>;
}

// 7. RecommendationRepository
export interface RecommendationRepository extends ProviderMetadata {
  listRecommendations(
    tenantId: string,
    filter?: { assetId?: string; state?: WorkflowState; priority?: string },
  ): Promise<RecommendationRecord[]>;
  getRecommendation(tenantId: string, recommendationId: string): Promise<RecommendationRecord | null>;
  saveRecommendation(record: RecommendationRecord): Promise<void>;
  transitionRecommendation(
    expectedVersion: number,
    updated: RecommendationRecord,
    audit: WorkflowTransitionAuditRecord,
  ): Promise<'OK' | 'VERSION_CONFLICT'>;
}

// 8. ReportRepository
export interface StoredReportMeta {
  reportId: string;
  schemaVersion: string;
  tenantId: string;
  assetId: string;
  runId: string;
  storageStatus: 'IN_MEMORY_GENERATED' | 'DURABLE_VERIFIED';
  artifactRef: string | null;
  sha256: string | null;
  generatedAtUtc: string;
  isSynthetic: boolean;
}

export interface ReportRepository extends ProviderMetadata {
  saveReportMeta(meta: StoredReportMeta): Promise<void>;
  listReportMeta(tenantId: string, filter?: { assetId?: string; runId?: string }): Promise<StoredReportMeta[]>;
}

// 9. FileStorageProvider (create-only immutable audit artifacts)
export interface StorageObjectReceipt {
  artifactRef: string;
  sha256: string;
  byteLength: number;
  verifiedAtUtc: string;
  readBackVerified: boolean;
}

export interface FileStorageProvider extends ProviderMetadata {
  putImmutableObject(params: {
    tenantId: string;
    objectKey: string;
    bytes: Uint8Array;
    contentType: string;
  }): Promise<StorageObjectReceipt>;
  getObjectBytes(tenantId: string, objectKey: string): Promise<Uint8Array | null>;
}

// 10. RateLimitStore
export interface RateLimitStore extends ProviderMetadata {
  consume(key: string, maxRequests: number, windowMs: number, nowMs?: number): Promise<RateLimitResult>;
}

// 11. AuditEventStore (append-only)
export interface AuditEventRecord {
  auditId: string;
  tenantId: string;
  actorUid: string;
  actorRole: UserRole;
  action: string;
  targetType: string;
  targetId: string;
  timestampUtc: string;
  requestId?: string;
  details?: Record<string, unknown>;
}

export interface AuditEventStore extends ProviderMetadata {
  append(event: AuditEventRecord): Promise<void>;
  listByTenant(tenantId: string, limit?: number): Promise<AuditEventRecord[]>;
}

// 12. BackgroundJobQueue
export type BackgroundJobStatus =
  | 'CREATED'
  | 'QUEUED'
  | 'RUNNING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED';

export interface BackgroundJobRecord<TPayload = Record<string, unknown>> {
  jobId: string;
  tenantId: string;
  jobType: string;
  idempotencyKey: string;
  status: BackgroundJobStatus;
  attempts: number;
  maxAttempts: number;
  payload: TPayload;
  resultRef: string | null;
  lastErrorCode: string | null;
  lastErrorMessage: string | null;
  createdAtUtc: string;
  updatedAtUtc: string;
}

export interface BackgroundJobQueue extends ProviderMetadata {
  enqueue<TPayload>(params: {
    tenantId: string;
    jobType: string;
    idempotencyKey: string;
    payload: TPayload;
    maxAttempts?: number;
  }): Promise<{ job: BackgroundJobRecord<TPayload>; deduplicated: boolean }>;
  getJob(tenantId: string, jobId: string): Promise<BackgroundJobRecord | null>;
  claimNextJob(): Promise<BackgroundJobRecord | null>;
  completeJob(jobId: string, resultRef: string | null): Promise<BackgroundJobRecord>;
  failJob(jobId: string, errorCode: string, errorMessage: string): Promise<BackgroundJobRecord>;
  cancelJob(tenantId: string, jobId: string): Promise<BackgroundJobRecord | null>;
  listJobs(tenantId: string): Promise<BackgroundJobRecord[]>;
}

// Shared reference contract link for runs
export type ScientificRunRecordRef = StoredScientificRunRecord;

/**
 * Development-only, non-persistent SessionRevocationStore.
 */
export class InMemorySessionRevocationStore implements SessionRevocationStore {
  readonly providerName = 'in_memory_revocation_dev';
  readonly persistence = 'in_memory_development_only' as const;
  readonly distributed = false;

  private readonly revoked = new Map<string, number>();

  async revoke(jti: string, expiresAtUnixSeconds: number): Promise<void> {
    if (!jti.trim() || !Number.isInteger(expiresAtUnixSeconds)) {
      throw new Error('jti must be non-empty and expiresAtUnixSeconds must be an integer.');
    }
    this.revoked.set(jti, expiresAtUnixSeconds);
  }

  async isRevoked(jti: string, nowUnixSeconds?: number): Promise<boolean> {
    const exp = this.revoked.get(jti);
    if (exp === undefined) return false;
    const now = nowUnixSeconds ?? Math.floor(Date.now() / 1000);
    if (exp <= now) {
      this.revoked.delete(jti);
      return false;
    }
    return true;
  }
}

/**
 * Development-only, non-persistent append-only AuditEventStore.
 */
export class InMemoryAuditEventStore implements AuditEventStore {
  readonly providerName = 'in_memory_audit_dev';
  readonly persistence = 'in_memory_development_only' as const;
  readonly distributed = false;

  private readonly events: AuditEventRecord[] = [];

  async append(event: AuditEventRecord): Promise<void> {
    this.events.push({ ...event });
  }

  async listByTenant(tenantId: string, limit = 100): Promise<AuditEventRecord[]> {
    return this.events.filter((e) => e.tenantId === tenantId).slice(-limit);
  }
}
