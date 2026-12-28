'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import { Alert } from '@/components/ui/alert';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { DataTable, type DataTableColumn } from '@/components/ui/data-table';
import { LoadingPanel } from '@/components/ui/skeleton';

interface IntegrationItem {
  id: string;
  name: string;
  status: string;
  requiresCredentials: boolean;
  liveVerified: boolean;
  notes: string;
}

interface StatusPayload {
  ok: boolean;
  environment: string;
  auth: {
    firebaseClientConfigured: boolean;
    firebaseAdminConfigured: boolean;
    hmacSessionConfigured: boolean;
    liveAuthReady: boolean;
  };
  persistence: {
    backend: string;
    persistent: boolean;
  };
  storage: {
    configured: boolean;
    bucket: string | null;
    liveVerified: boolean;
  };
  scientificBridge: {
    configured: boolean;
  };
  integrations: IntegrationItem[];
}

const INTEGRATION_COLUMNS: DataTableColumn<IntegrationItem>[] = [
  { key: 'name', header: 'Integration', sortValue: (i) => i.name, render: (i) => <span className="font-medium text-foreground whitespace-nowrap">{i.name}</span> },
  { key: 'status', header: 'Status', sortValue: (i) => i.status, render: (i) => <span className="text-xs text-muted-foreground whitespace-nowrap">{i.status.replaceAll('_', ' ')}</span> },
  { key: 'creds', header: 'Credentials', render: (i) => <span className="text-xs text-muted-foreground">{i.requiresCredentials ? 'Required' : 'None'}</span> },
  { key: 'liveVerified', header: 'Live Verified', render: (i) => <span className="text-xs text-muted-foreground">{i.liveVerified ? 'Yes' : 'No'}</span> },
  { key: 'notes', header: 'Notes', render: (i) => <span className="text-xs text-muted-foreground">{i.notes}</span> },
];

export function AdminStatusView() {
  const [state, setState] = useState<'loading' | 'forbidden' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [data, setData] = useState<StatusPayload | null>(null);

  useEffect(() => {
    let active = true;
    fetch('/api/status')
      .then(async (res) => {
        if (!active) return;
        const json = (await res.json()) as StatusPayload & { message?: string };
        if (res.status === 401 || res.status === 403 || res.status === 503) {
          setMessage(json.message ?? 'PLATFORM_ADMIN privileges are required.');
          setState('forbidden');
          return;
        }
        if (!res.ok || !json.ok) {
          setMessage(json.message ?? 'Unable to load administrative diagnostics.');
          setState('error');
          return;
        }
        setData(json);
        setState('ready');
      })
      .catch(() => {
        if (!active) return;
        setMessage('Unable to reach /api/status.');
        setState('error');
      });
    return () => {
      active = false;
    };
  }, []);

  if (state === 'loading') {
    return <LoadingPanel label="Loading administrative diagnostics..." />;
  }
  if (state === 'forbidden') {
    return <EmptyStatePanel kind="unauthenticated" title="Administrator Access Required" detail={message} />;
  }
  if (state === 'error' || !data) {
    return <EmptyStatePanel kind="failed" title="Diagnostics Unavailable" detail={message} />;
  }

  return (
    <div className="space-y-6">
      {!data.persistence.persistent ? (
        <Alert variant="warning" title="Non-Production Local / In-Memory Mode">
          Active repository backend <code className="font-mono">{data.persistence.backend}</code> is ephemeral. Live database, auth provider, and durable storage selections remain paused.
        </Alert>
      ) : null}
      <section aria-label="Subsystem readiness summary" className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
        <AdminCard
          label="Authentication"
          value={data.auth.liveAuthReady ? 'Live Ready' : 'Not Configured'}
          detail="Live provider deferred to Stage 7."
          ready={data.auth.liveAuthReady}
        />
        <AdminCard
          label="Persistence"
          value={data.persistence.persistent ? 'Persistent' : 'In-Memory Only'}
          detail={`Backend: ${data.persistence.backend}`}
          ready={data.persistence.persistent}
        />
        <AdminCard
          label="Artifact Storage"
          value={data.storage.configured ? 'Configured' : 'Not Configured'}
          detail="audit_artifact_ref stays null until verified."
          ready={data.storage.liveVerified}
        />
        <AdminCard
          label="Scientific Bridge"
          value={data.scientificBridge.configured ? 'Configured' : 'Local Only'}
          detail="Python HTTP bridge awaits runtime & secret."
          ready={data.scientificBridge.configured}
        />
      </section>

      <Card>
        <CardHeader>
          <CardTitle>Integration Boundaries (PLATFORM_ADMIN)</CardTitle>
        </CardHeader>
        <DataTable
          caption="Administrative integration boundaries and credential status"
          rows={data.integrations}
          columns={INTEGRATION_COLUMNS}
          getRowKey={(i) => i.id}
          searchPlaceholder="Filter integrations..."
          extractSearchText={(i) => `${i.name} ${i.status} ${i.notes}`}
        />
      </Card>
      <div className="flex flex-wrap gap-3 text-xs">
        <Link href="/settings" className="font-medium text-accent hover:underline">Locked Policies &amp; Settings →</Link>
        <Link href="/reports" className="font-medium text-accent hover:underline">Reports &amp; OpenAPI Status →</Link>
      </div>
    </div>
  );
}

function AdminCard({
  label,
  value,
  detail,
  ready,
}: {
  label: string;
  value: string;
  detail: string;
  ready: boolean;
}) {
  return (
    <Card className="p-5">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
        <span
          role="img"
          aria-label={ready ? 'Ready' : 'Not configured'}
          className={`h-2.5 w-2.5 rounded-full ${ready ? 'bg-emerald-500' : 'bg-amber-400'}`}
        />
      </div>
      <p className="mt-2 text-lg font-semibold text-foreground">{value}</p>
      <p className="mt-1 text-xs text-muted-foreground">{detail}</p>
    </Card>
  );
}
