'use client';

import { useState } from 'react';
import { EmptyStatePanel } from '@/components/domain/status-badges';
import {
  buildAnomaliesCsvExport,
  buildReportHtmlExport,
  buildReportJsonExport,
  SYNTHETIC_PREVIEW_REPORT,
} from '@/lib/reports/export';

const EXPORT_CONTRACTS = [
  {
    name: 'Deterministic Engineering Report (JSON)',
    schema: 'gridpulse.report.v1',
    contents: 'Traceable run/config/telemetry digests, evidence & quality counts, critical issues, anomalies, recommendations, limitations, and disclosures.',
  },
  {
    name: 'Tabular Report Export (CSV)',
    schema: 'gridpulse.report.v1 (RFC 4180)',
    contents: 'Explicit unit, quality, and evidence columns with spreadsheet formula-injection neutralization.',
  },
  {
    name: 'Self-Contained Report (HTML)',
    schema: 'gridpulse.report.v1 (Semantic HTML5 + CSP)',
    contents: 'Accessible offline-ready report with full HTML escaping and zero external scripts, fonts, or CDNs.',
  },
  {
    name: 'PDF Export',
    schema: 'NOT IMPLEMENTED (Future Work)',
    contents: 'PDF generation is intentionally deferred until a deterministic server-side renderer is approved.',
  },
];

