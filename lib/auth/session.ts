/**
 * GridPulse — Server-Side Authentication & Session Verification (Stage 5.5 / 5.9)
 *
 * Security Rules:
 * - Never trust client-supplied user IDs, roles, or tenant IDs.
 * - Malformed cookies (including invalid URI percent-encoding) fail cleanly with 401.
 * - Signed session tokens enforce strict finite iat/exp timestamps (60s future tolerance,
 *   exp > iat, exp > now) and constant-time HMAC-SHA256 verification.
 * - I-02: liveAuthReady remains false until firebase-admin SDK is installed AND real
 *   service-account credentials are supplied and verified.
 */

import crypto from 'node:crypto';
import { getFirebaseConfigStatus } from '@/lib/firebase/config';
import {
  createSupabaseMembershipResolver,
  getSupabaseAuthConfigStatus,
  SupabaseAuthProvider,
  SupabaseSessionRevocationStore,
} from '@/lib/supabase/auth';
import type { SessionRevocationStore } from '@/lib/ports/contracts';
import { isUserRole, type VerifiedActor, type UserRole } from '@/lib/permissions/roles';

export const SESSION_COOKIE_NAME = 'gp_session';
export const MAX_FUTURE_IAT_SKEW_SECONDS = 60;
const SAFE_JTI_RE = /^[A-Za-z0-9._:-]{8,128}$/;

export class AuthenticationError extends Error {
  readonly code: 'UNAUTHENTICATED' | 'AUTH_NOT_CONFIGURED' | 'SESSION_EXPIRED';
  readonly status: number;

  constructor(
    code: 'UNAUTHENTICATED' | 'AUTH_NOT_CONFIGURED' | 'SESSION_EXPIRED',
    message: string,
    status = 401,
  ) {
    super(message);
    this.name = 'AuthenticationError';
    this.code = code;
    this.status = status;
  }
}

export interface SignedSessionPayload {
  uid: string;
  email: string | null;
  tenantId: string;
  role: UserRole;
  jti?: string; // unique token ID for server-side revocation (S9-AUTH-01)
  iat: number; // unix seconds
  exp: number; // unix seconds
}

function getSessionSecret(): string | null {
  const secret = process.env.GRIDPULSE_SESSION_SECRET;
  if (!secret || secret.length < 32) return null;
  return secret;
}

function signPayloadB64(payloadB64: string, secret: string): string {
  return crypto.createHmac('sha256', secret).update(payloadB64).digest('base64url');
}

export function createSignedSessionToken(
  payload: Omit<SignedSessionPayload, 'iat' | 'exp'>,
  options: { secret: string; nowSeconds?: number; ttlSeconds?: number },
): string {
  if (!options.secret || options.secret.length < 32) {
    throw new Error('Session signing secret must be at least 32 characters.');
  }
  const now = options.nowSeconds ?? Math.floor(Date.now() / 1000);
  const ttl = options.ttlSeconds ?? 3600;
  if (!Number.isFinite(now) || !Number.isFinite(ttl) || ttl <= 0) {
    throw new Error('Session timestamps must be finite and ttlSeconds must be strictly positive.');
  }
  const jti = payload.jti ?? crypto.randomUUID();
  if (typeof jti !== 'string' || !SAFE_JTI_RE.test(jti)) {
    throw new Error('Session jti must match [A-Za-z0-9._:-]{8,128}.');
  }
  const full: SignedSessionPayload = {
    uid: payload.uid,
    email: payload.email,
    tenantId: payload.tenantId,
    role: payload.role,
    jti,
    iat: now,
    exp: now + ttl,
  };
  const body = Buffer.from(JSON.stringify(full), 'utf8').toString('base64url');
  const sig = signPayloadB64(body, options.secret);
  return `${body}.${sig}`;
}

export interface VerifiedSignedSession {
  actor: VerifiedActor;
  jti: string | null;
}

