import { AppShell } from '@/components/domain/app-shell';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { getServerPageSession } from '@/lib/auth/server-page-guard';

export const dynamic = 'force-dynamic';

export default async function SettingsPage() {
  const session = await getServerPageSession();
  return (
    <AppShell
      title="Workspace Settings & Policies"
      subtitle="Read-only summary of locked scientific policies and deferred infrastructure configuration."
    >
      {session.authenticated ? (
        <div className="space-y-5">
          <section className="rounded-xl border border-[#dde3ee] bg-white p-6 space-y-3">
            <h2 className="text-base font-semibold text-[#0e1f3d]">Locked Scientific & Safety Policies</h2>
            <dl className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
              <div className="rounded-lg bg-[#f5f7fb] p-4">
                <dt className="font-semibold text-[#0e1f3d]">Priority Bands (J1)</dt>
                <dd className="text-[#52607a] mt-1">
                  Categorical bands only (INFO, LOW, MEDIUM, HIGH, URGENT). No 0–100 Health Index or failure probabilities.
                </dd>
              </div>
              <div className="rounded-lg bg-[#f5f7fb] p-4">
                <dt className="font-semibold text-[#0e1f3d]">Decision Policy (J3)</dt>
                <dd className="text-[#52607a] mt-1">
                  Explicit caller-supplied DecisionPolicyConfig required. No hidden default production thresholds.
                </dd>
              </div>
              <div className="rounded-lg bg-[#f5f7fb] p-4">
                <dt className="font-semibold text-[#0e1f3d]">Timestamps & Provenance</dt>
                <dd className="text-[#52607a] mt-1">
                  Strict UTC (+00:00) enforcement. No local-time inference or wall-clock fallbacks.
                </dd>
              </div>
              <div className="rounded-lg bg-[#f5f7fb] p-4">
                <dt className="font-semibold text-[#0e1f3d]">AI Explanation Safety</dt>
                <dd className="text-[#52607a] mt-1">
                  External LLM generation is locked off (allowExternal: false) on customer-facing endpoints.
                </dd>
              </div>
            </dl>
          </section>
          <EmptyStatePanel
            kind="insufficient"
            title="Provider-Dependent Settings Deferred"
            detail="Database, authentication provider, persistent file storage, and alert notification settings are deferred until Stage 7 infrastructure selection."
          />
        </div>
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
