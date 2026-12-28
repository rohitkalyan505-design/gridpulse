/**
 * GridPulse — Development-Only In-Memory Background Job Queue (Stage 8F / 8I / 8K)
 *
 * IMPORTANT:
 * - Strictly single-process, ephemeral, and non-distributed (`development_only`).
 * - Do NOT claim distributed execution until a durable queue provider is approved
 *   and verified under Stage 8D / 8F.
 * - Stage 8K (J-03): Uses `structuredClone()` for deep isolation on both enqueue
 *   storage and every returned snapshot so callers can NEVER mutate internal
 *   nested payloads, arrays, or metadata. Unsupported non-cloneable values
 *   (e.g., functions, symbols) fail explicitly instead of being coerced.
 */

import crypto from 'node:crypto';
import { emitStructuredLog } from '@/lib/observability/logger';
import type {
  BackgroundJobQueue,
  BackgroundJobRecord,
} from '@/lib/ports/contracts';

export const DEFAULT_MAX_DEV_QUEUE_JOBS = 1_000;

function deepCloneValue<T>(value: T, context: string): T {
  try {
    return structuredClone(value);
  } catch (err) {
    throw new Error(
      `Unsupported non-cloneable value in ${context}: ${err instanceof Error ? err.message : String(err)}`,
    );
  }
}

function cloneJob<TPayload>(record: BackgroundJobRecord<TPayload>): BackgroundJobRecord<TPayload> {
  return deepCloneValue(record, 'job record');
}

export class InMemoryBackgroundJobQueue implements BackgroundJobQueue {
  readonly providerName = 'in_memory_job_queue_dev';
  readonly persistence = 'in_memory_development_only' as const;
  readonly distributed = false;

  private readonly jobs = new Map<string, BackgroundJobRecord>();
  private readonly idempotencyIndex = new Map<string, string>(); // `${tenantId}:${idempotencyKey}` -> jobId
  private readonly maxJobs: number;

  constructor(options?: { maxJobs?: number }) {
    const maxJobs = options?.maxJobs ?? DEFAULT_MAX_DEV_QUEUE_JOBS;
    if (!Number.isInteger(maxJobs) || maxJobs < 1) {
      throw new Error('maxJobs must be an integer >= 1.');
    }
    this.maxJobs = maxJobs;
  }

  async enqueue<TPayload>(params: {
    tenantId: string;
    jobType: string;
    idempotencyKey: string;
    payload: TPayload;
    maxAttempts?: number;
  }): Promise<{ job: BackgroundJobRecord<TPayload>; deduplicated: boolean }> {
    if (!params.tenantId.trim() || !params.jobType.trim() || !params.idempotencyKey.trim()) {
      throw new Error('tenantId, jobType, and idempotencyKey must be non-empty strings.');
    }
    const maxAttempts = params.maxAttempts ?? 3;
    if (!Number.isInteger(maxAttempts) || maxAttempts < 1 || maxAttempts > 10) {
      throw new Error('maxAttempts must be an integer between 1 and 10.');
    }

    const dedupeKey = `${params.tenantId}:${params.idempotencyKey}`;
    const existingId = this.idempotencyIndex.get(dedupeKey);
    if (existingId) {
      const existing = this.jobs.get(existingId);
      if (existing) {
        return { job: cloneJob(existing) as BackgroundJobRecord<TPayload>, deduplicated: true };
      }
    }

    // Validate & deep-clone BEFORE checking capacity / inserting
    const clonedPayload = deepCloneValue(params.payload, 'job payload');

    if (this.jobs.size >= this.maxJobs) {
      throw new Error(
        `In-memory development job queue reached capacity (${this.maxJobs} jobs); refusing enqueue.`,
      );
    }

    const nowUtc = new Date().toISOString();
    const jobId = `job-${crypto.randomUUID()}`;
    const record: BackgroundJobRecord<TPayload> = {
      jobId,
      tenantId: params.tenantId,
      jobType: params.jobType,
      idempotencyKey: params.idempotencyKey,
      status: 'QUEUED',
      attempts: 0,
      maxAttempts,
      payload: clonedPayload,
      resultRef: null,
      lastErrorCode: null,
      lastErrorMessage: null,
      createdAtUtc: nowUtc,
      updatedAtUtc: nowUtc,
    };
    this.jobs.set(jobId, record as BackgroundJobRecord);
    this.idempotencyIndex.set(dedupeKey, jobId);

    emitStructuredLog('info', 'job.queued', {
      jobId,
      tenantId: params.tenantId,
      metadata: { jobType: params.jobType, maxAttempts },
    });

    return { job: cloneJob(record), deduplicated: false };
  }

