'use client';

import { useEffect, useState } from 'react';
import { EmptyStatePanel, SyntheticBadge } from '@/components/domain/status-badges';

interface AssetRow {
  tenantId: string;
  assetId: string;
  assetClass: string;
  displayName: string;
  substationId: string | null;
  feederId: string | null;
  ratedPowerKva: number | null;
  assessmentState: string;
  latestRunId: string | null;
  lastUpdatedUtc: string | null;
  isSynthetic: boolean;
}

export function AssetsView() {
  const [state, setState] = useState<'loading' | 'unauth' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [assets, setAssets] = useState<AssetRow[]>([]);

  useEffect(() => {
    fetch('/api/assets')
      .then(async (res) => {
        if (res.status === 401 || res.status === 503) {
          const body = (await res.json()) as { message?: string };
          setMessage(body.message ?? 'Authentication required.');
          setState('unauth');
          return;
        }
        if (!res.ok) {
          setMessage('Failed to load tenant assets.');
          setState('error');
          return;
        }
        const json = (await res.json()) as { assets: AssetRow[] };
        setAssets(json.assets);
        setState('ready');
      })
      .catch(() => {
        setMessage('Unable to contact /api/assets.');
        setState('error');
      });
  }, []);

  if (state === 'loading') {
    return (
      <div className="rounded-xl border border-[#dde3ee] bg-white p-6 text-sm text-[#52607a]">
        Loading assets...
      </div>
    );
  }
  if (state === 'unauth') {
    return <EmptyStatePanel kind="unauthenticated" title="Authentication Required" detail={message} />;
  }
  if (state === 'error') {
    return <EmptyStatePanel kind="failed" title="Unable to Load Assets" detail={message} />;
  }
  if (assets.length === 0) {
    return (
      <EmptyStatePanel
        kind="no_data"
        title="No Assets Registered"
        detail="Connect Firestore persistence and onboard tenant transformer specifications to populate this view."
      />
    );
  }

  return (
    <div className="rounded-xl border border-[#dde3ee] bg-white overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="bg-[#f5f7fb] text-xs uppercase tracking-wide text-[#52607a] border-b border-[#dde3ee]">
          <tr>
            <th className="px-5 py-3 font-medium">Asset ID</th>
            <th className="px-5 py-3 font-medium">Name</th>
            <th className="px-5 py-3 font-medium">Class</th>
            <th className="px-5 py-3 font-medium">Rating (kVA)</th>
            <th className="px-5 py-3 font-medium">Assessment State</th>
            <th className="px-5 py-3 font-medium">Last Update (UTC)</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[#eef1f7]">
          {assets.map((a) => (
            <tr key={a.assetId} className="hover:bg-[#f9fbfe]">
              <td className="px-5 py-3 font-mono text-xs text-[#0e1f3d]">
                {a.assetId} {a.isSynthetic && <SyntheticBadge />}
              </td>
              <td className="px-5 py-3 font-medium">{a.displayName}</td>
              <td className="px-5 py-3 text-xs text-[#52607a]">{a.assetClass}</td>
              <td className="px-5 py-3 text-xs text-[#52607a]">{a.ratedPowerKva ?? 'UNKNOWN'}</td>
              <td className="px-5 py-3 text-xs font-medium text-[#0e1f3d]">{a.assessmentState}</td>
              <td className="px-5 py-3 font-mono text-xs text-[#52607a]">
                {a.lastUpdatedUtc ?? '—'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
