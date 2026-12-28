'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { AppShell } from '@/components/domain/app-shell';

interface HealthPayload {
  ok: boolean;
  service: string;
  status: string;
}

export default function PlatformLandingPage() {
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch('/api/health')
      .then(async (res) => {
        if (!res.ok) throw new Error('Health probe unavailable.');
        const json = (await res.json()) as HealthPayload;
        setHealth(json);
      })
      .catch(() => setError('Unable to reach public liveness endpoint /api/health.'));
  }, []);

  return (
    <AppShell
      title="Distribution Asset Intelligence Layer"
      subtitle="Deterministic electrical engineering, anomaly screening, and human-reviewed decision support for distribution transformers."
    >
      {error && (
        <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
          {error}
        </div>
      )}

      <section aria-label="Platform status summary" className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
        <InfoCard
          label="Web Service Liveness"
          value={health?.ok ? 'Online' : error ? 'Unavailable' : 'Checking...'}
          detail="Reported via minimal public /api/health probe (no configuration or secret exposure)."
          tone={health?.ok ? 'ok' : error ? 'error' : 'neutral'}
        />
        <InfoCard
          label="Scientific Architecture"
          value="3-Tier Separated"
          detail="Deterministic physics -> statistical anomaly screening -> bounded grounded explanations."
          tone="neutral"
        />
        <InfoCard
          label="Infrastructure Selection"
          value="Provider Deferred"
          detail="Database, authentication, and persistent storage providers remain deferred pending founder evaluation."
          tone="warn"
        />
        <InfoCard
          label="Operational Control"
          value="Human Review Only"
          detail="No autonomous electrical switching, protection control, or unverified fault diagnosis."
          tone="neutral"
        />
      </section>

      <section aria-labelledby="protected-workspace-heading" className="rounded-xl border border-[#dde3ee] bg-white p-6 space-y-4">
        <div>
          <h2 id="protected-workspace-heading" className="text-base font-semibold text-[#0e1f3d]">
            Protected Workspace &amp; Evidence Boundaries
          </h2>
          <p className="mt-1 text-sm text-[#52607a] leading-relaxed">
            Tenant operational views, transformer telemetry, recommendations, and administrative
            diagnostics require verified server authentication. Unauthenticated visitors cannot
            enumerate internal environment variables, integration flags, or tenant records.
          </p>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
          <div className="rounded-lg border border-[#eef1f7] bg-[#f5f7fb] p-4 space-y-1">
            <p className="font-semibold text-[#0e1f3d]">Evidence Classifications</p>
            <p className="text-[#52607a]">
              Every output retains explicit MEASURED, CALCULATED, MODELED, INFERRED, or UNKNOWN labels.
            </p>
          </div>
          <div className="rounded-lg border border-[#eef1f7] bg-[#f5f7fb] p-4 space-y-1">
            <p className="font-semibold text-[#0e1f3d]">Local / Synthetic Scope</p>
            <p className="text-[#52607a]">
              Current scientific verification uses synthetic datasets only; field validation has not started.
            </p>
          </div>
          <div className="rounded-lg border border-[#eef1f7] bg-[#f5f7fb] p-4 space-y-1">
            <p className="font-semibold text-[#0e1f3d]">Admin Diagnostics</p>
            <p className="text-[#52607a]">
              Integration readiness and configuration status are restricted to PLATFORM_ADMIN at /admin.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap gap-2 pt-1">
          <Link
            href="/dashboard"
            className="rounded-lg bg-[#6347f5] px-4 py-2 text-xs font-medium text-white hover:bg-[#5238dc]"
          >
            Operational Overview
          </Link>
          <Link
            href="/assets"
            className="rounded-lg border border-[#dde3ee] bg-white px-4 py-2 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
          >
            Assets
          </Link>
          <Link
            href="/alerts"
            className="rounded-lg border border-[#dde3ee] bg-white px-4 py-2 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
          >
            Recommendations
          </Link>
          <Link
            href="/analytics"
            className="rounded-lg border border-[#dde3ee] bg-white px-4 py-2 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
          >
            Analytics
          </Link>
          <Link
            href="/reports"
            className="rounded-lg border border-[#dde3ee] bg-white px-4 py-2 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
          >
            Reports
          </Link>
        </div>
      </section>
    </AppShell>
  );
}

function InfoCard({
  label,
  value,
  detail,
  tone,
}: {
  label: string;
  value: string;
  detail: string;
  tone: 'ok' | 'warn' | 'error' | 'neutral';
}) {
  const dot =
    tone === 'ok'
      ? 'bg-emerald-500'
      : tone === 'warn'
        ? 'bg-amber-400'
        : tone === 'error'
          ? 'bg-red-500'
          : 'bg-[#6347f5]';
  return (
    <div className="rounded-xl border border-[#dde3ee] bg-white p-5">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-medium uppercase tracking-wide text-[#52607a]">{label}</p>
        <span aria-hidden="true" className={`h-2.5 w-2.5 rounded-full ${dot}`} />
      </div>
      <p className="mt-2 text-lg font-semibold text-[#0e1f3d]">{value}</p>
      <p className="mt-1 text-xs text-[#52607a] leading-relaxed">{detail}</p>
    </div>
  );
}