export function verifySignedSessionWithClaims(
  token: string | undefined | null,
  options: { secret: string; nowSeconds?: number; requireJti?: boolean },
): VerifiedSignedSession {
  if (!token || typeof token !== 'string') {
    throw new AuthenticationError('UNAUTHENTICATED', 'Missing session token.');
  }
  const parts = token.split('.');
  if (parts.length !== 2 || !parts[0] || !parts[1]) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Malformed session token.');
  }
  const [body, suppliedSig] = parts;
  const expectedSig = signPayloadB64(body, options.secret);
  const a = Buffer.from(suppliedSig, 'utf8');
  const b = Buffer.from(expectedSig, 'utf8');
  if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Invalid session signature.');
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(body, 'base64url').toString('utf8'));
  } catch {
    throw new AuthenticationError('UNAUTHENTICATED', 'Unreadable session payload.');
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Invalid session payload.');
  }
  const p = parsed as Record<string, unknown>;
  if (
    typeof p.uid !== 'string' ||
    !p.uid.trim() ||
    typeof p.tenantId !== 'string' ||
    !p.tenantId.trim() ||
    !isUserRole(p.role)
  ) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Incomplete session claims.');
  }

  // AUDIT-NEW-01: Strictly validate jti whenever present, and fail closed when required.
  let verifiedJti: string | null = null;
  if (p.jti !== undefined) {
    if (typeof p.jti !== 'string' || !SAFE_JTI_RE.test(p.jti)) {
      throw new AuthenticationError('UNAUTHENTICATED', 'Malformed session jti claim.');
    }
    verifiedJti = p.jti;
  } else if (options.requireJti) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Missing required session jti claim.');
  }

  // M-06 / SEC-07: Strict finite integer iat/exp checks (reject bool, string, floats, NaN, Inf, future iat, exp <= iat)
  if (
    typeof p.iat !== 'number' ||
    !Number.isInteger(p.iat) ||
    typeof p.exp !== 'number' ||
    !Number.isInteger(p.exp)
  ) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Invalid session timestamp claims.');
  }
  const now = options.nowSeconds ?? Math.floor(Date.now() / 1000);
  if (p.iat > now + MAX_FUTURE_IAT_SKEW_SECONDS) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Session issued-at timestamp is in the future.');
  }
  if (p.exp <= p.iat) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Session expiry must be after issued-at.');
  }
  if (p.exp <= now) {
    throw new AuthenticationError('SESSION_EXPIRED', 'Session has expired.');
  }

  return {
    actor: {
      uid: p.uid,
      email: typeof p.email === 'string' ? p.email : null,
      tenantId: p.tenantId,
      role: p.role,
      authSource: 'hmac_session_cookie',
    },
    jti: verifiedJti,
  };
}

export function verifySignedSessionToken(
  token: string | undefined | null,
  options: { secret: string; nowSeconds?: number; requireJti?: boolean },
): VerifiedActor {
  return verifySignedSessionWithClaims(token, options).actor;
}

export function extractSignedSessionJti(token: string): string | null {
  const parts = token.split('.');
  if (parts.length !== 2 || !parts[0]) return null;
  try {
    const parsed = JSON.parse(Buffer.from(parts[0], 'base64url').toString('utf8')) as {
      jti?: unknown;
    };
    return typeof parsed.jti === 'string' && SAFE_JTI_RE.test(parsed.jti) ? parsed.jti : null;
  } catch {
    return null;
  }
}

export async function verifyFirebaseIdTokenBoundary(
  bearerToken: string | undefined | null,
): Promise<VerifiedActor> {
  if (!bearerToken) {
    throw new AuthenticationError('UNAUTHENTICATED', 'Missing bearer token.');
  }
  const fb = getFirebaseConfigStatus();
  if (!fb.adminConfigured) {
    throw new AuthenticationError(
      'AUTH_NOT_CONFIGURED',
      'Firebase Admin verification is not configured on this server (missing real service-account credentials and firebase-admin SDK).',
      503,
    );
  }
  throw new AuthenticationError(
    'AUTH_NOT_CONFIGURED',
    'firebase-admin SDK package is not installed; install firebase-admin to verify live Firebase ID tokens.',
    503,
  );
}

/**
 * M-01A: Safely parses and URI-decodes cookie values without allowing URIError to escape.
 */
