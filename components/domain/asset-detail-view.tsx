'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import {
  EmptyStatePanel,
  EvidenceBadge,
  PriorityBadge,
  QualityBadge,
  SyntheticBadge,
  WorkflowStateBadge,
} from '@/components/domain/status-badges';
import { Alert } from '@/components/ui/alert';
import { Breadcrumbs } from '@/components/ui/breadcrumbs';
import { Card } from '@/components/ui/card';
import { LoadingPanel } from '@/components/ui/skeleton';
import { describeAssetAssessmentState } from '@/lib/product/catalog';

interface AssetRow {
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

interface RecRow {
  recommendationId: string;
  title: string;
  priority: string;
  workflowState: string;
  evidence: string;
  quality: string;
  actionType: string;
  isSynthetic: boolean;
}

export function AssetDetailView({ assetId }: { assetId: string }) {
  const [state, setState] = useState<'loading' | 'unauth' | 'not_found' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [asset, setAsset] = useState<AssetRow | null>(null);
  const [recs, setRecs] = useState<RecRow[]>([]);

  useEffect(() => {
    let active = true;
    Promise.all([
      fetch(`/api/assets/${encodeURIComponent(assetId)}`),
      fetch(`/api/recommendations?assetId=${encodeURIComponent(assetId)}&limit=50`),
    ])
      .then(async ([aRes, rRes]) => {
        if (!active) return;
        if (aRes.status === 401 || aRes.status === 503 || rRes.status === 401 || rRes.status === 503) {
          const body = (await aRes.json()) as { message?: string };
          setMessage(body.message ?? 'Authentication required.');
          setState('unauth');
          return;
        }
        if (aRes.status === 404) {
          setState('not_found');
          return;
        }
        if (aRes.status === 400) {
          const body = (await aRes.json()) as { message?: string };
          setMessage(body.message ?? 'Invalid asset identifier.');
          setState('error');
          return;
        }
        if (aRes.status === 429 || rRes.status === 429) {
          setMessage('Too many requests. Please wait before retrying.');
          setState('error');
          return;
        }
        if (!aRes.ok || !rRes.ok) {
          setMessage('Unable to retrieve transformer detail from server boundaries.');
          setState('error');
          return;
        }
        const aJson = (await aRes.json()) as { asset?: AssetRow };
        const rJson = (await rRes.json()) as { recommendations: RecRow[] };
        if (!aJson.asset) {
          setState('not_found');
          return;
        }
        setAsset(aJson.asset);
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
  }, [assetId]);

  if (state === 'loading') {
    return <LoadingPanel label={`Loading asset ${assetId}...`} />;
  }
  if (state === 'unauth') {
    return <EmptyStatePanel kind="unauthenticated" title="Authentication Required" detail={message} />;
  }
  if (state === 'error') {
    return <EmptyStatePanel kind="failed" title="Asset Retrieval Failed" detail={message} />;
  }
  if (state === 'not_found' || !asset) {
    return (
      <div className="space-y-4">
        <EmptyStatePanel
          kind="no_data"
          title={`Asset '${assetId}' Not Found`}
          detail="No persisted asset matches this identifier in the current tenant scope. GridPulse never synthesizes placeholder transformer metrics."
        />
        <Link href="/assets" className="inline-block text-xs font-medium text-[#6347f5] hover:underline">
          ← Back to asset registry
        </Link>
      </div>
    );
  }

  const freshness = describeAssetAssessmentState(asset.assessmentState);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Breadcrumbs
          items={[
            { label: 'Assets', href: '/assets' },
            { label: asset.assetId },
          ]}
        />
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-xs text-muted-foreground font-mono">
            {freshness.label} ({asset.assessmentState})
          </span>
          {asset.isSynthetic && <SyntheticBadge />}
        </div>
      </div>

      <Alert variant={freshness.isMonitored ? 'info' : 'warning'} title={freshness.label}>
        {freshness.explanation}{' '}
        <span className="inline-flex flex-wrap gap-3 ml-1">
          <Link href="/analytics" className="font-medium underline">Telemetry &amp; M1–M7 Specs</Link>
          <Link href="/alerts" className="font-medium underline">Recommendations Queue</Link>
          <Link href="/reports" className="font-medium underline">Report Exports</Link>
        </span>
      </Alert>

      {/* Nameplate & Operating Summary */}
      <Card className="p-6 space-y-4">
        <h2 className="text-base font-semibold text-foreground">
          Transformer Identity &amp; Nameplate Summary
        </h2>
        <dl className="grid grid-cols-2 md:grid-cols-4 gap-4 text-xs">
          <MetricItem label="Asset ID" value={asset.assetId} mono />
          <MetricItem label="Display Name" value={asset.displayName} />
          <MetricItem label="Asset Class" value={asset.assetClass} />
          <MetricItem
            label="Rated Power (kVA)"
            value={asset.ratedPowerKva !== null ? `${asset.ratedPowerKva} kVA` : 'UNKNOWN'}
          />
          <MetricItem label="Substation ID" value={asset.substationId ?? 'UNAVAILABLE'} mono />
          <MetricItem label="Feeder ID" value={asset.feederId ?? 'UNAVAILABLE'} mono />
          <MetricItem label="Latest Run ID" value={asset.latestRunId ?? 'NONE'} mono />
          <MetricItem label="Last Updated (UTC)" value={asset.lastUpdatedUtc ?? '—'} mono />
        </dl>
        <p className="text-[11px] text-muted-foreground">
          Missing parameters remain explicitly labeled <code className="font-mono">UNKNOWN</code> or <code className="font-mono">UNAVAILABLE</code> — GridPulse never substitutes default nameplate ratings or computes electrical values in the browser.
        </p>
      </Card>

      {/* Evidence-Separated Engineering Panels (No Fabricated Values) */}
      <section className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <MetricGroupCard
          title="Phase-Wise Electrical Measurements"
          evidence="MEASURED"
          description="RMS phase voltages (V_A/B/C), line currents (I_A/B/C), frequency (Hz), active/reactive/apparent power, and power factor."
          fields={[
            ['Phase Voltage (V_A / V_B / V_C)', '— V'],
            ['Line Current (I_A / I_B / I_C)', '— A'],
            ['Active / Reactive Power', '— kW / — kVAR'],
            ['Frequency / Power Factor', '— Hz / — ratio'],
          ]}
          unavailableReason="No validated telemetry timeseries is persisted for this asset (persistent storage provider deferred)."
        />
        <MetricGroupCard
          title="Loading & Overload Screening"
          evidence="CALCULATED"
          description="Deterministic loading ratio (L = S / S_rated), time-weighted average, peak loading timestamp, and OverloadCycle episodes."
          fields={[
            ['Loading Ratio (L)', '— pu'],
            ['Peak Loading', '— pu'],
            ['Loading State', 'UNKNOWN'],
            ['Overload Cycles', '—'],
          ]}
          unavailableReason="Requires a completed deterministic pipeline run linked to a stored telemetry batch."
        />
        <MetricGroupCard
          title="Phase Imbalance & Derating"
          evidence="CALCULATED"
          description="Symmetrical component VUF/CUF, phase deviation PVUR/CMUR, neutral current estimate, and configurable derating factor."
          fields={[
            ['VUF / PVUR', '— %'],
            ['CUF / CMUR', '— %'],
            ['Neutral Current', '— A'],
            ['Derating Factor', '— pu'],
          ]}
          unavailableReason="Requires synchronized three-phase magnitude/phasor observations."
        />
        <MetricGroupCard
          title="Thermal Measurements vs Modeled Estimates"
          evidence="MODELED"
          description="Strict separation between direct RTD temperatures (MEASURED) and IEEE C57.91 / IEC 60076-7 differential model outputs (MODELED)."
          fields={[
            ['Measured Ambient / Top-Oil (MEASURED)', '— °C / — °C'],
            ['Modeled Top-Oil / Hot-Spot (MODELED)', '— °C / — °C'],
            ['Aging Rate (F_AA / V)', '— ratio'],
            ['Loss of Life %', 'UNKNOWN'],
          ]}
          unavailableReason="Requires factory-test/asset-verified thermal parameters and continuous ambient history."
        />
      </section>

      {/* Anomaly Timeline Placeholder */}
      <Card className="p-6 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-foreground">Anomaly Timeline &amp; Evidence</h2>
            <p className="text-xs text-muted-foreground">
              Tracks M1–M7 detections with detector ID, UTC interval, score unit (ratio), quality, and evidence classification.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <EvidenceBadge evidence="INFERRED" />
            <Link href="/analytics" className="text-xs font-medium text-accent hover:underline">
              M1–M7 Reference →
            </Link>
          </div>
        </div>
        <EmptyStatePanel
          kind="insufficient"
          title="No Anomaly Timeline Loaded"
          detail="Run results and full event evidence artifacts require the deferred persistent storage and ingestion pipeline. Unevaluated detectors are never negative findings."
        />
      </Card>

      {/* Recommendations */}
      <section className="rounded-xl border border-[#dde3ee] bg-white overflow-hidden">
        <div className="px-6 py-4 border-b border-[#dde3ee] flex items-center justify-between">
          <h2 className="text-base font-semibold text-[#0e1f3d]">Operational Recommendations</h2>
          <Link href="/alerts" className="text-xs font-medium text-[#6347f5] hover:underline">
            Open Review Queue
          </Link>
        </div>
        {recs.length === 0 ? (
          <div className="p-6 text-sm text-[#52607a]">
            No persisted recommendations for this asset. An empty queue does not indicate healthy condition.
          </div>
        ) : (
          <ul className="divide-y divide-[#eef1f7]">
            {recs.map((r) => (
              <li key={r.recommendationId} className="px-6 py-4 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p className="text-sm font-medium text-[#0e1f3d]">
                    {r.title} {r.isSynthetic && <SyntheticBadge />}
                  </p>
                  <p className="text-xs font-mono text-[#52607a] mt-0.5">
                    {r.actionType} · {r.recommendationId}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <EvidenceBadge evidence={r.evidence} />
                  <QualityBadge quality={r.quality} />
                  <PriorityBadge priority={r.priority} />
                  <WorkflowStateBadge state={r.workflowState} />
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function MetricItem({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div>
      <dt className="text-[#52607a]">{label}</dt>
      <dd className={`mt-0.5 font-medium text-[#0e1f3d] ${mono ? 'font-mono break-all' : ''}`}>
        {value}
      </dd>
    </div>
  );
}

function MetricGroupCard({
  title,
  evidence,
  description,
  fields,
  unavailableReason,
}: {
  title: string;
  evidence: string;
  description: string;
  fields: [string, string][];
  unavailableReason: string;
}) {
  return (
    <Card className="p-5 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-foreground">{title}</h3>
        <EvidenceBadge evidence={evidence} />
      </div>
      <p className="text-xs text-muted-foreground leading-relaxed">{description}</p>
      <dl className="grid grid-cols-2 gap-3 rounded-lg bg-secondary/60 p-3 text-xs">
        {fields.map(([k, v]) => (
          <div key={k}>
            <dt className="text-muted-foreground">{k}</dt>
            <dd className="font-mono font-medium text-foreground mt-0.5">{v}</dd>
          </div>
        ))}
      </dl>
      <p className="text-[11px] text-[var(--status-warning)] bg-[var(--status-warning-bg)] border border-[var(--status-warning-border)] rounded-md px-3 py-2">
        {unavailableReason}
      </p>
    </Card>
  );
}
