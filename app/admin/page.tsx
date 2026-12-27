import { AdminStatusView } from '@/components/domain/admin-status-view';
import { AppShell } from '@/components/domain/app-shell';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function AdminPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Platform Administration & Diagnostics"
      subtitle="Restricted to PLATFORM_ADMIN actors for integration status and configuration inspection."
    >
      {!session.authenticated ? (
        <EmptyStatePanel
          kind="unauthenticated"
          title={session.code === 'SESSION_EXPIRED' ? 'Session Expired' : 'Authentication Required'}
          detail={session.message}
        />
      ) : session.actor.role !== 'PLATFORM_ADMIN' ? (
        <EmptyStatePanel
          kind="unauthenticated"
          title="Administrator Access Required"
          detail="This diagnostics view is strictly restricted to verified PLATFORM_ADMIN accounts."
        />
      ) : (
        <AdminStatusView />
      )}
    </AppShell>
  );
}
