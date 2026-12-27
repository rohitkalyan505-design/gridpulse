'use client';

import { EmptyStatePanel } from '@/components/domain/status-badges';

const EXPORT_CONTRACTS = [
  {
    name: 'Summary-Only Run Payload',
    schema: 'gridpulse.pipeline.compact.v1 (mode: SUMMARY_ONLY)',
    typicalSize: '~42 KB raw / ~5.2 KB gzip (independent of N)',
    contents: 'Run ID, asset ID, config & telemetry digests, stage status, validation, batch loading, paginated anomaly/decision assessments, exact issue counts, critical issues.',
  },
  {
    name: 'Compact Operational Payload',
    schema: 'gridpulse.pipeline.compact.v1 (mode: COMPACT_OPERATIONAL)',
    typicalSize: '~4.4 MB raw / ~201 KB gzip at N=2,880',
    contents: 'Includes per-record timeseries array (electrical, loading, thermal, imbalance) with readable {value, unit, quality, evidence} objects.',
  },
  {
    name: 'Full Lossless Audit Artifact',
    schema: 'ScientificPipelineResult.to_dict()',
    typicalSize: '~70.5 MB raw / ~1.92 MB gzip at N=2,880',
    contents: 'Complete lossless JSON audit archive with all measurement metadata, sensor IDs, provenance, and ungrouped issues.',
  },
  {
    name: 'Paginated Decision Recommendations',
    schema: 'gridpulse.decisions.compact.v1',
    typicalSize: 'Bounded by page_size / max_page_bytes',
    contents: 'Deterministically ordered recommendations with SHA-256 page_digest verification.',
  },
];

export function ReportsView() {
  return (
    <div className="space-y-6">
      <section className="rounded-xl border border-[#dde3ee] bg-white overflow-x-auto">
        <div className="px-5 py-4 border-b border-[#dde3ee]">
          <h2 className="text-base font-semibold text-[#0e1f3d]">Supported Export Contracts</h2>
          <p className="text-xs text-[#52607a] mt-0.5">
            Sizes measured on synthetic 13-channel distribution transformer datasets (5-minute intervals).
          </p>
        </div>
        <table className="w-full text-left text-sm">
          <caption className="sr-only">GridPulse scientific export contracts and schema formats</caption>
          <thead className="bg-[#f5f7fb] text-xs uppercase tracking-wide text-[#52607a] border-b border-[#dde3ee]">
            <tr>
              <th scope="col" className="px-5 py-3 font-medium">Format</th>
              <th scope="col" className="px-5 py-3 font-medium">Schema</th>
              <th scope="col" className="px-5 py-3 font-medium">Synthetic Size Ref.</th>
              <th scope="col" className="px-5 py-3 font-medium">Contents</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#eef1f7]">
            {EXPORT_CONTRACTS.map((c) => (
              <tr key={c.name} className="hover:bg-[#f9fbfe]">
                <td className="px-5 py-3 font-medium text-[#0e1f3d] whitespace-nowrap">{c.name}</td>
                <td className="px-5 py-3 font-mono text-xs text-[#52607a]">{c.schema}</td>
                <td className="px-5 py-3 text-xs text-[#52607a] whitespace-nowrap">{c.typicalSize}</td>
                <td className="px-5 py-3 text-xs text-[#52607a] max-w-md">{c.contents}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <EmptyStatePanel
        kind="no_data"
        title="No Verified Audit Artifacts Available for Download"
        detail="Persistent blob storage provider selection is deferred to Stage 7. Audit artifact download links remain unavailable until verified SHA-256 read-back storage is active."
      />
    </div>
  );
}
