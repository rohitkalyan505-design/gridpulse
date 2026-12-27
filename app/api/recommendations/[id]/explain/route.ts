import { NextResponse } from 'next/server';
import { enforceSameOriginCsrf } from '@/lib/api/csrf';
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
import { generateGroundedExplanation } from '@/services/ai/explanation';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 180, windowMs: 60_000 });
const explainLimiter = new InMemoryRateLimiter({ maxRequests: 60, windowMs: 60_000 });

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> },
) {
  try {
    enforceSameOriginCsrf(request);
    const preRate = preAuthLimiter.check(`pre-explain:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many explanation requests.');
    }

    const actor = await verifyRequestActor(request);
    const rate = explainLimiter.check(`explain:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many explanation requests for this account.');
    }
    requirePermission(actor, 'ai:explain');
    const { id } = await context.params;
    const validId = validateRecommendationId(id);
    const url = new URL(request.url);
    const targetTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, targetTenant);

    const repo = getOperationalRepository();
    const rec = await repo.getRecommendation(targetTenant, validId);
    if (!rec) {
      throw new HttpError(404, 'NOT_FOUND', 'Recommendation not found for this tenant.');
    }

    // Stage 5.11 M-03 safety lock: customer-facing API MUST ALWAYS use deterministic
    // template explanations. User-supplied body/query/header/cookie flags cannot enable
    // external free-text LLM output (regex validation cannot guarantee semantic safety).
    const explanation = await generateGroundedExplanation(rec, { allowExternal: false });
    return NextResponse.json({ ok: true, explanation });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
