import { NextResponse } from 'next/server';
import { toSafeErrorPayload } from '@/lib/api/errors';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { getAuthSubsystemStatus, verifyRequestActor } from '@/lib/auth/session';
import { getPersistenceStatus } from '@/lib/firebase/runtime-store';
import { emitStructuredLog, extractOrCreateRequestId } from '@/lib/observability/logger';
import { AuthorizationError, requirePermission } from '@/lib/permissions/roles';
import { getSupabaseStorageStatus } from '@/lib/supabase/storage';
import { getResendConfigStatus } from '@/services/alerts/resend';
import { getTelegramConfigStatus } from '@/services/alerts/telegram';
import { getAiProviderStatus } from '@/services/ai/explanation';
import { getScientificBridgeStatus } from '@/services/analytics/pipeline-client';
import { getIntegrationInventory } from '@/services/integrations/boundaries';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 120, windowMs: 60_000 });
const statusLimiter = new InMemoryRateLimiter({ maxRequests: 30, windowMs: 60_000 });

/**
 * Administrative diagnostics endpoint (Stage 6.1 / M-02 Hardened).
 * Restricted strictly to verified PLATFORM_ADMIN actors so unauthenticated callers
 * cannot enumerate environment names, integration status, or configuration flags.
 */
export async function GET(request: Request) {
  const requestId = extractOrCreateRequestId(request);
  try {
    const preRate = preAuthLimiter.check(`pre-status:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many administrative status requests.', { requestId, route: '/api/status' });
    }

    const actor = await verifyRequestActor(request);
    requirePermission(actor, 'tenant:manage');
    if (actor.role !== 'PLATFORM_ADMIN') {
      throw new AuthorizationError(
        'FORBIDDEN',
        'Administrative diagnostics require PLATFORM_ADMIN privileges.',
      );
    }
    const rate = statusLimiter.check(`status:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many administrative status requests for this account.', { requestId, route: '/api/status' });
    }

    const auth = getAuthSubsystemStatus();
    const persistence = getPersistenceStatus();
    const storage = getSupabaseStorageStatus();
    const telegram = getTelegramConfigStatus();
    const resend = getResendConfigStatus();
    const ai = getAiProviderStatus();
    const bridge = getScientificBridgeStatus();
    const integrations = getIntegrationInventory({
      firebaseAdminConfigured: auth.firebaseAdminConfigured,
      supabaseStorageConfigured: storage.configured,
      supabaseAuthConfigured: auth.supabaseAuthConfigured,
      telegramConfigured: telegram.configured,
      resendConfigured: resend.configured,
      groqConfigured: ai.groqConfigured,
      geminiConfigured: ai.geminiConfigured,
      scientificServiceConfigured: bridge.configured,
    });

    return NextResponse.json(
      {
        ok: true,
        service: 'gridpulse-web',
        environment: process.env.NEXT_PUBLIC_APP_ENV ?? 'development',
        auth,
        persistence,
        storage,
        notifications: { telegram, resend },
        ai,
        scientificBridge: { configured: bridge.configured },
        integrations,
      },
      { headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog(safe.status >= 500 ? 'error' : 'warn', 'admin.status.failed', {
      requestId,
      route: '/api/status',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}
