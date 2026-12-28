/**
 * GridPulse — Hardened Supabase Private Storage Port Adapter (Stage 9, Phase E)
 *
 * Implements FileStorageProvider (lib/ports/contracts.ts) for private buckets:
 * - Strict org/site-scoped paths (no traversal, no cross-tenant read/write).
 * - Content-type allowlist & 50 MB size cap (matching Supabase Free limit).
 * - Create-only upload (x-upsert: 'false').
 * - Independent server-side SHA-256 read-back verification (never trusts client hash).
 * - Signed download URL helper strictly gated behind verified actor + tenant check.
 */

import crypto from 'node:crypto';
import type { FileStorageProvider, StorageObjectReceipt } from '@/lib/ports/contracts';
import { AuthorizationError, requireTenantAccess, type VerifiedActor } from '@/lib/permissions/roles';
import {
  ALLOWED_PRIVATE_CONTENT_TYPES,
  createSignedDownloadUrl,
  DEFAULT_PRIVATE_MAX_UPLOAD_BYTES,
  DEFAULT_STORAGE_TIMEOUT_MS,
  isSupabaseDuplicateResponse,
  StorageConflictError,
  StorageIntegrityError,
  StorageNotConfiguredError,
  validateStorageObjectPath,
} from '@/lib/supabase/storage';

const SAFE_SCOPE_SEGMENT = /^[A-Za-z0-9._-]+$/;

function assertScopeSegment(value: string, label: string): string {
  if (!value || !SAFE_SCOPE_SEGMENT.test(value) || value.includes('..')) {
    throw new Error(`Invalid ${label} for Supabase Storage path.`);
  }
  return value;
}

export function buildScopedStoragePath(params: {
  organizationId: string;
  siteId?: string;
  category: 'raw' | 'audit' | 'reports' | 'evidence';
  objectKey: string;
}): string {
  const org = assertScopeSegment(params.organizationId, 'organizationId');
  const key = validateStorageObjectPath(params.objectKey);
  if (params.siteId !== undefined) {
    const site = assertScopeSegment(params.siteId, 'siteId');
    return `org/${org}/site/${site}/${params.category}/${key}`;
  }
  return `org/${org}/${params.category}/${key}`;
}

export class SupabasePrivateStorageAdapter implements FileStorageProvider {
  readonly providerName = 'supabase_storage_private';
  readonly persistence = 'durable_persistent' as const;
  readonly distributed = true;

  private readonly baseUrl: string | null;
  private readonly serviceKey: string | null;
  private readonly bucket: string | null;
  private readonly maxUploadBytes: number;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;

  constructor(options?: {
    supabaseUrl?: string;
    serviceRoleKey?: string;
    bucket?: string;
    maxUploadBytes?: number;
    timeoutMs?: number;
    fetchImpl?: typeof fetch;
  }) {
    const rawUrl = options?.supabaseUrl ?? process.env.SUPABASE_URL ?? process.env.NEXT_PUBLIC_SUPABASE_URL;
    const rawKey = options?.serviceRoleKey ?? process.env.SUPABASE_SERVICE_ROLE_KEY;
    const rawBucket = options?.bucket ?? process.env.SUPABASE_STORAGE_BUCKET;

    const valid = (v: string | undefined): string | null => {
      if (!v || !v.trim()) return null;
      const low = v.trim().toLowerCase();
      return low.includes('placeholder') || low.includes('your-project') || low.includes('your_supabase')
        ? null
        : v.trim();
    };

    this.baseUrl = valid(rawUrl)?.replace(/\/+$/, '') ?? null;
    this.serviceKey = valid(rawKey);
    this.bucket = valid(rawBucket);
    this.maxUploadBytes = options?.maxUploadBytes ?? DEFAULT_PRIVATE_MAX_UPLOAD_BYTES;
    this.timeoutMs = options?.timeoutMs ?? DEFAULT_STORAGE_TIMEOUT_MS;
    this.fetchImpl = options?.fetchImpl ?? fetch;
  }

  get isConfigured(): boolean {
    return this.baseUrl !== null && this.serviceKey !== null && this.bucket !== null;
  }

  private assertConfigured(): { baseUrl: string; serviceKey: string; bucket: string } {
    if (!this.baseUrl || !this.serviceKey || !this.bucket) {
      throw new StorageNotConfiguredError(
        'Supabase private storage credentials are not configured.',
      );
    }
    return { baseUrl: this.baseUrl, serviceKey: this.serviceKey, bucket: this.bucket };
  }

