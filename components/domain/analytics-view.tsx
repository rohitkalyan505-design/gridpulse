'use client';

import Link from 'next/link';
import { EmptyStatePanel, EvidenceBadge } from '@/components/domain/status-badges';
import { Alert } from '@/components/ui/alert';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { DataTable, type DataTableColumn } from '@/components/ui/data-table';
import {
  ANOMALY_DETECTOR_CATALOG,
  CSV_ALLOWED_UNIT_RULES,
  CSV_INGESTION_LIMITS,
  EVIDENCE_DEFINITIONS,
  type AnomalyDetectorReference,
  type CsvUnitRule,
} from '@/lib/product/catalog';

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

const DETECTOR_COLUMNS: DataTableColumn<AnomalyDetectorReference>[] = [
  { key: 'detectorId', header: 'Detector ID', sortValue: (d) => d.detectorId, render: (d) => <span className="font-mono text-xs font-medium text-foreground whitespace-nowrap">{d.detectorId}</span> },
  { key: 'family', header: 'Family', sortValue: (d) => d.family, render: (d) => <span className="text-xs font-medium text-foreground whitespace-nowrap">{d.family}</span> },
  { key: 'evidence', header: 'Primary Evidence', sortValue: (d) => d.primaryEvidence, render: (d) => <EvidenceBadge evidence={d.primaryEvidence} /> },
  { key: 'unevaluated', header: 'Unevaluated ≠ Clean', render: (d) => <span className="text-xs text-muted-foreground">{d.unevaluatedNote}</span> },
  { key: 'guidance', header: 'Verification Guidance', render: (d) => <span className="text-xs text-muted-foreground">{d.verificationGuidance}</span> },
];

const CSV_UNIT_COLUMNS: DataTableColumn<CsvUnitRule>[] = [
  { key: 'measurementType', header: 'Measurement Type', sortValue: (u) => u.measurementType, render: (u) => <span className="text-xs font-medium text-foreground">{u.measurementType}</span> },
  { key: 'allowedUnits', header: 'Accepted Case-Sensitive Units', render: (u) => <span className="font-mono text-xs text-foreground">{u.allowedUnits.join(', ')}</span> },
];

export function AnalyticsView() {
  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>Evidence Classification Guide</CardTitle>
          <CardDescription>
            Every scientific output preserves strict evidence provenance and never blends measured readings with modeled or inferred estimates.
          </CardDescription>
        </CardHeader>
        <CardContent className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-5 gap-3">
          {EVIDENCE_DEFINITIONS.map((ev) => (
            <div key={ev.code} className="rounded-lg border border-border bg-secondary/40 p-3 space-y-1.5">
              <EvidenceBadge evidence={ev.code} />
              <p className="text-xs text-foreground leading-snug">{ev.meaning}</p>
              <p className="text-[11px] text-muted-foreground">{ev.example}</p>
            </div>
          ))}
        </CardContent>
      </Card>

      <section aria-labelledby="analysis-modules-heading" className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <h2 id="analysis-modules-heading" className="sr-only">Analysis Modules</h2>
        {ANALYSIS_MODULES.map((m) => (
          <Card key={m.title} className="p-5 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-foreground">{m.title}</h3>
              <EvidenceBadge evidence={m.evidence} />
            </div>
            <p className="text-xs text-muted-foreground leading-relaxed">{m.detail}</p>
            <p className="text-[11px] font-mono text-muted-foreground">Canonical units: {m.units}</p>
          </Card>
        ))}
      </section>

      <Card>
        <CardHeader>
          <CardTitle>M1–M7 Anomaly Detector Reference</CardTitle>
          <CardDescription>
            Specification of implemented deterministic and statistical detectors. A skipped detector or missing baseline is never reported as a clean result.
          </CardDescription>
        </CardHeader>
        <DataTable
          caption="GridPulse M1 through M7 anomaly detector catalog"
          rows={ANOMALY_DETECTOR_CATALOG}
          columns={DETECTOR_COLUMNS}
          getRowKey={(d) => d.detectorId}
          searchPlaceholder="Filter detectors..."
          extractSearchText={(d) => `${d.detectorId} ${d.family} ${d.primaryEvidence} ${d.method} ${d.verificationGuidance}`}
        />
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Offline CSV Telemetry Intake Specification</CardTitle>
          <CardDescription>
            Python standard-library adapter (<code className="font-mono">scientific/ingestion/csv_adapter.py</code>) — offline normalization only.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <Alert variant="warning" title="No HTTP Upload Endpoint & No Historical Persistence">
            Browser file upload is intentionally unavailable until storage and authentication providers are selected.
            Offline CSV parsing validates rows in memory, attaches <code className="font-mono">raw_source_sha256</code>, and isolates errors by logical <code className="font-mono">csv_row_number</code> and physical line.
          </Alert>
          <dl className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="text-muted-foreground">Required Explicit Mapping</dt>
              <dd className="mt-1 font-mono text-foreground">asset_id_column, timestamp_column, measurement_columns, unit_map</dd>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="text-muted-foreground">Timestamp Rule</dt>
              <dd className="mt-1 text-foreground">Strict UTC (<code className="font-mono">Z</code> / <code className="font-mono">+00:00</code>) unless caller declares <code className="font-mono">source_utc_offset</code>.</dd>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="text-muted-foreground">Resource Ceilings</dt>
              <dd className="mt-1 font-mono text-foreground">
                {Math.round(CSV_INGESTION_LIMITS.maxInputBytes / (1024 * 1024))} MiB · {CSV_INGESTION_LIMITS.maxRows.toLocaleString()} rows · {CSV_INGESTION_LIMITS.maxFieldBytes.toLocaleString()} B/field
              </dd>
            </div>
            <div className="rounded-lg border border-border bg-secondary/40 p-3">
              <dt className="text-muted-foreground">Numeric / Header Rules</dt>
              <dd className="mt-1 text-foreground">Empty = missing; rejects <code className="font-mono">NaN</code>/<code className="font-mono">Inf</code>/booleans, blank &amp; duplicate headers.</dd>
            </div>
          </dl>
        </CardContent>
        <DataTable
          caption="Allowed case-sensitive CSV telemetry units by measurement type"
          rows={CSV_ALLOWED_UNIT_RULES}
          columns={CSV_UNIT_COLUMNS}
          getRowKey={(u) => u.measurementType}
        />
      </Card>

      <EmptyStatePanel
        kind="no_data"
        title="No Time-Series Runs Available"
        detail="Historical telemetry charts and interactive drill-downs require ingested tenant data and a selected persistent storage provider. Zero fabricated sample curves are shown."
      />
      <p className="text-center text-xs text-muted-foreground">
        See <Link href="/reports" className="font-medium text-accent hover:underline">Reports &amp; Exports</Link> for deterministic synthetic preview downloads or <Link href="/alerts" className="font-medium text-accent hover:underline">Recommendations</Link> for decision-support review.
      </p>
    </div>
  );
}