export function parseCookieHeader(cookieHeader: string | null, name: string): string | null {
  if (!cookieHeader) return null;
  for (const part of cookieHeader.split(';')) {
    const idx = part.indexOf('=');
    if (idx <= 0) continue;
    const key = part.slice(0, idx).trim();
    if (key !== name) continue;
    const rawValue = part.slice(idx + 1).trim();
    try {
      return decodeURIComponent(rawValue);
    } catch {
      throw new AuthenticationError('UNAUTHENTICATED', 'Malformed session cookie encoding.');
    }
  }
  return null;
}

export async function verifyRequestActor(
  request: Request,
  options?: {
    revocationStore?: SessionRevocationStore;
    membershipResolver?: Parameters<typeof SupabaseAuthProvider.prototype.verifyCredential> extends never
      ? never
      : import('@/lib/supabase/auth').SupabaseMembershipResolver;
  },
): Promise<VerifiedActor> {
  const authHeader = request.headers.get('authorization');
  if (authHeader && authHeader.toLowerCase().startsWith('bearer ')) {
    const token = authHeader.slice(7).trim();
    const supa = getSupabaseAuthConfigStatus();
    if (supa.configured) {
      if (!supa.serviceRoleConfigured && !options?.membershipResolver) {
        throw new AuthenticationError(
          'AUTH_NOT_CONFIGURED',
          'SUPABASE_SERVICE_ROLE_KEY is required for authoritative membership verification (fail closed).',
          503,
        );
      }
      const resolver = options?.membershipResolver ?? createSupabaseMembershipResolver();
      return new SupabaseAuthProvider({ membershipResolver: resolver }).verifyCredential(token);
    }
    return verifyFirebaseIdTokenBoundary(token);
  }
  const secret = getSessionSecret();
  const cookieToken = parseCookieHeader(request.headers.get('cookie'), SESSION_COOKIE_NAME);
  if (cookieToken) {
    if (!secret) {
      throw new AuthenticationError(
        'AUTH_NOT_CONFIGURED',
        'GRIDPULSE_SESSION_SECRET is not configured on the server.',
        503,
      );
    }
    // AUDIT-NEW-01: Bind revocation lookup strictly to the cryptographically verified jti
    // and fail closed when jti is missing, malformed, or revocation store is unavailable.
    const verified = verifySignedSessionWithClaims(cookieToken, { secret, requireJti: true });
    const revocationStore =
      options?.revocationStore ??
      (getSupabaseAuthConfigStatus().serviceRoleConfigured
        ? new SupabaseSessionRevocationStore()
        : undefined);
    if (revocationStore) {
      if (!verified.jti) {
        throw new AuthenticationError('UNAUTHENTICATED', 'Missing required session jti claim.');
      }
      let revoked: boolean;
      try {
        revoked = await revocationStore.isRevoked(verified.jti);
      } catch {
        throw new AuthenticationError(
          'AUTH_NOT_CONFIGURED',
          'Session revocation store is unreachable (fail closed).',
          503,
        );
      }
      if (revoked) {
        throw new AuthenticationError('SESSION_EXPIRED', 'Session token has been revoked.');
      }
    }
    return verified.actor;
  }
  throw new AuthenticationError('UNAUTHENTICATED', 'Authentication required.');
}

export function getAuthSubsystemStatus(): {
  firebaseClientConfigured: boolean;
  firebaseAdminConfigured: boolean;
  supabaseAuthConfigured: boolean;
  supabaseAuthLiveReady: boolean;
  hmacSessionConfigured: boolean;
  liveAuthReady: boolean;
  liveAuthReadinessReason: string;
} {
  const fb = getFirebaseConfigStatus();
  const supa = getSupabaseAuthConfigStatus();
  const hmacSessionConfigured = getSessionSecret() !== null;
  // liveAuthReady stays false until cloud verification is completed against the real Supabase project.
  return {
    firebaseClientConfigured: fb.clientConfigured,
    firebaseAdminConfigured: fb.adminConfigured,
    supabaseAuthConfigured: supa.configured,
    supabaseAuthLiveReady: supa.liveReady,
    hmacSessionConfigured,
    liveAuthReady: false,
    liveAuthReadinessReason: supa.configured
      ? supa.reason
      : fb.adminConfigured
        ? 'firebase-admin SDK package is not installed.'
        : 'Supabase Auth credentials (founder-approved target) are not yet configured.',
  };
}
