'use client';

import { useEffect, useState } from 'react';
import { EmptyStatePanel } from '@/components/domain/status-badges';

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
    return (
      <div role="status" className="rounded-xl border border-[#dde3ee] bg-white p-6 text-sm text-[#52607a]">
        Loading administrative diagnostics...
      </div>
    );
  }
  if (state === 'forbidden') {
    return <EmptyStatePanel kind="unauthenticated" title="Administrator Access Required" detail={message} />;
  }
  if (state === 'error' || !data) {
    return <EmptyStatePanel kind="failed" title="Diagnostics Unavailable" detail={message} />;
  }

  return (
    <div className="space-y-6">
      <section className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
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

      <section className="rounded-xl border border-[#dde3ee] bg-white overflow-x-auto">
        <div className="px-5 py-4 border-b border-[#dde3ee]">
          <h2 className="text-base font-semibold text-[#0e1f3d]">Integration Boundaries (PLATFORM_ADMIN)</h2>
        </div>
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Administrative integration boundaries and credential status</caption>
          <thead className="bg-[#f5f7fb] text-xs uppercase tracking-wide text-[#52607a] border-b border-[#dde3ee]">
            <tr>
              <th scope="col" className="px-5 py-3 font-medium">Integration</th>
              <th scope="col" className="px-5 py-3 font-medium">Status</th>
              <th scope="col" className="px-5 py-3 font-medium">Credentials</th>
              <th scope="col" className="px-5 py-3 font-medium">Live Verified</th>
              <th scope="col" className="px-5 py-3 font-medium">Notes</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#eef1f7]">
            {data.integrations.map((item) => (
              <tr key={item.id}>
                <td className="px-5 py-3 font-medium text-[#0e1f3d] whitespace-nowrap">{item.name}</td>
                <td className="px-5 py-3 text-xs text-[#52607a] whitespace-nowrap">{item.status.replaceAll('_', ' ')}</td>
                <td className="px-5 py-3 text-xs text-[#52607a]">{item.requiresCredentials ? 'Required' : 'None'}</td>
                <td className="px-5 py-3 text-xs text-[#52607a]">{item.liveVerified ? 'Yes' : 'No'}</td>
                <td className="px-5 py-3 text-xs text-[#52607a] max-w-md">{item.notes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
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
    <div className="rounded-xl border border-[#dde3ee] bg-white p-5">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-medium uppercase tracking-wide text-[#52607a]">{label}</p>
        <span className={`h-2.5 w-2.5 rounded-full ${ready ? 'bg-emerald-500' : 'bg-amber-400'}`} />
      </div>
      <p className="mt-2 text-lg font-semibold text-[#0e1f3d]">{value}</p>
      <p className="mt-1 text-xs text-[#52607a]">{detail}</p>
    </div>
  );
}
