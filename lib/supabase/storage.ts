/**
 * GridPulse — Supabase Storage Adapter (Immutable Audit / File Artifacts ONLY)
 * Stage 5.5 / 5.9 Hardened:
 * - Create-only upload (x-upsert: 'false') prevents overwriting prior audit artifacts.
 * - Mandatory GET read-back SHA-256 verification before returning a verified receipt.
 * - Never fabricates an audit_artifact_ref when unconfigured or verification fails.
 */

import crypto from 'node:crypto';

export interface StoredArtifactReceipt {
  artifactRef: string;
  sha256: string;
  byteLength: number;
  bucket: string;
  objectPath: string;
  verifiedAtUtc: string;
  readBackVerified: true;
}

export interface SupabaseStorageStatus {
  configured: boolean;
  bucket: string | null;
  immutableCreateOnly: true;
  readBackVerification: true;
  liveVerified: false;
}

export class StorageNotConfiguredError extends Error {
  readonly status = 503;
  readonly code = 'STORAGE_NOT_CONFIGURED';

  constructor(message: string) {
    super(message);
    this.name = 'StorageNotConfiguredError';
  }
}

export class StorageConflictError extends Error {
  readonly status = 409;
  readonly code = 'ARTIFACT_CONFLICT';

  constructor(message: string) {
    super(message);
    this.name = 'StorageConflictError';
  }
}

export class StorageIntegrityError extends Error {
  readonly status = 502;
  readonly code = 'STORAGE_INTEGRITY_ERROR';

  constructor(message: string) {
    super(message);
    this.name = 'StorageIntegrityError';
  }
}

const SAFE_SEGMENT = /^[A-Za-z0-9._-]+$/;

function isConfiguredEnv(val: string | undefined): val is string {
  if (!val || !val.trim()) return false;
  const low = val.toLowerCase();
  return !low.includes('placeholder') && !low.includes('your-project');
}

export function getSupabaseStorageStatus(): SupabaseStorageStatus {
  const url = process.env.SUPABASE_URL ?? process.env.NEXT_PUBLIC_SUPABASE_URL;
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  const bucket = process.env.SUPABASE_STORAGE_BUCKET;
  const configured = isConfiguredEnv(url) && isConfiguredEnv(key) && isConfiguredEnv(bucket);
  return {
    configured,
    bucket: configured ? bucket! : null,
    immutableCreateOnly: true,
    readBackVerification: true,
    liveVerified: false,
  };
}

function isSupabaseDuplicateResponse(status: number, bodyText: string): boolean {
  if (status === 409) return true;
  if (status !== 400 || !bodyText.trim()) return false;
  let parsed: unknown;
  try {
    parsed = JSON.parse(bodyText);
  } catch {
    return false;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return false;
  const obj = parsed as Record<string, unknown>;
  if (obj.statusCode === 409 || obj.statusCode === '409') return true;
  if (typeof obj.error === 'string' && obj.error.trim().toLowerCase() === 'duplicate') {
    return true;
  }
  if (typeof obj.message === 'string' && /\b(?:already exists|duplicate)\b/i.test(obj.message)) {
    return true;
  }
  return false;
}

export async function uploadAuditArtifactToSupabase(params: {
  tenantId: string;
  runId: string;
  payloadBytes: Uint8Array;
  fetchImpl?: typeof fetch;
}): Promise<StoredArtifactReceipt> {
  const url = process.env.SUPABASE_URL ?? process.env.NEXT_PUBLIC_SUPABASE_URL;
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  const bucket = process.env.SUPABASE_STORAGE_BUCKET;
  if (!isConfiguredEnv(url) || !isConfiguredEnv(key) || !isConfiguredEnv(bucket)) {
    throw new StorageNotConfiguredError(
      'Supabase Storage server credentials are not configured; audit_artifact_ref remains null.',
    );
  }
  if (!SAFE_SEGMENT.test(params.tenantId) || params.tenantId.includes('..')) {
    throw new Error('Invalid tenantId for storage path.');
  }
  if (!SAFE_SEGMENT.test(params.runId) || params.runId.includes('..')) {
    throw new Error('Invalid runId for storage path.');
  }
  const expectedSha = crypto.createHash('sha256').update(params.payloadBytes).digest('hex');
  const objectPath = `audit/${params.tenantId}/${params.runId}.json`;
  const endpoint = `${url.replace(/\/+$/, '')}/storage/v1/object/${encodeURIComponent(bucket)}/${objectPath}`;
  const doFetch = params.fetchImpl ?? fetch;
  const bodyBuffer = Buffer.from(params.payloadBytes);

  // 1. Create-only upload (x-upsert: false) — never overwrite prior immutable artifacts
  const uploadRes = await doFetch(endpoint, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${key}`,
      apikey: key,
      'Content-Type': 'application/json',
      'x-upsert': 'false',
    },
    body: bodyBuffer,
  });
  if (uploadRes.status === 409) {
    throw new StorageConflictError(
      `Immutable audit artifact already exists at '${objectPath}'; overwrite denied.`,
    );
  }
  if (!uploadRes.ok) {
    const errText = await uploadRes.text().catch(() => '');
    if (isSupabaseDuplicateResponse(uploadRes.status, errText)) {
      throw new StorageConflictError(
        `Immutable audit artifact already exists at '${objectPath}'; overwrite denied.`,
      );
    }
    throw new StorageIntegrityError(
      `Supabase Storage upload failed with HTTP ${uploadRes.status}.`,
    );
  }

  // 2. Mandatory GET read-back SHA-256 verification
  const readRes = await doFetch(endpoint, {
    method: 'GET',
    headers: {
      Authorization: `Bearer ${key}`,
      apikey: key,
    },
  });
  if (!readRes.ok) {
    throw new StorageIntegrityError(
      `Supabase Storage read-back verification failed with HTTP ${readRes.status}.`,
    );
  }
  const storedBytes = new Uint8Array(await readRes.arrayBuffer());
  const actualSha = crypto.createHash('sha256').update(storedBytes).digest('hex');
  if (actualSha !== expectedSha) {
    throw new StorageIntegrityError(
      `Supabase Storage read-back SHA-256 mismatch for '${objectPath}'.`,
    );
  }

  return {
    artifactRef: `supabase://${bucket}/${objectPath}#sha256=${expectedSha}`,
    sha256: expectedSha,
    byteLength: params.payloadBytes.byteLength,
    bucket,
    objectPath,
    verifiedAtUtc: new Date().toISOString(),
    readBackVerified: true,
  };
}
