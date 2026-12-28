import { NextResponse } from 'next/server';
import { DEFAULT_JSON_BODY_MAX_BYTES, readBoundedJsonBody } from '@/lib/api/body-limit';
import { enforceSameOriginCsrf } from '@/lib/api/csrf';
import { toSafeErrorPayload } from '@/lib/api/errors';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { emitStructuredLog, extractOrCreateRequestId } from '@/lib/observability/logger';
import { requireTenantAccess } from '@/lib/permissions/roles';
import {
  parseTransitionRequest,
  validateRecommendationId,
} from '@/lib/validation/schemas';
import { transitionRecommendationState } from '@/services/alerts/workflow';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 180, windowMs: 60_000 });
const limiter = new InMemoryRateLimiter({ maxRequests: 60, windowMs: 60_000 });

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> },
) {
  const requestId = extractOrCreateRequestId(request);
  try {
    enforceSameOriginCsrf(request);
    const preRate = preAuthLimiter.check(`pre-transition:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many workflow transition requests.', { requestId, route: '/api/recommendations/[id]/transition' });
    }

    const actor = await verifyRequestActor(request);
    const rate = limiter.check(`transition:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many workflow transition requests for this account.', { requestId, route: '/api/recommendations/[id]/transition' });
    }

    const { id } = await context.params;
    const validId = validateRecommendationId(id);
    const url = new URL(request.url);
    const targetTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, targetTenant);

    // M-01B / SEC-03: Bounded UTF-8 JSON body reader (max 64 KiB)
    const rawBody = await readBoundedJsonBody(request, DEFAULT_JSON_BODY_MAX_BYTES);

    const parsed = parseTransitionRequest(rawBody);
    const result = await transitionRecommendationState({
      repo: getOperationalRepository(),
      actor,
      tenantId: targetTenant,
      recommendationId: validId,
      request: parsed,
    });

    emitStructuredLog('info', 'recommendation.transition', {
      requestId,
      tenantId: targetTenant,
      route: '/api/recommendations/[id]/transition',
      status: 200,
      metadata: { idempotentReplay: result.idempotentReplay, newState: result.recommendation.workflowState },
    });

    return NextResponse.json(
      {
        ok: true,
        idempotentReplay: result.idempotentReplay,
        recommendation: result.recommendation,
        audit: result.audit,
      },
      { headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog(safe.status >= 500 ? 'error' : 'warn', 'recommendation.transition.failed', {
      requestId,
      route: '/api/recommendations/[id]/transition',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}
