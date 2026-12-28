'use client';

import Link from 'next/link';
import { useState } from 'react';
import { EmptyStatePanel, EvidenceBadge, PriorityBadge, QualityBadge, SyntheticBadge } from '@/components/domain/status-badges';
import { Alert } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { DataTable, type DataTableColumn } from '@/components/ui/data-table';
import { summarizeReportTraceability } from '@/lib/product/catalog';
import {
  buildAnomaliesCsvExport,
  buildReportHtmlExport,
  buildReportJsonExport,
  SYNTHETIC_PREVIEW_REPORT,
  type ClientReportFinding,
  type ClientReportRecommendation,
} from '@/lib/reports/export';

interface ExportContractRow {
  name: string;
  schema: string;
  contents: string;
}

const EXPORT_CONTRACTS: ExportContractRow[] = [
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

const CONTRACT_COLUMNS: DataTableColumn<ExportContractRow>[] = [
  { key: 'name', header: 'Format', render: (r) => <span className="font-medium text-foreground whitespace-nowrap">{r.name}</span> },
  { key: 'schema', header: 'Schema', render: (r) => <span className="font-mono text-xs text-muted-foreground">{r.schema}</span> },
  { key: 'contents', header: 'Contents', render: (r) => <span className="text-xs text-muted-foreground">{r.contents}</span> },
];

const FINDING_COLUMNS: DataTableColumn<ClientReportFinding>[] = [
  { key: 'id', header: 'Event ID', sortValue: (r) => r.id, render: (r) => <span className="font-mono text-xs">{r.id}</span> },
  { key: 'detectorId', header: 'Detector', sortValue: (r) => r.detectorId, render: (r) => <span className="font-mono text-xs">{r.detectorId}</span> },
  { key: 'severity', header: 'Severity', sortValue: (r) => r.severity, render: (r) => <span className="text-xs font-medium">{r.severity}</span> },
  { key: 'quality', header: 'Quality', sortValue: (r) => r.quality, render: (r) => <QualityBadge quality={r.quality} /> },
  { key: 'evidence', header: 'Evidence', sortValue: (r) => r.evidence, render: (r) => <EvidenceBadge evidence={r.evidence} /> },
  { key: 'message', header: 'Observation', render: (r) => <span className="text-xs text-muted-foreground">{r.message}</span> },
];

const RECOMMENDATION_COLUMNS: DataTableColumn<ClientReportRecommendation>[] = [
  { key: 'id', header: 'Rec ID', sortValue: (r) => r.id, render: (r) => <span className="font-mono text-xs">{r.id}</span> },
  { key: 'actionType', header: 'Action Class', sortValue: (r) => r.actionType, render: (r) => <span className="font-mono text-xs">{r.actionType}</span> },
  { key: 'priority', header: 'Priority', sortValue: (r) => r.priority, render: (r) => <PriorityBadge priority={r.priority} /> },
  { key: 'quality', header: 'Quality', sortValue: (r) => r.quality, render: (r) => <QualityBadge quality={r.quality} /> },
  { key: 'evidence', header: 'Evidence', sortValue: (r) => r.evidence, render: (r) => <EvidenceBadge evidence={r.evidence} /> },
  { key: 'title', header: 'Title', render: (r) => <span className="text-xs text-foreground">{r.title}</span> },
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
  const trace = summarizeReportTraceability(report);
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
      <Alert variant="warning" title="SYNTHETIC PREVIEW — NOT FIELD DATA · IN-MEMORY ONLY">
        Persistent audit storage is not configured. The preview below uses a deterministic synthetic
        fixture (<code className="font-mono">{report.assetId}</code>) to demonstrate real client-side
        JSON, CSV, and HTML exports. No files are stored on a server and PDF export is not implemented.
      </Alert>

      <Card role="region" aria-labelledby="report-preview-heading">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle id="report-preview-heading">{report.reportType}</CardTitle>
              <SyntheticBadge />
            </div>
            <CardDescription className="font-mono">
              {report.reportId} · Run {report.runId} · Asset {report.assetId} · {report.generationTimestampUtc}
            </CardDescription>
          </div>
          <div className="flex flex-wrap gap-2" role="group" aria-label="Export report formats">
            <Button type="button" size="sm" onClick={() => handleExport('json')}>
              Export JSON
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => handleExport('csv')}>
              Export CSV
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => handleExport('html')}>
              Export HTML
            </Button>
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          {exportStatus ? <Alert variant="success">{exportStatus}</Alert> : null}
          {exportError ? <Alert variant="error">{exportError}</Alert> : null}

          <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 text-xs">
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="font-semibold text-foreground">Storage &amp; Schema</dt>
              <dd className="mt-1 font-mono text-muted-foreground break-all">
                {report.schemaVersion} · {report.storageStatus}
              </dd>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="font-semibold text-foreground">Telemetry Digest</dt>
              <dd className="mt-1 font-mono text-muted-foreground break-all">
                {trace.hasTelemetryDigest ? report.telemetryDigest : 'Unavailable (static preview)'}
              </dd>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="font-semibold text-foreground">Config Digest</dt>
              <dd className="mt-1 font-mono text-muted-foreground break-all">
                {trace.hasConfigDigest ? report.configDigest : 'Unavailable (static preview)'}
              </dd>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="font-semibold text-foreground">Unsupported Exports</dt>
              <dd className="mt-1 font-mono text-muted-foreground">
                {report.unsupportedExports.length > 0 ? report.unsupportedExports.join(', ') : 'None'}
              </dd>
            </div>
          </dl>

          <div className="grid gap-3 sm:grid-cols-3 text-xs">
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <p className="font-semibold text-foreground">Human Review</p>
              <p className="mt-1 text-muted-foreground">
                {report.requiresHumanReview ? 'Mandatory engineering review required' : 'Not required'}
              </p>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <p className="font-semibold text-foreground">Evidence Labels</p>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {Object.entries(report.evidenceCounts).map(([k, v]) => (
                  <span key={k} className="inline-flex items-center gap-1">
                    <EvidenceBadge evidence={k} />
                    <span className="font-mono text-muted-foreground">{v}</span>
                  </span>
                ))}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <p className="font-semibold text-foreground">Quality Labels</p>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {Object.entries(report.qualityCounts).map(([k, v]) => (
                  <span key={k} className="inline-flex items-center gap-1">
                    <QualityBadge quality={k} />
                    <span className="font-mono text-muted-foreground">{v}</span>
                  </span>
                ))}
              </div>
            </div>
          </div>

          <div className="text-xs text-muted-foreground space-y-2">
            <p className="font-semibold text-foreground">
              Findings Summary: Critical issues {report.criticalIssues.length} · Anomaly findings {report.anomalies.length} · Recommendations {report.recommendations.length}
            </p>
            <p className="font-semibold text-foreground pt-1">Missing-Data Disclosures</p>
            <ul className="list-disc pl-5 space-y-0.5">
              {report.missingDataDisclosures.map((d) => (
                <li key={d}>{d}</li>
              ))}
            </ul>
            <p className="font-semibold text-foreground pt-1">Known Limitations</p>
            <ul className="list-disc pl-5 space-y-0.5">
              {report.knownLimitations.map((l) => (
                <li key={l}>{l}</li>
              ))}
            </ul>
          </div>
        </CardContent>

        <DataTable
          caption="Synthetic preview anomaly findings"
          rows={report.anomalies}
          columns={FINDING_COLUMNS}
          getRowKey={(r) => r.id}
          emptyMessage="No anomaly findings in this preview."
        />
        <div className="border-t border-border pt-2">
          <p className="px-5 py-2 text-xs font-semibold text-foreground">
            Traceable Recommendations (Synthetic Preview)
          </p>
          <DataTable
            caption="Synthetic preview operational recommendations"
            rows={report.recommendations}
            columns={RECOMMENDATION_COLUMNS}
            getRowKey={(r) => r.id}
            emptyMessage="No recommendations in this preview."
          />
        </div>
        <div className="flex flex-wrap gap-3 border-t border-border px-5 py-3 text-xs text-muted-foreground">
          <Link href="/assets" className="font-medium text-accent hover:underline">Asset Registry →</Link>
          <Link href="/analytics" className="font-medium text-accent hover:underline">CSV &amp; M1–M7 Specs →</Link>
          <Link href="/alerts" className="font-medium text-accent hover:underline">Decision Queue →</Link>
        </div>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Supported Export Contracts</CardTitle>
          <CardDescription>
            Provider-independent deterministic formats. PDF export is explicitly unavailable.
          </CardDescription>
        </CardHeader>
        <DataTable
          caption="GridPulse scientific export contracts and schema formats"
          rows={EXPORT_CONTRACTS}
          columns={CONTRACT_COLUMNS}
          getRowKey={(r) => r.name}
        />
      </Card>

      <EmptyStatePanel
        kind="no_data"
        title="No Persistent Audit Artifacts Available"
        detail="Persistent blob storage provider selection remains paused. Durable audit artifact download links stay disabled until SHA-256 read-back storage is configured."
      />
    </div>
  );
}
