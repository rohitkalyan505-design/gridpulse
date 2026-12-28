'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import {
  EmptyStatePanel,
  EvidenceBadge,
  PriorityBadge,
  SyntheticBadge,
  WorkflowStateBadge,
} from '@/components/domain/status-badges';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { LoadingPanel } from '@/components/ui/skeleton';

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
    let active = true;
    Promise.all([fetch('/api/assets'), fetch('/api/recommendations')])
      .then(async ([aRes, rRes]) => {
        if (!active) return;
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
        if (!active) return;
        setMessage('Unable to contact operational APIs.');
        setState('error');
      });
    return () => {
      active = false;
    };
  }, []);

  if (state === 'loading') {
    return <LoadingPanel label="Loading authorized operational summary..." />;
  }
  if (state === 'unauth') {
    return <EmptyStatePanel kind="unauthenticated" title="Authentication Required" detail={message} />;
  }
  if (state === 'error') {
    return <EmptyStatePanel kind="failed" title="Assessment Retrieval Failed" detail={message} />;
  }

  return (
    <>
      <section aria-label="Operational metrics" className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <Card className="p-5">
          <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Authorized Assets
          </p>
          <p className="mt-2 text-2xl font-semibold text-foreground">{assets.length}</p>
          <Link href="/assets" className="mt-2 inline-block text-xs font-medium text-accent hover:underline">
            Open registry →
          </Link>
        </Card>
        <Card className="p-5">
          <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Active Recommendations
          </p>
          <p className="mt-2 text-2xl font-semibold text-foreground">
            {recs.filter((r) => !['RESOLVED', 'DISMISSED'].includes(r.workflowState)).length}
          </p>
          <Link href="/alerts" className="mt-2 inline-block text-xs font-medium text-accent hover:underline">
            Review queue →
          </Link>
        </Card>
        <Card className="p-5">
          <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Urgent / High Priority
          </p>
          <p className="mt-2 text-2xl font-semibold text-accent">
            {recs.filter((r) => r.priority === 'URGENT' || r.priority === 'HIGH').length}
          </p>
          <p className="mt-2 text-[11px] text-muted-foreground">Categorical bands (no 0–100 score)</p>
        </Card>
      </section>

      <section aria-labelledby="workflow-shortcuts-heading" className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <h2 id="workflow-shortcuts-heading" className="sr-only">Workspace workflows</h2>
        <Card className="p-4 space-y-1">
          <Link href="/analytics" className="text-sm font-semibold text-foreground hover:text-accent">
            Telemetry &amp; M1–M7 Specs →
          </Link>
          <p className="text-xs text-muted-foreground">
            CSV intake contract, canonical units, data-quality flags, and anomaly detector reference.
          </p>
        </Card>
        <Card className="p-4 space-y-1">
          <Link href="/reports" className="text-sm font-semibold text-foreground hover:text-accent">
            Reports &amp; Exports →
          </Link>
          <p className="text-xs text-muted-foreground">
            Deterministic JSON, formula-safe CSV, and CSP-hardened HTML synthetic preview exports.
          </p>
        </Card>
        <Card className="p-4 space-y-1">
          <Link href="/settings" className="text-sm font-semibold text-foreground hover:text-accent">
            Locked Policies &amp; Settings →
          </Link>
          <p className="text-xs text-muted-foreground">
            J1 priority bands, J3 explicit decision policy, strict UTC, and external AI locks.
          </p>
        </Card>
      </section>

      {assets.length === 0 && recs.length === 0 ? (
        <EmptyStatePanel
          kind="no_data"
          title="No Persisted Tenant Records"
          detail="No assets or scientific assessment runs are currently persisted for this tenant. GridPulse never populates production views with fabricated assets."
        />
      ) : (
        <Card className="overflow-hidden">
          <CardHeader>
            <CardTitle>Recent Recommendations</CardTitle>
          </CardHeader>
          <div className="divide-y divide-border/60">
            {recs.map((r) => (
              <div
                key={r.recommendationId}
                className="px-5 py-3 flex flex-wrap items-center justify-between gap-2"
              >
                <div>
                  <p className="text-sm font-medium text-foreground">
                    {r.title} {r.isSynthetic ? <SyntheticBadge /> : null}
                  </p>
                  <p className="text-xs text-muted-foreground font-mono mt-0.5">
                    <Link href={`/assets/${encodeURIComponent(r.assetId)}`} className="text-accent hover:underline">
                      {r.assetId}
                    </Link>{' '}
                    · {r.recommendationId}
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
        </Card>
      )}
    </>
  );
}
