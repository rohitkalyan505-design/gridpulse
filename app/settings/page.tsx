import Link from 'next/link';
import { AppShell } from '@/components/domain/app-shell';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { Card } from '@/components/ui/card';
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
          <Card className="p-6 space-y-3">
            <h2 className="text-base font-semibold text-foreground">Locked Scientific &amp; Safety Policies</h2>
            <dl className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
              <div className="rounded-lg bg-secondary/60 p-4">
                <dt className="font-semibold text-foreground">Priority Bands (J1)</dt>
                <dd className="text-muted-foreground mt-1">
                  Categorical bands only (INFO, LOW, MEDIUM, HIGH, URGENT). No 0–100 Health Index or failure probabilities.
                </dd>
              </div>
              <div className="rounded-lg bg-secondary/60 p-4">
                <dt className="font-semibold text-foreground">Decision Policy (J3 &amp; J4)</dt>
                <dd className="text-muted-foreground mt-1">
                  Explicit caller-supplied DecisionPolicyConfig required. MAINTENANCE_REVIEW requires corroboration plus explicit authorization.
                </dd>
              </div>
              <div className="rounded-lg bg-secondary/60 p-4">
                <dt className="font-semibold text-foreground">Timestamps &amp; Provenance</dt>
                <dd className="text-muted-foreground mt-1">
                  Strict UTC (+00:00) enforcement. No local-time inference or wall-clock fallbacks.
                </dd>
              </div>
              <div className="rounded-lg bg-secondary/60 p-4">
                <dt className="font-semibold text-foreground">AI Explanation Safety</dt>
                <dd className="text-muted-foreground mt-1">
                  External LLM generation is locked off (allowExternal: false) on customer-facing endpoints.
                </dd>
              </div>
              <div className="rounded-lg bg-secondary/60 p-4">
                <dt className="font-semibold text-foreground">Offline CSV Telemetry Intake</dt>
                <dd className="text-muted-foreground mt-1">
                  Available via Python stdlib adapter only. No HTTP file-upload endpoint exists yet.
                </dd>
              </div>
              <div className="rounded-lg bg-secondary/60 p-4">
                <dt className="font-semibold text-foreground">Report Export Formats</dt>
                <dd className="text-muted-foreground mt-1">
                  In-memory JSON, formula-safe CSV, and CSP-hardened HTML supported. PDF export is explicitly unsupported.
                </dd>
              </div>
            </dl>
            <div className="flex flex-wrap gap-3 pt-1 text-xs">
              <Link href="/analytics" className="font-medium text-accent hover:underline">CSV &amp; M1–M7 Specs →</Link>
              <Link href="/reports" className="font-medium text-accent hover:underline">Reports &amp; Exports →</Link>
              <Link href="/admin" className="font-medium text-accent hover:underline">Admin Diagnostics →</Link>
            </div>
          </Card>
          <EmptyStatePanel
            kind="insufficient"
            title="Provider-Dependent Settings Deferred"
            detail="Database, authentication provider, persistent file storage, and alert notification settings remain deferred pending founder evaluation."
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