function triggerBrowserDownload(content: string, filename: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = 'noopener';
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ReportsView() {
  const report = SYNTHETIC_PREVIEW_REPORT;
  const [exportStatus, setExportStatus] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const handleExport = (kind: 'json' | 'csv' | 'html') => {
    setExportError(null);
    try {
      if (kind === 'json') {
        triggerBrowserDownload(buildReportJsonExport(report), `${report.reportId}.json`, 'application/json;charset=utf-8');
        setExportStatus('Prepared in-memory synthetic JSON export.');
      } else if (kind === 'csv') {
        triggerBrowserDownload(buildAnomaliesCsvExport(report), `${report.reportId}-anomalies.csv`, 'text/csv;charset=utf-8');
        setExportStatus('Prepared in-memory synthetic CSV export (formula-safe).');
      } else {
        triggerBrowserDownload(buildReportHtmlExport(report), `${report.reportId}.html`, 'text/html;charset=utf-8');
        setExportStatus('Prepared in-memory synthetic HTML export (escaped, CSP-hardened).');
      }
    } catch (err) {
      setExportStatus(null);
      setExportError(err instanceof Error ? err.message : 'Export failed.');
    }
  };

  return (
    <div className="space-y-6">
      <div
        role="alert"
        className="rounded-xl border border-amber-300 bg-amber-50 px-5 py-4 text-sm text-amber-950"
      >
        <p className="font-semibold">SYNTHETIC PREVIEW — NOT FIELD DATA · IN-MEMORY ONLY</p>
        <p className="mt-1 text-xs">
          Persistent audit storage is not configured. The preview below uses a deterministic synthetic
          fixture (<code className="font-mono">{report.assetId}</code>) to demonstrate real client-side
          JSON, CSV, and HTML exports. No files are stored on a server and PDF export is not implemented.
        </p>
      </div>

      <section
        aria-labelledby="report-preview-heading"
        className="rounded-xl border border-[#dde3ee] bg-white p-5 space-y-4"
      >
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 id="report-preview-heading" className="text-base font-semibold text-[#0e1f3d]">
              {report.reportType}
            </h2>
            <p className="text-xs text-[#52607a] mt-0.5 font-mono">
              {report.reportId} · Run {report.runId} · Asset {report.assetId} · {report.generationTimestampUtc}
            </p>
          </div>
          <div className="flex flex-wrap gap-2" role="group" aria-label="Export report formats">
            <button
              type="button"
              onClick={() => handleExport('json')}
              className="rounded-lg border border-[#0e1f3d] bg-[#0e1f3d] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#1a3159] focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-[#0e1f3d]"
            >
              Export JSON
            </button>
            <button
              type="button"
              onClick={() => handleExport('csv')}
              className="rounded-lg border border-[#cbd5e1] bg-white px-3 py-1.5 text-xs font-medium text-[#0e1f3d] hover:bg-[#f5f7fb] focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-[#0e1f3d]"
            >
              Export CSV
            </button>
            <button
              type="button"
              onClick={() => handleExport('html')}
              className="rounded-lg border border-[#cbd5e1] bg-white px-3 py-1.5 text-xs font-medium text-[#0e1f3d] hover:bg-[#f5f7fb] focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-[#0e1f3d]"
            >
              Export HTML
            </button>
          </div>
        </div>

        {exportStatus ? (
          <p role="status" className="text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-md px-3 py-2">
            {exportStatus}
          </p>
        ) : null}
        {exportError ? (
          <p role="alert" className="text-xs text-red-800 bg-red-50 border border-red-200 rounded-md px-3 py-2">
            {exportError}
          </p>
        ) : null}

        <div className="grid gap-3 sm:grid-cols-3 text-xs">
          <div className="rounded-lg border border-[#eef1f7] bg-[#f9fbfe] p-3">
            <p className="font-semibold text-[#0e1f3d]">Human Review</p>
            <p className="mt-1 text-[#52607a]">
              {report.requiresHumanReview ? 'Mandatory engineering review required' : 'Not required'}
            </p>
          </div>
          <div className="rounded-lg border border-[#eef1f7] bg-[#f9fbfe] p-3">
            <p className="font-semibold text-[#0e1f3d]">Evidence Labels</p>
            <p className="mt-1 text-[#52607a]">
              {Object.entries(report.evidenceCounts).map(([k, v]) => `${k}: ${v}`).join(' · ')}
            </p>
          </div>
          <div className="rounded-lg border border-[#eef1f7] bg-[#f9fbfe] p-3">
            <p className="font-semibold text-[#0e1f3d]">Quality Labels</p>
            <p className="mt-1 text-[#52607a]">
              {Object.entries(report.qualityCounts).map(([k, v]) => `${k}: ${v}`).join(' · ')}
            </p>
          </div>
        </div>

        <div className="text-xs text-[#52607a] space-y-1">
          <p className="font-semibold text-[#0e1f3d]">Findings &amp; Recommendations</p>
          <p>
            Critical issues: {report.criticalIssues.length} · Anomaly findings: {report.anomalies.length} ·
            Recommendations: {report.recommendations.length}
          </p>
          <p className="font-semibold text-[#0e1f3d] pt-2">Missing-Data Disclosures</p>
          <ul className="list-disc pl-5 space-y-0.5">
            {report.missingDataDisclosures.map((d) => (
              <li key={d}>{d}</li>
            ))}
          </ul>
          <p className="font-semibold text-[#0e1f3d] pt-2">Known Limitations</p>
          <ul className="list-disc pl-5 space-y-0.5">
            {report.knownLimitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </div>
      </section>

      <section className="rounded-xl border border-[#dde3ee] bg-white overflow-x-auto">
        <div className="px-5 py-4 border-b border-[#dde3ee]">
          <h2 className="text-base font-semibold text-[#0e1f3d]">Supported Export Contracts</h2>
          <p className="text-xs text-[#52607a] mt-0.5">
            Provider-independent deterministic formats. PDF export is explicitly unavailable.
          </p>
        </div>
        <table className="w-full text-left text-sm">
          <caption className="sr-only">GridPulse scientific export contracts and schema formats</caption>
          <thead className="bg-[#f5f7fb] text-xs uppercase tracking-wide text-[#52607a] border-b border-[#dde3ee]">
            <tr>
              <th scope="col" className="px-5 py-3 font-medium">Format</th>
              <th scope="col" className="px-5 py-3 font-medium">Schema</th>
              <th scope="col" className="px-5 py-3 font-medium">Contents</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#eef1f7]">
            {EXPORT_CONTRACTS.map((c) => (
              <tr key={c.name} className="hover:bg-[#f9fbfe]">
                <td className="px-5 py-3 font-medium text-[#0e1f3d] whitespace-nowrap">{c.name}</td>
                <td className="px-5 py-3 font-mono text-xs text-[#52607a]">{c.schema}</td>
                <td className="px-5 py-3 text-xs text-[#52607a] max-w-md">{c.contents}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <EmptyStatePanel
        kind="no_data"
        title="No Persistent Audit Artifacts Available"
        detail="Persistent blob storage provider selection remains paused. Durable audit artifact download links stay disabled until SHA-256 read-back storage is configured."
      />
    </div>
  );
}
