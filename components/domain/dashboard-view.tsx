'use client';

import { useEffect, useState } from 'react';
import {
  EmptyStatePanel,
  EvidenceBadge,
  PriorityBadge,
  SyntheticBadge,
  WorkflowStateBadge,
} from '@/components/domain/status-badges';

interface AssetRow {
  assetId: string;
  displayName: string;
  ratedPowerKva: number | null;
  assessmentState: string;
  lastUpdatedUtc: string | null;
  isSynthetic: boolean;
}

interface RecRow {
  recommendationId: string;
  assetId: string;
  title: string;
  priority: string;
  workflowState: string;
  evidence: string;
  isSynthetic: boolean;
}

export function DashboardView() {
  const [state, setState] = useState<'loading' | 'unauth' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [assets, setAssets] = useState<AssetRow[]>([]);
  const [recs, setRecs] = useState<RecRow[]>([]);

  useEffect(() => {
    Promise.all([fetch('/api/assets'), fetch('/api/recommendations')])
      .then(async ([aRes, rRes]) => {
        if (aRes.status === 401 || aRes.status === 503 || rRes.status === 401 || rRes.status === 503) {
          const body = (await aRes.json()) as { message?: string };
          setMessage(body.message ?? 'Authentication is required to view tenant operational records.');
          setState('unauth');
          return;
        }
        if (!aRes.ok || !rRes.ok) {
          setMessage('Operational data could not be loaded from server boundaries.');
          setState('error');
          return;
        }
        const aJson = (await aRes.json()) as { assets: AssetRow[] };
        const rJson = (await rRes.json()) as { recommendations: RecRow[] };
        setAssets(aJson.assets);
        setRecs(rJson.recommendations);
        setState('ready');
      })
      .catch(() => {
        setMessage('Unable to contact operational APIs.');
        setState('error');
      });
  }, []);

  if (state === 'loading') {
    return (
      <div className="rounded-xl border border-[#dde3ee] bg-white p-6 text-sm text-[#52607a]">
        Loading authorized operational summary...
      </div>
    );
  }
  if (state === 'unauth') {
    return <EmptyStatePanel kind="unauthenticated" title="Authentication Required" detail={message} />;
  }
  if (state === 'error') {
    return <EmptyStatePanel kind="failed" title="Assessment Retrieval Failed" detail={message} />;
  }

  return (
    <>
      <section className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div className="rounded-xl border border-[#dde3ee] bg-white p-5">
          <p className="text-xs font-medium uppercase tracking-wide text-[#52607a]">
            Authorized Assets
          </p>
          <p className="mt-2 text-2xl font-semibold text-[#0e1f3d]">{assets.length}</p>
        </div>
        <div className="rounded-xl border border-[#dde3ee] bg-white p-5">
          <p className="text-xs font-medium uppercase tracking-wide text-[#52607a]">
            Active Recommendations
          </p>
          <p className="mt-2 text-2xl font-semibold text-[#0e1f3d]">
            {recs.filter((r) => !['RESOLVED', 'DISMISSED'].includes(r.workflowState)).length}
          </p>
        </div>
        <div className="rounded-xl border border-[#dde3ee] bg-white p-5">
          <p className="text-xs font-medium uppercase tracking-wide text-[#52607a]">
            Urgent / High Priority
          </p>
          <p className="mt-2 text-2xl font-semibold text-[#6347f5]">
            {recs.filter((r) => r.priority === 'URGENT' || r.priority === 'HIGH').length}
          </p>
        </div>
      </section>

      {assets.length === 0 && recs.length === 0 ? (
        <EmptyStatePanel
          kind="no_data"
          title="No Persisted Tenant Records"
          detail="No assets or scientific assessment runs are currently persisted for this tenant. GridPulse never populates production views with fabricated assets."
        />
      ) : (
        <section className="rounded-xl border border-[#dde3ee] bg-white overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dde3ee]">
            <h2 className="text-base font-semibold text-[#0e1f3d]">Recent Recommendations</h2>
          </div>
          <div className="divide-y divide-[#eef1f7]">
            {recs.map((r) => (
              <div
                key={r.recommendationId}
                className="px-5 py-3 flex flex-wrap items-center justify-between gap-2"
              >
                <div>
                  <p className="text-sm font-medium text-[#0e1f3d]">
                    {r.title} {r.isSynthetic && <SyntheticBadge />}
                  </p>
                  <p className="text-xs text-[#52607a] font-mono mt-0.5">
                    {r.assetId} · {r.recommendationId}
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <EvidenceBadge evidence={r.evidence} />
                  <PriorityBadge priority={r.priority} />
                  <WorkflowStateBadge state={r.workflowState} />
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </>
  );
}
