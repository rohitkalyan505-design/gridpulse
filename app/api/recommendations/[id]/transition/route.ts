import { NextResponse } from 'next/server';
import { HttpError, toSafeErrorPayload } from '@/lib/api/errors';
import { InMemoryRateLimiter } from '@/lib/api/rate-limit';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { requireTenantAccess } from '@/lib/permissions/roles';
import {
  parseTransitionRequest,
  validateRecommendationId,
  ValidationError,
} from '@/lib/validation/schemas';
import { transitionRecommendationState } from '@/services/alerts/workflow';

const limiter = new InMemoryRateLimiter({ maxRequests: 60, windowMs: 60_000 });

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> },
) {
  try {
    const actor = await verifyRequestActor(request);
    const rate = limiter.check(`${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      throw new HttpError(429, 'RATE_LIMITED', 'Too many workflow transition requests.');
    }

    const { id } = await context.params;
    const validId = validateRecommendationId(id);
    const url = new URL(request.url);
    const targetTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, targetTenant);

    // M-01B: Reject malformed or empty JSON request bodies safely with HTTP 400
    let rawBody: unknown;
    try {
      const text = await request.text();
      if (!text.trim()) {
        throw new ValidationError('Request body must be a non-empty JSON object.');
      }
      rawBody = JSON.parse(text);
    } catch (err) {
      if (err instanceof ValidationError) throw err;
      throw new ValidationError('Malformed JSON request body.');
    }

    const parsed = parseTransitionRequest(rawBody);
    const result = await transitionRecommendationState({
      repo: getOperationalRepository(),
      actor,
      tenantId: targetTenant,
      recommendationId: validId,
      request: parsed,
    });

    return NextResponse.json({
      ok: true,
      idempotentReplay: result.idempotentReplay,
      recommendation: result.recommendation,
      audit: result.audit,
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
