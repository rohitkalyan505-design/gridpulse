import { AppShell } from '@/components/domain/app-shell';
import { ReportsView } from '@/components/domain/reports-view';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function ReportsPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Reports & Audit Exports"
      subtitle="Strict RFC 8259 JSON schemas, summary-only exports, and SHA-256 verified artifact lineage."
    >
      {session.authenticated ? (
        <ReportsView />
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
