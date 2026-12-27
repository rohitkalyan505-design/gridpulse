import { AnalyticsView } from '@/components/domain/analytics-view';
import { AppShell } from '@/components/domain/app-shell';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function AnalyticsPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Analytics & Evidence Timeline"
      subtitle="Loading trends, phase imbalance, thermal divergence, and M1–M7 anomaly screening with explicit evidence labels."
    >
      {session.authenticated ? (
        <AnalyticsView />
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