  private resolveTenantPath(tenantId: string, objectKey: string): string {
    const safeTenant = assertScopeSegment(tenantId, 'tenantId');
    const safeKey = validateStorageObjectPath(objectKey);
    if (safeKey.startsWith(`org/${safeTenant}/`)) {
      return safeKey;
    }
    if (safeKey.startsWith('org/')) {
      throw new Error('Cross-tenant storage path prefix denied.');
    }
    return `org/${safeTenant}/${safeKey}`;
  }

  private extractSiteIdFromPath(objectPath: string): string | null {
    const parts = objectPath.split('/');
    // Expected scoped format: org/<orgId>/site/<siteId>/<category>/<key...>
    if (parts.length >= 6 && parts[0] === 'org' && parts[2] === 'site' && parts[3]) {
      return parts[3];
    }
    return null;
  }

  private assertSiteAccess(actor: VerifiedActor, objectPath: string): void {
    if (actor.role === 'PLATFORM_ADMIN' || actor.role === 'TENANT_ADMIN') return;
    const siteId = this.extractSiteIdFromPath(objectPath);
    // AUDIT-NEW-04: Non-admin actors must access strictly site-scoped paths.
    if (!siteId) {
      throw new AuthorizationError(
        'CROSS_TENANT_DENIED',
        `Role '${actor.role}' cannot access org-level storage paths without a site scope.`,
      );
    }
    if (!actor.siteIds || !actor.siteIds.includes(siteId)) {
      throw new AuthorizationError(
        'CROSS_TENANT_DENIED',
        `Actor is not authorized for site '${siteId}'.`,
      );
    }
  }

  private async cleanupFailedObject(endpoint: string, serviceKey: string): Promise<boolean> {
    try {
      const delRes = await this.fetchImpl(endpoint, {
        method: 'DELETE',
        headers: {
          Authorization: `Bearer ${serviceKey}`,
          apikey: serviceKey,
        },
        signal: AbortSignal.timeout(this.timeoutMs),
      });
      return delRes.ok;
    } catch {
      return false;
    }
  }

  async putImmutableObjectForActor(params: {
    actor: VerifiedActor;
    targetTenantId: string;
    siteId: string;
    category: 'raw' | 'audit' | 'reports' | 'evidence';
    objectKey: string;
    bytes: Uint8Array;
    contentType: string;
    expectedClientSha256?: string;
  }): Promise<StorageObjectReceipt> {
    requireTenantAccess(params.actor, params.targetTenantId);
    const scopedPath = buildScopedStoragePath({
      organizationId: params.targetTenantId,
      siteId: params.siteId,
      category: params.category,
      objectKey: params.objectKey,
    });
    this.assertSiteAccess(params.actor, scopedPath);
    return this.putImmutableObject({
      tenantId: params.targetTenantId,
      objectKey: scopedPath,
      bytes: params.bytes,
      contentType: params.contentType,
      expectedClientSha256: params.expectedClientSha256,
    });
  }

