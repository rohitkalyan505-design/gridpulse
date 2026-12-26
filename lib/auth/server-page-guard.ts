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
  verifySignedSessionToken,
} from '@/lib/auth/session';
import type { VerifiedActor } from '@/lib/permissions/roles';

export type ServerPageSessionResult =
  | { authenticated: true; actor: VerifiedActor }
  | { authenticated: false; code: string; message: string };

export async function getServerPageSession(): Promise<ServerPageSessionResult> {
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
    const actor = verifySignedSessionToken(token, { secret });
    return { authenticated: true, actor };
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
