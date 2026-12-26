import { AlertsView } from '@/components/domain/alerts-view';
import { AppShell } from '@/components/domain/app-shell';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function RecommendationsPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Decision Recommendations & Workflow"
      subtitle="Server-verified human-reviewed recommendations linked to source events, evidence quality, and explicit policy lineage."
    >
      {session.authenticated ? (
        <AlertsView />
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