  async putImmutableObject(params: {
    tenantId: string;
    objectKey: string;
    bytes: Uint8Array;
    contentType: string;
    expectedClientSha256?: string;
  }): Promise<StorageObjectReceipt> {
    const cfg = this.assertConfigured();
    if (params.bytes.byteLength === 0) {
      throw new Error('Cannot upload empty object to private storage.');
    }
    if (params.bytes.byteLength > this.maxUploadBytes) {
      throw new Error(
        `Upload exceeds max allowed byte size (${this.maxUploadBytes} bytes).`,
      );
    }
    const baseContentType = params.contentType.split(';', 1)[0].trim().toLowerCase();
    if (!ALLOWED_PRIVATE_CONTENT_TYPES.has(baseContentType)) {
      throw new Error(`Disallowed storage content type '${baseContentType}'.`);
    }

    // Server computes SHA-256 independently from received bytes (never trusts client claims).
    const serverSha256 = crypto.createHash('sha256').update(params.bytes).digest('hex');
    if (
      params.expectedClientSha256 !== undefined &&
      params.expectedClientSha256.toLowerCase() !== serverSha256
    ) {
      throw new StorageIntegrityError(
        'Independently computed SHA-256 does not match supplied checksum; upload rejected.',
      );
    }

    const objectPath = this.resolveTenantPath(params.tenantId, params.objectKey);
    const endpoint = `${cfg.baseUrl}/storage/v1/object/${encodeURIComponent(cfg.bucket)}/${objectPath}`;

    const uploadRes = await this.fetchImpl(endpoint, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${cfg.serviceKey}`,
        apikey: cfg.serviceKey,
        'Content-Type': baseContentType,
        'x-upsert': 'false',
      },
      body: Buffer.from(params.bytes),
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    if (uploadRes.status === 409) {
      throw new StorageConflictError(
        `Immutable object already exists at '${objectPath}'; overwrite denied.`,
      );
    }
    if (!uploadRes.ok) {
      const errText = await uploadRes.text().catch(() => '');
      if (isSupabaseDuplicateResponse(uploadRes.status, errText)) {
        throw new StorageConflictError(
          `Immutable object already exists at '${objectPath}'; overwrite denied.`,
        );
      }
      throw new StorageIntegrityError(
        `Supabase private upload failed with HTTP ${uploadRes.status}.`,
      );
    }

    // Mandatory GET read-back SHA-256 verification; best-effort cleanup on failure.
    let readRes: Response;
    try {
      readRes = await this.fetchImpl(endpoint, {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${cfg.serviceKey}`,
          apikey: cfg.serviceKey,
        },
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      const cleaned = await this.cleanupFailedObject(endpoint, cfg.serviceKey);
      throw new StorageIntegrityError(
        `Supabase private read-back request failed for '${objectPath}' (cleanup=${cleaned ? 'deleted' : 'failed'}).`,
      );
    }
    if (!readRes.ok) {
      const cleaned = await this.cleanupFailedObject(endpoint, cfg.serviceKey);
      throw new StorageIntegrityError(
        `Supabase private read-back verification failed with HTTP ${readRes.status} (cleanup=${cleaned ? 'deleted' : 'failed'}).`,
      );
    }
    const storedBytes = new Uint8Array(await readRes.arrayBuffer());
    const readBackSha256 = crypto.createHash('sha256').update(storedBytes).digest('hex');
    if (readBackSha256 !== serverSha256) {
      const cleaned = await this.cleanupFailedObject(endpoint, cfg.serviceKey);
      throw new StorageIntegrityError(
        `Supabase private read-back SHA-256 mismatch for '${objectPath}' (cleanup=${cleaned ? 'deleted' : 'failed'}).`,
      );
    }

    return {
      artifactRef: `supabase://${cfg.bucket}/${objectPath}#sha256=${serverSha256}`,
      sha256: serverSha256,
      byteLength: params.bytes.byteLength,
      verifiedAtUtc: new Date().toISOString(),
      readBackVerified: true,
    };
  }

  async getObjectBytes(tenantId: string, objectKey: string): Promise<Uint8Array | null> {
    const cfg = this.assertConfigured();
    const objectPath = this.resolveTenantPath(tenantId, objectKey);
    const endpoint = `${cfg.baseUrl}/storage/v1/object/${encodeURIComponent(cfg.bucket)}/${objectPath}`;
    const res = await this.fetchImpl(endpoint, {
      method: 'GET',
      headers: {
        Authorization: `Bearer ${cfg.serviceKey}`,
        apikey: cfg.serviceKey,
      },
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    if (res.status === 404) return null;
    if (!res.ok) {
      throw new StorageIntegrityError(
        `Supabase private read failed with HTTP ${res.status}.`,
      );
    }
    return new Uint8Array(await res.arrayBuffer());
  }

  async createSignedUrlAfterAuth(params: {
    actor: VerifiedActor;
    targetTenantId: string;
    objectKey: string;
    expiresInSeconds?: number;
  }): Promise<{ signedUrl: string; expiresInSeconds: number; objectPath: string }> {
    requireTenantAccess(params.actor, params.targetTenantId);
    const cfg = this.assertConfigured();
    const objectPath = this.resolveTenantPath(params.targetTenantId, params.objectKey);
    this.assertSiteAccess(params.actor, objectPath);
    const result = await createSignedDownloadUrl({
      objectPath,
      expiresInSeconds: params.expiresInSeconds,
      supabaseUrl: cfg.baseUrl,
      serviceRoleKey: cfg.serviceKey,
      bucket: cfg.bucket,
      timeoutMs: this.timeoutMs,
      fetchImpl: this.fetchImpl,
    });
    return { ...result, objectPath };
  }
}
