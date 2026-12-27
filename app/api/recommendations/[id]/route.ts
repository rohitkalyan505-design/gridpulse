import { NextResponse } from 'next/server';
import { HttpError, toSafeErrorPayload } from '@/lib/api/errors';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';
import { validateRecommendationId } from '@/lib/validation/schemas';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 300, windowMs: 60_000 });
const detailLimiter = new InMemoryRateLimiter({ maxRequests: 120, windowMs: 60_000 });

export async function GET(
  request: Request,
  context: { params: Promise<{ id: string }> },
) {
  try {
    const preRate = preAuthLimiter.check(`pre-rec-detail:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many recommendation detail requests.');
    }

    const actor = await verifyRequestActor(request);
    const rate = detailLimiter.check(`rec-detail:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many recommendation detail requests for this account.');
    }
    requirePermission(actor, 'recommendation:read');
    const { id } = await context.params;
    const validId = validateRecommendationId(id);
    const url = new URL(request.url);
    const requestedTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, requestedTenant);

    const repo = getOperationalRepository();
    const rec = await repo.getRecommendation(requestedTenant, validId);
    if (!rec) {
      throw new HttpError(404, 'NOT_FOUND', 'Recommendation not found for this tenant.');
    }
    const transitions = await repo.listTransitions(requestedTenant, validId);
    return NextResponse.json({
      ok: true,
      recommendation: rec,
      transitions,
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
