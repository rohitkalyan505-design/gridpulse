import { NextResponse } from 'next/server';
import { toSafeErrorPayload } from '@/lib/api/errors';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';
import { isWorkflowState, ValidationError } from '@/lib/validation/schemas';

export async function GET(request: Request) {
  try {
    const actor = await verifyRequestActor(request);
    requirePermission(actor, 'recommendation:read');
    const url = new URL(request.url);
    const requestedTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, requestedTenant);

    const assetId = url.searchParams.get('assetId') ?? undefined;
    const rawState = url.searchParams.get('state');
    if (rawState !== null && !isWorkflowState(rawState)) {
      throw new ValidationError(`Invalid workflow state filter: '${rawState}'.`);
    }

    const repo = getOperationalRepository();
    const recommendations = await repo.listRecommendations(requestedTenant, {
      assetId,
      state: rawState ?? undefined,
    });
    return NextResponse.json({
      ok: true,
      tenantId: requestedTenant,
      total: recommendations.length,
      recommendations,
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
