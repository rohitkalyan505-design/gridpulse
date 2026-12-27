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

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 300, windowMs: 60_000 });
const assetsLimiter = new InMemoryRateLimiter({ maxRequests: 120, windowMs: 60_000 });

export async function GET(request: Request) {
  try {
    const preRate = preAuthLimiter.check(`pre-assets:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many asset listing requests.');
    }

    const actor = await verifyRequestActor(request);
    const rate = assetsLimiter.check(`assets:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many asset listing requests for this account.');
    }
    requirePermission(actor, 'asset:read');
    const url = new URL(request.url);
    const requestedTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, requestedTenant);
    const page = parsePageRequest(url.searchParams);

    const repo = getOperationalRepository();
    const allAssets = await repo.listAssets(requestedTenant);
    const paged = paginateArray(allAssets, page);
    return NextResponse.json({
      ok: true,
      tenantId: requestedTenant,
      total: paged.pagination.total,
      persistence: { backend: repo.backendName, persistent: repo.isPersistent },
      assets: paged.items,
      pagination: paged.pagination,
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
