/**
 * GridPulse — Server Component Page Authentication Guard (Stage 5.9, M-05)
 *
 * Uses the exact same Node HMAC verification boundary as API routes (never
 * Edge middleware without crypto support, never client-only hiding).
 * API routes still enforce auth/RBAC/tenant checks independently.
 */

import { cookies } from 'next/headers';
import {
  AuthenticationError,
  SESSION_COOKIE_NAME,
  verifySignedSessionWithClaims,
} from '@/lib/auth/session';
import { getSupabaseAuthConfigStatus, SupabaseSessionRevocationStore } from '@/lib/supabase/auth';
import type { SessionRevocationStore } from '@/lib/ports/contracts';
import type { VerifiedActor } from '@/lib/permissions/roles';

export type ServerPageSessionResult =
  | { authenticated: true; actor: VerifiedActor }
  | { authenticated: false; code: string; message: string };

export async function getServerPageSession(options?: {
  revocationStore?: SessionRevocationStore;
}): Promise<ServerPageSessionResult> {
  const cookieStore = await cookies();
  const token = cookieStore.get(SESSION_COOKIE_NAME)?.value;
  if (!token) {
    return {
      authenticated: false,
      code: 'UNAUTHENTICATED',
      message:
        'Sign in with a verified server session to access tenant operational records.',
    };
  }

  const secret = process.env.GRIDPULSE_SESSION_SECRET;
  if (!secret || secret.length < 32) {
    return {
      authenticated: false,
      code: 'AUTH_NOT_CONFIGURED',
      message:
        'Server session verification is not configured (missing GRIDPULSE_SESSION_SECRET / Firebase Admin SDK).',
    };
  }

  try {
    const verified = verifySignedSessionWithClaims(token, { secret, requireJti: true });
    const revocationStore =
      options?.revocationStore ??
      (getSupabaseAuthConfigStatus().serviceRoleConfigured
        ? new SupabaseSessionRevocationStore()
        : undefined);
    if (revocationStore) {
      if (!verified.jti) {
        return {
          authenticated: false,
          code: 'UNAUTHENTICATED',
          message: 'Missing required session jti claim.',
        };
      }
      let revoked: boolean;
      try {
        revoked = await revocationStore.isRevoked(verified.jti);
      } catch {
        return {
          authenticated: false,
          code: 'AUTH_NOT_CONFIGURED',
          message: 'Session revocation store is unreachable (fail closed).',
        };
      }
      if (revoked) {
        return {
          authenticated: false,
          code: 'SESSION_EXPIRED',
          message: 'Session token has been revoked.',
        };
      }
    }
    return { authenticated: true, actor: verified.actor };
  } catch (err) {
    if (err instanceof AuthenticationError) {
      return { authenticated: false, code: err.code, message: err.message };
    }
    return {
      authenticated: false,
      code: 'UNAUTHENTICATED',
      message: 'Session could not be verified safely.',
    };
  }
}
