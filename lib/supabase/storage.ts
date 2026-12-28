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
  const low = val.trim().toLowerCase();
  return !low.includes('placeholder') && !low.includes('your-project') && !low.includes('your_supabase');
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

export function isSupabaseDuplicateResponse(status: number, bodyText: string): boolean {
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

export const DEFAULT_STORAGE_TIMEOUT_MS = 15_000;
/** Matches verified Supabase Free plan single-file upload limit (50 MB). */
export const DEFAULT_PRIVATE_MAX_UPLOAD_BYTES = 50 * 1024 * 1024;
export const ALLOWED_PRIVATE_CONTENT_TYPES = new Set<string>([
  'application/json',
  'text/csv',
  'application/pdf',
  'text/plain',
  'application/octet-stream',
]);

export function validateStorageObjectPath(objectPath: string): string {
  if (!objectPath || !objectPath.trim()) {
    throw new Error('Storage object path must be non-empty.');
  }
  const normalized = objectPath.replace(/\\/g, '/').replace(/^\/+/, '');
  if (normalized.includes('..') || normalized.includes('//') || /\s/.test(normalized)) {
    throw new Error('Invalid storage object path: traversal or whitespace rejected.');
  }
  const segments = normalized.split('/');
  for (const seg of segments) {
    if (!seg || !SAFE_SEGMENT.test(seg)) {
      throw new Error(`Invalid storage path segment '${seg}'.`);
    }
  }
  return normalized;
}

export async function createSignedDownloadUrl(params: {
  objectPath: string;
  expiresInSeconds?: number;
  supabaseUrl?: string;
  serviceRoleKey?: string;
  bucket?: string;
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}): Promise<{ signedUrl: string; expiresInSeconds: number }> {
  const url = params.supabaseUrl ?? process.env.SUPABASE_URL ?? process.env.NEXT_PUBLIC_SUPABASE_URL;
  const key = params.serviceRoleKey ?? process.env.SUPABASE_SERVICE_ROLE_KEY;
  const bucket = params.bucket ?? process.env.SUPABASE_STORAGE_BUCKET;
  if (!isConfiguredEnv(url) || !isConfiguredEnv(key) || !isConfiguredEnv(bucket)) {
    throw new StorageNotConfiguredError(
      'Supabase Storage server credentials are not configured; signed URL cannot be issued.',
    );
  }
  const safePath = validateStorageObjectPath(params.objectPath);
  const expiresIn = params.expiresInSeconds ?? 300;
  if (!Number.isInteger(expiresIn) || expiresIn < 60 || expiresIn > 3600) {
    throw new Error('expiresInSeconds must be an integer between 60 and 3600.');
  }

  const base = url.replace(/\/+$/, '');
  const endpoint = `${base}/storage/v1/object/sign/${encodeURIComponent(bucket)}/${safePath}`;
  const doFetch = params.fetchImpl ?? fetch;
  const res = await doFetch(endpoint, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${key}`,
      apikey: key,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ expiresIn }),
    signal: AbortSignal.timeout(params.timeoutMs ?? DEFAULT_STORAGE_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new StorageIntegrityError(
      `Supabase Storage signed URL generation failed with HTTP ${res.status}.`,
    );
  }
  const body = (await res.json()) as { signedURL?: unknown; signedUrl?: unknown };
  const rawSigned = typeof body.signedURL === 'string'
    ? body.signedURL
    : typeof body.signedUrl === 'string'
      ? body.signedUrl
      : null;
  if (!rawSigned) {
    throw new StorageIntegrityError('Supabase Storage signed URL response missing signedURL.');
  }
  const signedUrl = rawSigned.startsWith('http://') || rawSigned.startsWith('https://')
    ? rawSigned
    : `${base}/storage/v1${rawSigned.startsWith('/') ? '' : '/'}${rawSigned}`;
  return { signedUrl, expiresInSeconds: expiresIn };
}

export async function uploadAuditArtifactToSupabase(params: {
  tenantId: string;
  runId: string;
  payloadBytes: Uint8Array;
  timeoutMs?: number;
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
  const timeoutMs = params.timeoutMs ?? DEFAULT_STORAGE_TIMEOUT_MS;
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
    signal: AbortSignal.timeout(timeoutMs),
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
    signal: AbortSignal.timeout(timeoutMs),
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
