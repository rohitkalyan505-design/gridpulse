'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { EmptyStatePanel, SyntheticBadge } from '@/components/domain/status-badges';
import { Alert } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { DataTable, type DataTableColumn } from '@/components/ui/data-table';
import { LoadingPanel } from '@/components/ui/skeleton';
import { describeAssetAssessmentState } from '@/lib/product/catalog';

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

const ASSET_COLUMNS: DataTableColumn<AssetRow>[] = [
  {
    key: 'assetId',
    header: 'Asset ID',
    sortValue: (a) => a.assetId,
    render: (a) => (
      <span className="font-mono text-xs text-foreground">
        <Link
          href={`/assets/${encodeURIComponent(a.assetId)}`}
          className="font-semibold text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
        >
          {a.assetId}
        </Link>{' '}
        {a.isSynthetic ? <SyntheticBadge /> : null}
      </span>
    ),
  },
  {
    key: 'displayName',
    header: 'Name',
    sortValue: (a) => a.displayName,
    render: (a) => <span className="font-medium">{a.displayName}</span>,
  },
  {
    key: 'assetClass',
    header: 'Class',
    sortValue: (a) => a.assetClass,
    render: (a) => <span className="text-xs text-muted-foreground">{a.assetClass}</span>,
  },
  {
    key: 'ratedPowerKva',
    header: 'Rating (kVA)',
    sortType: 'number',
    sortValue: (a) => a.ratedPowerKva,
    render: (a) => <span className="text-xs text-muted-foreground font-mono">{a.ratedPowerKva ?? 'UNKNOWN'}</span>,
  },
  {
    key: 'assessmentState',
    header: 'Assessment State',
    sortValue: (a) => a.assessmentState,
    render: (a) => {
      const desc = describeAssetAssessmentState(a.assessmentState);
      return (
        <div>
          <span className="block text-xs font-medium text-foreground">{desc.label}</span>
          <span className="block font-mono text-[11px] text-muted-foreground">{a.assessmentState}</span>
        </div>
      );
    },
  },
  {
    key: 'lastUpdatedUtc',
    header: 'Last Update (UTC)',
    sortType: 'date',
    sortValue: (a) => a.lastUpdatedUtc,
    render: (a) => <span className="font-mono text-xs text-muted-foreground">{a.lastUpdatedUtc ?? '—'}</span>,
  },
];

export function AssetsView() {
  const [state, setState] = useState<'loading' | 'unauth' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [assets, setAssets] = useState<AssetRow[]>([]);
  const [pagination, setPagination] = useState<PaginationInfo | null>(null);
  const [persistence, setPersistence] = useState<{ backend: string; persistent: boolean } | null>(null);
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
        const json = (await res.json()) as {
          assets: AssetRow[];
          pagination?: PaginationInfo;
          persistence?: { backend: string; persistent: boolean };
        };
        setAssets(json.assets);
        setPagination(json.pagination ?? null);
        setPersistence(json.persistence ?? null);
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
    return <LoadingPanel label="Loading authorized asset registry..." />;
  }
  if (state === 'unauth') {
    return <EmptyStatePanel kind="unauthenticated" title="Authentication Required" detail={message} />;
  }
  if (state === 'error') {
    return <EmptyStatePanel kind="failed" title="Unable to Load Assets" detail={message} />;
  }
  if (assets.length === 0) {
    return (
      <div className="space-y-4">
        <EmptyStatePanel
          kind="no_data"
          title="No Assets Registered"
          detail="Persistent database provider selection is deferred. No tenant transformer records are stored in this environment."
        />
        <div className="flex flex-wrap gap-2 justify-center text-xs">
          <Link href="/analytics" className="font-medium text-accent hover:underline">
            Review CSV Intake &amp; M1–M7 Specs →
          </Link>
          <span aria-hidden="true" className="text-muted-foreground">·</span>
          <Link href="/reports" className="font-medium text-accent hover:underline">
            Open Synthetic Report Preview →
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {persistence && !persistence.persistent ? (
        <Alert variant="warning" title="Non-Persistent In-Memory Registry">
          Backend <code className="font-mono">{persistence.backend}</code> is ephemeral. Unmonitored or <code className="font-mono">NO_DATA</code> assets must never be interpreted as healthy.
        </Alert>
      ) : null}
      <Card>
        <DataTable
          caption="Authorized distribution transformer asset registry"
          rows={assets}
          columns={ASSET_COLUMNS}
          getRowKey={(a) => a.assetId}
          searchPlaceholder="Filter loaded assets..."
          extractSearchText={(a) => `${a.assetId} ${a.displayName} ${a.assetClass} ${a.assessmentState}`}
          pageSize={50}
        />
      </Card>
      {pagination ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>
            Server page: {pagination.returned} of {pagination.total} assets (limit {pagination.limit})
          </span>
          <div className="flex gap-2">
            {cursor ? (
              <Button type="button" variant="outline" size="sm" onClick={() => setCursor(null)}>
                First Page
              </Button>
            ) : null}
            {pagination.hasMore && pagination.nextCursor ? (
              <Button type="button" variant="outline" size="sm" onClick={() => setCursor(pagination.nextCursor)}>
                Next Page
              </Button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
