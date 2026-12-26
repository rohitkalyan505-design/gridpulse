import { AppShell } from '@/components/domain/app-shell';
import { AssetsView } from '@/components/domain/assets-view';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function AssetsPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Distribution Assets"
      subtitle="Server-verified tenant-scoped transformer registry with explicit data availability states."
    >
      {session.authenticated ? (
        <AssetsView />
      ) : (
        <EmptyStatePanel
          kind="unauthenticated"
          title={session.code === 'SESSION_EXPIRED' ? 'Session Expired' : 'Authentication Required'}
          detail={session.message}
        />
      )}
    </AppShell>
  );
}