  async getJob(tenantId: string, jobId: string): Promise<BackgroundJobRecord | null> {
    const job = this.jobs.get(jobId);
    if (!job || job.tenantId !== tenantId) return null;
    return cloneJob(job);
  }

  async claimNextJob(): Promise<BackgroundJobRecord | null> {
    for (const job of this.jobs.values()) {
      if (job.status === 'QUEUED') {
        job.status = 'RUNNING';
        job.attempts += 1;
        job.updatedAtUtc = new Date().toISOString();
        emitStructuredLog('info', 'job.running', {
          jobId: job.jobId,
          tenantId: job.tenantId,
          metadata: { attempts: job.attempts, jobType: job.jobType },
        });
        return cloneJob(job);
      }
    }
    return null;
  }

  async completeJob(jobId: string, resultRef: string | null): Promise<BackgroundJobRecord> {
    const job = this.jobs.get(jobId);
    if (!job) throw new Error(`Job '${jobId}' not found.`);
    if (job.status !== 'RUNNING') {
      throw new Error(`Cannot complete job '${jobId}' from state '${job.status}'.`);
    }
    job.status = 'COMPLETED';
    job.resultRef = resultRef;
    job.updatedAtUtc = new Date().toISOString();
    emitStructuredLog('info', 'job.completed', {
      jobId: job.jobId,
      tenantId: job.tenantId,
      metadata: { resultRefPresent: resultRef !== null },
    });
    return cloneJob(job);
  }

  async failJob(jobId: string, errorCode: string, errorMessage: string): Promise<BackgroundJobRecord> {
    const job = this.jobs.get(jobId);
    if (!job) throw new Error(`Job '${jobId}' not found.`);
    if (job.status !== 'RUNNING') {
      throw new Error(`Cannot fail job '${jobId}' from state '${job.status}'.`);
    }
    job.lastErrorCode = errorCode;
    job.lastErrorMessage = errorMessage;
    job.status = job.attempts < job.maxAttempts ? 'QUEUED' : 'FAILED';
    job.updatedAtUtc = new Date().toISOString();
    emitStructuredLog(job.status === 'FAILED' ? 'error' : 'warn', 'job.failed', {
      jobId: job.jobId,
      tenantId: job.tenantId,
      errorCode,
      metadata: { attempts: job.attempts, maxAttempts: job.maxAttempts, finalStatus: job.status },
    });
    return cloneJob(job);
  }

  async cancelJob(tenantId: string, jobId: string): Promise<BackgroundJobRecord | null> {
    const job = this.jobs.get(jobId);
    if (!job || job.tenantId !== tenantId) return null;
    if (job.status === 'RUNNING') {
      throw new Error(
        `Cannot cancel job '${jobId}' while RUNNING in the non-cooperative development queue.`,
      );
    }
    if (job.status === 'COMPLETED' || job.status === 'FAILED' || job.status === 'CANCELLED') {
      return cloneJob(job);
    }
    job.status = 'CANCELLED';
    job.updatedAtUtc = new Date().toISOString();
    emitStructuredLog('info', 'job.cancelled', {
      jobId: job.jobId,
      tenantId,
    });
    return cloneJob(job);
  }

  async listJobs(tenantId: string): Promise<BackgroundJobRecord[]> {
    return [...this.jobs.values()]
      .filter((j) => j.tenantId === tenantId)
      .map((j) => cloneJob(j));
  }
}
