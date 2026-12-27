'use client';

import Link from 'next/link';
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

interface PaginationInfo {
  limit: number;
  offset: number;
  returned: number;
  total: number;
  hasMore: boolean;
  nextCursor: string | null;
}

export function AssetsView() {
  const [state, setState] = useState<'loading' | 'unauth' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [assets, setAssets] = useState<AssetRow[]>([]);
  const [pagination, setPagination] = useState<PaginationInfo | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const params = new URLSearchParams({ limit: '50' });
    if (cursor) params.set('cursor', cursor);
    fetch(`/api/assets?${params.toString()}`)
      .then(async (res) => {
        if (!active) return;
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
        const json = (await res.json()) as { assets: AssetRow[]; pagination?: PaginationInfo };
        setAssets(json.assets);
        setPagination(json.pagination ?? null);
        setState('ready');
      })
      .catch(() => {
        if (!active) return;
        setMessage('Unable to contact /api/assets.');
        setState('error');
      });
    return () => {
      active = false;
    };
  }, [cursor]);

  if (state === 'loading') {
    return (
      <div role="status" className="rounded-xl border border-[#dde3ee] bg-white p-6 text-sm text-[#52607a]">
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
        detail="Persistent database provider selection is deferred. Onboard tenant transformer specifications once persistence is enabled to populate this registry."
      />
    );
  }

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-[#dde3ee] bg-white overflow-x-auto">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Authorized distribution transformer asset registry</caption>
          <thead className="bg-[#f5f7fb] text-xs uppercase tracking-wide text-[#52607a] border-b border-[#dde3ee]">
            <tr>
              <th scope="col" className="px-5 py-3 font-medium">Asset ID</th>
              <th scope="col" className="px-5 py-3 font-medium">Name</th>
              <th scope="col" className="px-5 py-3 font-medium">Class</th>
              <th scope="col" className="px-5 py-3 font-medium">Rating (kVA)</th>
              <th scope="col" className="px-5 py-3 font-medium">Assessment State</th>
              <th scope="col" className="px-5 py-3 font-medium">Last Update (UTC)</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#eef1f7]">
            {assets.map((a) => (
              <tr key={a.assetId} className="hover:bg-[#f9fbfe]">
                <td className="px-5 py-3 font-mono text-xs text-[#0e1f3d]">
                  <Link
                    href={`/assets/${encodeURIComponent(a.assetId)}`}
                    className="font-semibold text-[#6347f5] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#6347f5] rounded"
                  >
                    {a.assetId}
                  </Link>{' '}
                  {a.isSynthetic && <SyntheticBadge />}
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
      {pagination && (
        <div className="flex items-center justify-between text-xs text-[#52607a]">
          <span>
            Showing {pagination.returned} of {pagination.total} assets (limit {pagination.limit})
          </span>
          <div className="flex gap-2">
            {cursor && (
              <button
                type="button"
                onClick={() => setCursor(null)}
                className="rounded-md border border-[#dde3ee] bg-white px-3 py-1.5 font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
              >
                First Page
              </button>
            )}
            {pagination.hasMore && pagination.nextCursor && (
              <button
                type="button"
                onClick={() => setCursor(pagination.nextCursor)}
                className="rounded-md border border-[#dde3ee] bg-white px-3 py-1.5 font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
              >
                Next Page
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
