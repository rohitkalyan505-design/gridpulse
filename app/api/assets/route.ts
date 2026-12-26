import { NextResponse } from 'next/server';
import { toSafeErrorPayload } from '@/lib/api/errors';
import { verifyRequestActor } from '@/lib/auth/session';
import { getOperationalRepository } from '@/lib/firebase/runtime-store';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';

export async function GET(request: Request) {
  try {
    const actor = await verifyRequestActor(request);
    requirePermission(actor, 'asset:read');
    const url = new URL(request.url);
    const requestedTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, requestedTenant);

    const repo = getOperationalRepository();
    const assets = await repo.listAssets(requestedTenant);
    return NextResponse.json({
      ok: true,
      tenantId: requestedTenant,
      persistence: { backend: repo.backendName, persistent: repo.isPersistent },
      assets,
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}
