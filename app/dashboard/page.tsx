import { AppShell } from '@/components/domain/app-shell';
import { DashboardView } from '@/components/domain/dashboard-view';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function DashboardPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Operational Overview"
      subtitle="Server-verified tenant-scoped distribution transformer status and human-review recommendations."
    >
      {session.authenticated ? (
        <DashboardView />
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
