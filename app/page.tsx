'use client';

import { useEffect, useState } from 'react';
import { AppShell } from '@/components/domain/app-shell';

interface IntegrationItem {
  id: string;
  name: string;
  category: string;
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
    firestoreAdminConfigured: boolean;
  };
  storage: {
    configured: boolean;
    bucket: string | null;
    liveVerified: boolean;
  };
  ai: {
    groqConfigured: boolean;
    geminiConfigured: boolean;
    deterministicFallbackAvailable: boolean;
  };
  scientificBridge: {
    configured: boolean;
  };
  integrations: IntegrationItem[];
}

export default function PlatformStatusPage() {
  const [data, setData] = useState<StatusPayload | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch('/api/status')
      .then((res) => res.json())
      .then((json: StatusPayload) => setData(json))
      .catch(() => setError('Unable to load live platform status from /api/status.'));
  }, []);

  return (
    <AppShell
      title="Platform Status & Architecture Readiness"
      subtitle="Live configuration status reported strictly by server boundaries — no fabricated customer data."
    >
      {error && (
        <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
          {error}
        </div>
      )}

      {!data && !error && (
        <div className="rounded-xl border border-[#dde3ee] bg-white p-6 text-sm text-[#52607a]">
          Checking server integration status...
        </div>
      )}

      {data && (
        <>
          <section className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
            <StatusCard
              label="Authentication"
              value={data.auth.liveAuthReady ? 'Live Firebase Ready' : 'Not Configured'}
              detail={
                data.auth.liveAuthReady
                  ? 'Firebase Admin token verification active.'
                  : 'Install firebase-admin and supply server credentials in .env.local.'
              }
              ready={data.auth.liveAuthReady}
            />
            <StatusCard
              label="Operational Persistence"
              value={data.persistence.persistent ? 'Firestore Live' : 'In-Memory Only'}
              detail={`Backend: ${data.persistence.backend}. Non-persistent local mode.`}
              ready={data.persistence.persistent}
            />
            <StatusCard
              label="Artifact Storage"
              value={data.storage.configured ? 'Env Configured' : 'Not Configured'}
              detail={
                data.storage.configured
                  ? `Bucket: ${data.storage.bucket} (live upload unverified).`
                  : 'Supabase Storage credentials absent; audit_artifact_ref stays null.'
              }
              ready={data.storage.liveVerified}
            />
            <StatusCard
              label="Scientific Bridge"
              value={data.scientificBridge.configured ? 'Env Configured' : 'Local Only'}
              detail="Steps 1–8 Python engine validated locally; HTTP bridge awaits credentials."
              ready={data.scientificBridge.configured}
            />
          </section>

          <section className="rounded-xl border border-[#dde3ee] bg-white overflow-hidden">
            <div className="px-5 py-4 border-b border-[#dde3ee]">
              <h2 className="text-base font-semibold text-[#0e1f3d]">
                Integration Boundaries & Credential Status
              </h2>
              <p className="text-xs text-[#52607a] mt-0.5">
                Clear separation between implemented local capabilities, interface boundaries, and unconfigured providers.
              </p>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="bg-[#f5f7fb] text-xs uppercase tracking-wide text-[#52607a] border-b border-[#dde3ee]">
                  <tr>
                    <th className="px-5 py-3 font-medium">Integration</th>
                    <th className="px-5 py-3 font-medium">Status</th>
                    <th className="px-5 py-3 font-medium">Credentials</th>
                    <th className="px-5 py-3 font-medium">Live Verified</th>
                    <th className="px-5 py-3 font-medium">Notes</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#eef1f7]">
                  {data.integrations.map((item) => (
                    <tr key={item.id} className="hover:bg-[#f9fbfe]">
                      <td className="px-5 py-3 font-medium text-[#0e1f3d] whitespace-nowrap">
                        {item.name}
                      </td>
                      <td className="px-5 py-3 whitespace-nowrap">
                        <span
                          className={`inline-flex rounded-md border px-2 py-0.5 text-xs font-medium ${
                            item.status === 'IMPLEMENTED_LOCAL'
                              ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                              : item.status === 'UNCONFIGURED_CREDENTIALS_REQUIRED'
                                ? 'bg-amber-50 text-amber-800 border-amber-200'
                                : 'bg-slate-100 text-slate-700 border-slate-300'
                          }`}
                        >
                          {item.status.replaceAll('_', ' ')}
                        </span>
                      </td>
                      <td className="px-5 py-3 text-xs text-[#52607a]">
                        {item.requiresCredentials ? 'Required' : 'None'}
                      </td>
                      <td className="px-5 py-3 text-xs text-[#52607a]">
                        {item.liveVerified ? 'Yes' : 'No'}
                      </td>
                      <td className="px-5 py-3 text-xs text-[#52607a] max-w-md">{item.notes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </AppShell>
  );
}

function StatusCard({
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
        <span
          className={`h-2.5 w-2.5 rounded-full ${ready ? 'bg-emerald-500' : 'bg-amber-400'}`}
        />
      </div>
      <p className="mt-2 text-lg font-semibold text-[#0e1f3d]">{value}</p>
      <p className="mt-1 text-xs text-[#52607a] leading-relaxed">{detail}</p>
    </div>
  );
}
