import { NextResponse } from 'next/server';
import { HttpError, toSafeErrorPayload } from '@/lib/api/errors';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { emitStructuredLog, extractOrCreateRequestId } from '@/lib/observability/logger';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';
import { validateAssetId } from '@/lib/validation/schemas';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 300, windowMs: 60_000 });
const assetDetailLimiter = new InMemoryRateLimiter({ maxRequests: 120, windowMs: 60_000 });

export async function GET(
  request: Request,
  context: { params: Promise<{ id: string }> },
) {
  const requestId = extractOrCreateRequestId(request);
  try {
    // M-02: Lightweight pre-auth throttling runs BEFORE authentication parsing.
    const preRate = preAuthLimiter.check(`pre-asset-detail:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many asset detail requests.', { requestId, route: '/api/assets/[id]' });
    }

    const actor = await verifyRequestActor(request);
    const rate = assetDetailLimiter.check(`asset-detail:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many asset detail requests for this account.', { requestId, route: '/api/assets/[id]' });
    }

    requirePermission(actor, 'asset:read');
    const { id } = await context.params;
    const validId = validateAssetId(id);

    const url = new URL(request.url);
    const requestedTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, requestedTenant);

    const repo = getOperationalRepository();
    const asset = await repo.getAsset(requestedTenant, validId);
    if (!asset) {
      // Uniform 404 for nonexistent or other-tenant asset IDs under caller's tenant scope
      // (avoids existence leaks across tenants).
      throw new HttpError(404, 'NOT_FOUND', 'Asset not found for this tenant.');
    }

    return NextResponse.json(
      {
        ok: true,
        tenantId: requestedTenant,
        persistence: { backend: repo.backendName, persistent: repo.isPersistent },
        asset,
      },
      { headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog(safe.status >= 500 ? 'error' : 'warn', 'assets.detail.failed', {
      requestId,
      route: '/api/assets/[id]',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}
