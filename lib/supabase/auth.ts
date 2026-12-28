/**
 * GridPulse — Supabase Auth REST Adapter (Stage 9, Phase C)
 *
 * Implements the provider-neutral AuthenticationProvider port using native fetch
 * and AbortSignal.timeout with zero third-party SDK installs.
 *
 * Security Invariants:
 * - Server-side only; SUPABASE_SERVICE_ROLE_KEY is NEVER exposed to clients.
 * - NEVER trusts user_metadata (user-editable) for tenant IDs or roles.
 * - Reads authorization claims strictly from server-managed app_metadata and
 *   supports an optional authoritative membershipResolver callback.
 * - Fails closed when unconfigured, missing tenant/role claims, expired, or invalid.
 * - liveReady remains false until verified against a live Supabase cloud project.
 */

import type { AuthenticationProvider, SessionRevocationStore } from '@/lib/ports/contracts';
import {
  fromSiteRole,
  type UserRole,
  type VerifiedActor,
} from '@/lib/permissions/roles';
import { AuthenticationError } from '@/lib/auth/session';

export const DEFAULT_SUPABASE_AUTH_TIMEOUT_MS = 15_000;

export interface SupabaseAuthConfigStatus {
  urlConfigured: boolean;
  anonKeyConfigured: boolean;
  serviceRoleConfigured: boolean;
  configured: boolean;
  liveReady: false;
  reason: string;
}

export interface SupabaseMembershipResolution {
  active: boolean;
  tenantId: string;
  role: UserRole;
  siteIds?: readonly string[];
}

export type SupabaseMembershipResolver = (
  userId: string,
) => Promise<SupabaseMembershipResolution | null>;

function isRealEnv(value: string | undefined): value is string {
  if (!value || !value.trim()) return false;
  const low = value.trim().toLowerCase();
  if (low.includes('placeholder') || low.includes('your-project') || low.includes('your_supabase')) {
    return false;
  }
  return true;
}

function getSupabaseUrl(override?: string): string | null {
  const raw = override ?? process.env.SUPABASE_URL ?? process.env.NEXT_PUBLIC_SUPABASE_URL;
  if (!isRealEnv(raw)) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    if (parsed.protocol === 'http:' && parsed.hostname !== 'localhost' && parsed.hostname !== '127.0.0.1') {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
}

function getSupabaseAnonKey(override?: string): string | null {
  const raw = override ?? process.env.SUPABASE_ANON_KEY ?? process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  return isRealEnv(raw) ? raw.trim() : null;
}

function getSupabaseServiceRoleKey(): string | null {
  const raw = process.env.SUPABASE_SERVICE_ROLE_KEY;
  return isRealEnv(raw) ? raw.trim() : null;
}

export function getSupabaseAuthConfigStatus(): SupabaseAuthConfigStatus {
  const urlConfigured = getSupabaseUrl() !== null;
  const anonKeyConfigured = getSupabaseAnonKey() !== null;
  const serviceRoleConfigured = getSupabaseServiceRoleKey() !== null;
  const configured = urlConfigured && anonKeyConfigured;
  return {
    urlConfigured,
    anonKeyConfigured,
    serviceRoleConfigured,
    configured,
    liveReady: false,
    reason: configured
      ? 'Supabase Auth env values detected; live verification against Supabase project has not been executed.'
      : 'SUPABASE_URL and SUPABASE_ANON_KEY are not configured with real values.',
  };
}

function normalizeSiteIds(value: unknown): readonly string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const cleaned = value
    .filter((entry): entry is string => typeof entry === 'string' && entry.trim().length > 0)
    .map((entry) => entry.trim());
  return cleaned.length > 0 ? cleaned : undefined;
}

export class SupabaseAuthProvider implements AuthenticationProvider {
  readonly providerName = 'supabase_auth';
  readonly persistence = 'durable_persistent' as const;
  readonly distributed = true;

  private readonly baseUrl: string | null;
  private readonly anonKey: string | null;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly membershipResolver?: SupabaseMembershipResolver;

  constructor(options?: {
    supabaseUrl?: string;
    anonKey?: string;
    timeoutMs?: number;
    fetchImpl?: typeof fetch;
    membershipResolver?: SupabaseMembershipResolver;
  }) {
    this.baseUrl = getSupabaseUrl(options?.supabaseUrl);
    this.anonKey = getSupabaseAnonKey(options?.anonKey);
    this.timeoutMs = options?.timeoutMs ?? DEFAULT_SUPABASE_AUTH_TIMEOUT_MS;
    this.fetchImpl = options?.fetchImpl ?? fetch;
    this.membershipResolver = options?.membershipResolver;
  }

