import { NextResponse } from 'next/server';
import { toSafeErrorPayload } from '@/lib/api/errors';
import { paginateArray, parsePageRequest } from '@/lib/api/pagination';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';
import { isWorkflowState, ValidationError } from '@/lib/validation/schemas';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 300, windowMs: 60_000 });
const recsLimiter = new InMemoryRateLimiter({ maxRequests: 120, windowMs: 60_000 });

export async function GET(request: Request) {
  try {
    const preRate = preAuthLimiter.check(`pre-recs:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many recommendation listing requests.');
    }

    const actor = await verifyRequestActor(request);
    const rate = recsLimiter.check(`recs:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many recommendation listing requests for this account.');
    }
    requirePermission(actor, 'recommendation:read');
    const url = new URL(request.url);
    const requestedTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, requestedTenant);

    const assetId = url.searchParams.get('assetId') ?? undefined;
    const rawState = url.searchParams.get('state');
    if (rawState !== null && !isWorkflowState(rawState)) {
      throw new ValidationError(`Invalid workflow state filter: '${rawState}'.`);
    }
    const page = parsePageRequest(url.searchParams);

    const repo = getOperationalRepository();
    const allRecommendations = await repo.listRecommendations(requestedTenant, {
      assetId,
      state: rawState ?? undefined,
    });
    const paged = paginateArray(allRecommendations, page);
    return NextResponse.json({
      ok: true,
      tenantId: requestedTenant,
      total: paged.pagination.total,
      recommendations: paged.items,
      pagination: paged.pagination,
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
