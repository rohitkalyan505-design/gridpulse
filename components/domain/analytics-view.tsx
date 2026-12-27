'use client';

import { EmptyStatePanel, EvidenceBadge } from '@/components/domain/status-badges';

const ANALYSIS_MODULES = [
  {
    title: 'Loading Trends & Overload Cycles',
    evidence: 'CALCULATED',
    units: 'pu, kVA, s',
    detail: 'Forward-interval sample-and-hold time-weighted loading and discrete OverloadCycle tracking.',
  },
  {
    title: 'Phase Imbalance Analysis',
    evidence: 'CALCULATED',
    units: '%, A, pu',
    detail: 'Symmetrical components VUF/CUF (when phasors exist), PVUR/CMUR magnitude deviations, and neutral current.',
  },
  {
    title: 'Thermal Measured vs Modeled Divergence',
    evidence: 'MODELED',
    units: '°C, K, h, %',
    detail: 'IEEE C57.91 / IEC 60076-7 differential models plotted separately from direct RTD sensor readings.',
  },
  {
    title: 'Anomaly Timeline & Drift Screening (M1–M7)',
    evidence: 'INFERRED',
    units: 'ratio, s',
    detail: 'Deterministic excursions, rate-of-change, consistency checks, thermal residuals, integrity, baseline, and Theil–Sen/MK drift.',
  },
];

export function AnalyticsView() {
  return (
    <div className="space-y-6">
      <section className="rounded-xl border border-[#dde3ee] bg-white p-5 space-y-3">
        <h2 className="text-base font-semibold text-[#0e1f3d]">Evidence Classification Legend</h2>
        <div className="flex flex-wrap gap-2">
          {(['MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN'] as const).map((ev) => (
            <EvidenceBadge key={ev} evidence={ev} />
          ))}
        </div>
        <p className="text-xs text-[#52607a]">
          Charts never blend measured sensor data with modeled or inferred estimates on a single unlabeled series.
        </p>
      </section>

      <section className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {ANALYSIS_MODULES.map((m) => (
          <div key={m.title} className="rounded-xl border border-[#dde3ee] bg-white p-5 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-[#0e1f3d]">{m.title}</h3>
              <EvidenceBadge evidence={m.evidence} />
            </div>
            <p className="text-xs text-[#52607a] leading-relaxed">{m.detail}</p>
            <p className="text-[11px] font-mono text-[#52607a]">Canonical units: {m.units}</p>
          </div>
        ))}
      </section>

      <EmptyStatePanel
        kind="no_data"
        title="No Time-Series Runs Available"
        detail="Historical telemetry charts and interactive drill-downs require ingested tenant data and a selected persistent storage provider (deferred to Stage 7). Zero fabricated sample curves are shown."
      />
    </div>
  );
}