  get isConfigured(): boolean {
    return this.baseUrl !== null && this.anonKey !== null;
  }

  async verifyCredential(bearerToken: string): Promise<VerifiedActor> {
    if (!bearerToken || typeof bearerToken !== 'string' || !bearerToken.trim()) {
      throw new AuthenticationError('UNAUTHENTICATED', 'Missing Supabase bearer token.');
    }
    if (!this.baseUrl || !this.anonKey) {
      throw new AuthenticationError(
        'AUTH_NOT_CONFIGURED',
        'Supabase Auth is not configured on this server.',
        503,
      );
    }

    const token = bearerToken.trim();
    if (/\s/.test(token)) {
      throw new AuthenticationError('UNAUTHENTICATED', 'Malformed bearer token.');
    }

    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/auth/v1/user`, {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${token}`,
          apikey: this.anonKey,
          Accept: 'application/json',
        },
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      throw new AuthenticationError(
        'AUTH_NOT_CONFIGURED',
        'Supabase Auth verification endpoint is unreachable or timed out.',
        503,
      );
    }

    if (response.status === 401 || response.status === 403) {
      throw new AuthenticationError('UNAUTHENTICATED', 'Invalid or expired Supabase access token.');
    }
    if (!response.ok) {
      throw new AuthenticationError(
        'AUTH_NOT_CONFIGURED',
        `Supabase Auth verification returned HTTP ${response.status}.`,
        503,
      );
    }

    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      throw new AuthenticationError('UNAUTHENTICATED', 'Unreadable Supabase Auth response.');
    }
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      throw new AuthenticationError('UNAUTHENTICATED', 'Invalid Supabase user payload.');
    }

    const user = payload as Record<string, unknown>;
    const uid = typeof user.id === 'string' && user.id.trim() ? user.id.trim() : null;
    if (!uid) {
      throw new AuthenticationError('UNAUTHENTICATED', 'Supabase user payload missing id.');
    }
    const email = typeof user.email === 'string' && user.email.trim() ? user.email.trim() : null;

    // Authoritative membership resolver takes precedence over JWT claims when wired to Postgres.
    if (this.membershipResolver) {
      let membership: SupabaseMembershipResolution | null;
      try {
        membership = await this.membershipResolver(uid);
      } catch {
        throw new AuthenticationError(
          'AUTH_NOT_CONFIGURED',
          'Authoritative membership verification failed or is unreachable.',
          503,
        );
      }
      if (!membership || !membership.active || !membership.tenantId.trim()) {
        throw new AuthenticationError('UNAUTHENTICATED', 'No active organization membership for actor.');
      }
      return {
        uid,
        email,
        tenantId: membership.tenantId.trim(),
        role: membership.role,
        siteIds: membership.siteIds,
        authSource: 'supabase_jwt',
      };
    }

    // NEVER read user.user_metadata (client-editable) for tenant or role authorization.
    const appMeta =
      user.app_metadata && typeof user.app_metadata === 'object' && !Array.isArray(user.app_metadata)
        ? (user.app_metadata as Record<string, unknown>)
        : null;
    if (!appMeta) {
      throw new AuthenticationError(
        'UNAUTHENTICATED',
        'Verified Supabase user is missing server-managed app_metadata authorization claims.',
      );
    }

    const rawTenant = appMeta.tenant_id ?? appMeta.organization_id;
    const tenantId =
      typeof rawTenant === 'string' && rawTenant.trim() ? rawTenant.trim() : null;
    // Platform admin privilege must NEVER be granted from tenant-scoped site_role claims;
    // use membershipResolver against public.platform_admins for live platform privileges.
    const rawSiteRole = appMeta.site_role;
    const rawRole = appMeta.role;
    const role = fromSiteRole(
      rawSiteRole === 'platform_admin' ? undefined : rawSiteRole,
      rawRole === 'PLATFORM_ADMIN' ? undefined : rawRole,
    );
    if (!tenantId || !role) {
      throw new AuthenticationError(
        'UNAUTHENTICATED',
        'Verified Supabase user is missing required tenant_id/organization_id or role claim.',
      );
    }

    return {
      uid,
      email,
      tenantId,
      role,
      siteIds: normalizeSiteIds(appMeta.site_ids),
      authSource: 'supabase_jwt',
    };
  }

  async signOut(accessToken: string): Promise<{ ok: boolean; status: number }> {
    if (!this.baseUrl || !this.anonKey) {
      throw new AuthenticationError(
        'AUTH_NOT_CONFIGURED',
        'Supabase Auth is not configured on this server.',
        503,
      );
    }
    const response = await this.fetchImpl(`${this.baseUrl}/auth/v1/logout`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${accessToken}`,
        apikey: this.anonKey,
      },
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    return { ok: response.ok, status: response.status };
  }

  async getHealthStatus(): Promise<{ configured: boolean; liveReady: boolean; reason: string }> {
    return {
      configured: this.isConfigured,
      liveReady: false,
      reason: this.isConfigured
        ? 'Supabase Auth REST adapter configured; live cloud verification pending.'
        : 'SUPABASE_URL and SUPABASE_ANON_KEY are not configured.',
    };
  }
}

/**
 * S9-AUTH-01: Authoritative server-side membership resolver backed by Supabase
 * PostgREST using SUPABASE_SERVICE_ROLE_KEY (server-only, never exposed to clients).
 * Resolves platform privileges EXCLUSIVELY from public.platform_admins and
 * tenant/site memberships from public.organization_members & public.site_memberships.
 */
export function createSupabaseMembershipResolver(options?: {
  supabaseUrl?: string;
  serviceRoleKey?: string;
  targetTenantId?: string;
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}): SupabaseMembershipResolver {
  const baseUrl = getSupabaseUrl(options?.supabaseUrl);
  const serviceKey = isRealEnv(options?.serviceRoleKey)
    ? options!.serviceRoleKey!.trim()
    : getSupabaseServiceRoleKey();
  const timeoutMs = options?.timeoutMs ?? DEFAULT_SUPABASE_AUTH_TIMEOUT_MS;
  const doFetch = options?.fetchImpl ?? fetch;

  return async (userId: string): Promise<SupabaseMembershipResolution | null> => {
    if (!baseUrl || !serviceKey) {
      throw new Error('SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for membership resolution.');
    }
    const headers = {
      Authorization: `Bearer ${serviceKey}`,
      apikey: serviceKey,
      Accept: 'application/json',
    };
    const encodedUid = encodeURIComponent(userId);

    // 1. Check separately trusted public.platform_admins table
    const paRes = await doFetch(
      `${baseUrl}/rest/v1/platform_admins?user_id=eq.${encodedUid}&active=eq.true&select=user_id&limit=1`,
      { headers, signal: AbortSignal.timeout(timeoutMs) },
    );
    if (!paRes.ok) {
      throw new Error(`platform_admins lookup failed with HTTP ${paRes.status}.`);
    }
    const paRows = (await paRes.json()) as Array<{ user_id?: string }>;
    const isPlatformAdmin = Array.isArray(paRows) && paRows.length > 0;

    // 2. Check active organization_members row deterministically (AUDIT-NEW-05)
    const orgFilter = options?.targetTenantId
      ? `&organization_id=eq.${encodeURIComponent(options.targetTenantId)}`
      : '';
    const omRes = await doFetch(
      `${baseUrl}/rest/v1/organization_members?user_id=eq.${encodedUid}${orgFilter}&active=eq.true&select=organization_id,role,site_role&order=created_at_utc.asc&limit=1`,
      { headers, signal: AbortSignal.timeout(timeoutMs) },
    );
    if (!omRes.ok) {
      throw new Error(`organization_members lookup failed with HTTP ${omRes.status}.`);
    }
    const omRows = (await omRes.json()) as Array<{
      organization_id?: string;
      role?: string;
      site_role?: string;
    }>;

    if (isPlatformAdmin) {
      const orgId = omRows?.[0]?.organization_id?.trim() || 'platform';
      return { active: true, tenantId: orgId, role: 'PLATFORM_ADMIN' };
    }

    const row = Array.isArray(omRows) ? omRows[0] : undefined;
    if (!row || typeof row.organization_id !== 'string' || !row.organization_id.trim()) {
      return null;
    }

    // Never allow a tenant-table row to grant PLATFORM_ADMIN / platform_admin.
    const safeRole =
      row.role === 'PLATFORM_ADMIN' || row.site_role === 'platform_admin'
        ? null
        : fromSiteRole(row.site_role, row.role);
    if (!safeRole) {
      return null;
    }

    // 3. Load active site_memberships so site-scoped storage/API checks stay live
    const smRes = await doFetch(
      `${baseUrl}/rest/v1/site_memberships?user_id=eq.${encodedUid}&organization_id=eq.${encodeURIComponent(row.organization_id)}&active=eq.true&select=site_id`,
      { headers, signal: AbortSignal.timeout(timeoutMs) },
    );
    if (!smRes.ok) {
      throw new Error(`site_memberships lookup failed with HTTP ${smRes.status}.`);
    }
    const smRows = (await smRes.json()) as Array<{ site_id?: string }>;
    const siteIds = Array.isArray(smRows)
      ? smRows
          .map((r) => (typeof r.site_id === 'string' ? r.site_id.trim() : ''))
          .filter(Boolean)
      : [];

    return {
      active: true,
      tenantId: row.organization_id.trim(),
      role: safeRole,
      siteIds: siteIds.length > 0 ? siteIds : undefined,
    };
  };
}

/**
 * S9-AUTH-01: Durable SessionRevocationStore backed by Supabase PostgreSQL
 * table public.revoked_sessions (service-role only, zero extra SDK installs).
 * Fails closed (throws) when unconfigured or unreachable so revoked sessions
 * cannot bypass checks silently.
 */
export class SupabaseSessionRevocationStore implements SessionRevocationStore {
  readonly providerName = 'supabase_revoked_sessions';
  readonly persistence = 'durable_persistent' as const;
  readonly distributed = true;

  private readonly baseUrl: string | null;
  private readonly serviceKey: string | null;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;

  constructor(options?: {
    supabaseUrl?: string;
    serviceRoleKey?: string;
    timeoutMs?: number;
    fetchImpl?: typeof fetch;
  }) {
    this.baseUrl = getSupabaseUrl(options?.supabaseUrl);
    this.serviceKey = isRealEnv(options?.serviceRoleKey)
      ? options!.serviceRoleKey!.trim()
      : getSupabaseServiceRoleKey();
    this.timeoutMs = options?.timeoutMs ?? DEFAULT_SUPABASE_AUTH_TIMEOUT_MS;
    this.fetchImpl = options?.fetchImpl ?? fetch;
  }

  get isConfigured(): boolean {
    return this.baseUrl !== null && this.serviceKey !== null;
  }

  async revoke(jti: string, expiresAtUnixSeconds: number): Promise<void> {
    if (!this.baseUrl || !this.serviceKey) {
      throw new Error('SupabaseSessionRevocationStore is not configured.');
    }
    if (!jti.trim() || !Number.isInteger(expiresAtUnixSeconds)) {
      throw new Error('jti must be non-empty and expiresAtUnixSeconds must be an integer.');
    }
    const res = await this.fetchImpl(`${this.baseUrl}/rest/v1/revoked_sessions`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${this.serviceKey}`,
        apikey: this.serviceKey,
        'Content-Type': 'application/json',
        Prefer: 'resolution=merge-duplicates',
      },
      body: JSON.stringify({
        jti: jti.trim(),
        expires_at_utc: new Date(expiresAtUnixSeconds * 1000).toISOString(),
      }),
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    if (!res.ok) {
      throw new Error(`Session revocation write failed with HTTP ${res.status}.`);
    }
  }

  async isRevoked(jti: string, nowUnixSeconds?: number): Promise<boolean> {
    if (!this.baseUrl || !this.serviceKey) {
      throw new Error('SupabaseSessionRevocationStore is not configured.');
    }
    const nowIso = new Date((nowUnixSeconds ?? Math.floor(Date.now() / 1000)) * 1000).toISOString();
    const res = await this.fetchImpl(
      `${this.baseUrl}/rest/v1/revoked_sessions?jti=eq.${encodeURIComponent(jti.trim())}&expires_at_utc=gt.${encodeURIComponent(nowIso)}&select=jti&limit=1`,
      {
        headers: {
          Authorization: `Bearer ${this.serviceKey}`,
          apikey: this.serviceKey,
          Accept: 'application/json',
        },
        signal: AbortSignal.timeout(this.timeoutMs),
      },
    );
    if (!res.ok) {
      throw new Error(`Session revocation lookup failed with HTTP ${res.status}.`);
    }
    const rows = (await res.json()) as Array<{ jti?: string }>;
    return Array.isArray(rows) && rows.length > 0;
  }
}
