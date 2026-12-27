import { AppShell } from '@/components/domain/app-shell';
import { AssetDetailView } from '@/components/domain/asset-detail-view';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';
import { validateAssetId, ValidationError } from '@/lib/validation/schemas';

export const dynamic = 'force-dynamic';

export default async function AssetDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let validAssetId: string | null = null;
  let validationMessage = 'Invalid asset identifier.';
  try {
    validAssetId = validateAssetId(id);
  } catch (err) {
    if (err instanceof ValidationError) {
      validationMessage = err.message;
    }
  }

  const session = await getServerPageSession();
  return (
    <AppShell
      title={validAssetId ? `Transformer Detail: ${validAssetId}` : 'Invalid Asset Identifier'}
      subtitle="Evidence-separated nameplate specs, electrical metrics, thermal model references, anomalies, and recommendations."
    >
      {!session.authenticated ? (
        <EmptyStatePanel
          kind="unauthenticated"
          title={session.code === 'SESSION_EXPIRED' ? 'Session Expired' : 'Authentication Required'}
          detail={session.message}
        />
      ) : !validAssetId ? (
        <EmptyStatePanel
          kind="failed"
          title="Invalid Asset Identifier"
          detail={validationMessage}
        />
      ) : (
        <AssetDetailView assetId={validAssetId} />
      )}
    </AppShell>
  );
}
