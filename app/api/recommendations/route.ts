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
import { emitStructuredLog, extractOrCreateRequestId } from '@/lib/observability/logger';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';
import { isWorkflowState, ValidationError } from '@/lib/validation/schemas';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 300, windowMs: 60_000 });
const recsLimiter = new InMemoryRateLimiter({ maxRequests: 120, windowMs: 60_000 });

export async function GET(request: Request) {
  const requestId = extractOrCreateRequestId(request);
  try {
    const preRate = preAuthLimiter.check(`pre-recs:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many recommendation listing requests.', { requestId, route: '/api/recommendations' });
    }

    const actor = await verifyRequestActor(request);
    const rate = recsLimiter.check(`recs:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many recommendation listing requests for this account.', { requestId, route: '/api/recommendations' });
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
    const rawPriority = url.searchParams.get('priority');
    const ALLOWED_PRIORITIES = new Set(['INFO', 'LOW', 'MEDIUM', 'HIGH', 'URGENT']);
    if (rawPriority !== null && !ALLOWED_PRIORITIES.has(rawPriority)) {
      throw new ValidationError(`Invalid priority filter: '${rawPriority}'.`);
    }
    const page = parsePageRequest(url.searchParams);

    const repo = getOperationalRepository();
    const fetched = await repo.listRecommendations(requestedTenant, {
      assetId,
      state: rawState ?? undefined,
    });
    const allRecommendations =
      rawPriority !== null ? fetched.filter((r) => r.priority === rawPriority) : fetched;
    const paged = paginateArray(allRecommendations, page);
    return NextResponse.json(
      {
        ok: true,
        tenantId: requestedTenant,
        total: paged.pagination.total,
        recommendations: paged.items,
        pagination: paged.pagination,
      },
      { headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog(safe.status >= 500 ? 'error' : 'warn', 'recommendations.list.failed', {
      requestId,
      route: '/api/recommendations',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}
