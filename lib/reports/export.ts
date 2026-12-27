/**
 * GridPulse — Client-Safe Deterministic Report Export Helpers (Stage 7D.7)
 * Pure functions with zero external dependencies for JSON, formula-safe CSV,
 * and XSS-escaped semantic HTML report exports.
 */

export interface ClientReportFinding {
  id: string;
  detectorId: string;
  severity: 'INFO' | 'WARNING' | 'CRITICAL';
  channel: string;
  quality: string;
  evidence: string;
  message: string;
}

export interface ClientReportRecommendation {
  id: string;
  actionType: string;
  priority: string;
  quality: string;
  evidence: string;
  requiresHumanReview: boolean;
  title: string;
}

export interface ClientReportViewModel {
  schemaVersion: 'gridpulse.report.v1';
  reportId: string;
  reportType: string;
  storageStatus: 'IN_MEMORY_GENERATED';
  isSynthetic: boolean;
  runId: string;
  assetId: string;
  generationTimestampUtc: string;
  telemetryDigest: string;
  configDigest: string;
  requiresHumanReview: boolean;
  evidenceCounts: Record<string, number>;
  qualityCounts: Record<string, number>;
  criticalIssues: Array<{ code: string; stage: string; message: string }>;
  anomalies: ClientReportFinding[];
  recommendations: ClientReportRecommendation[];
  missingDataDisclosures: string[];
  knownLimitations: string[];
  unsupportedExports: string[];
}

const CSV_TRIGGERS = new Set(['=', '+', '-', '@', '\t', '\r', '\n']);

export function sanitizeCsvCell(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') {
    return Number.isFinite(value) ? String(value) : JSON.stringify({ $number: String(value) });
  }
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  if (!text) return '';
  const needsPrefix = CSV_TRIGGERS.has(text[0]) || CSV_TRIGGERS.has(text.trimStart()[0] ?? '');
  const safe = needsPrefix ? `'${text}` : text;
  if (/[",\n\r]/.test(safe)) {
    return `"${safe.replace(/"/g, '""')}"`;
  }
  return safe;
}

export function escapeHtml(value: unknown): string {
  if (value === null || value === undefined) return '—';
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function buildReportJsonExport(report: ClientReportViewModel): string {
  return JSON.stringify(report, null, 2);
}

export function buildAnomaliesCsvExport(report: ClientReportViewModel): string {
  const header = ['event_id', 'detector_id', 'severity', 'channel', 'quality', 'evidence', 'message'];
  const lines = [header.join(',')];
  for (const a of report.anomalies) {
    lines.push(
      [a.id, a.detectorId, a.severity, a.channel, a.quality, a.evidence, a.message]
        .map(sanitizeCsvCell)
        .join(','),
    );
  }
  return `${lines.join('\n')}\n`;
}

export function buildReportHtmlExport(report: ClientReportViewModel): string {
  const synthBanner = report.isSynthetic
    ? '<p role="alert" style="background:#fff7e6;border:1px solid #f59e0b;padding:8px 12px;border-radius:6px;"><strong>SYNTHETIC DATA ONLY:</strong> Synthetic validation is NOT field validation.</p>'
    : '';
  const critList = report.criticalIssues.length
    ? report.criticalIssues.map((i) => `<li><strong>${escapeHtml(i.code)}</strong> (${escapeHtml(i.stage)}): ${escapeHtml(i.message)}</li>`).join('')
    : '<li>None reported.</li>';
  const anomRows = report.anomalies.length
    ? report.anomalies
        .map(
          (a) =>
            `<tr><td>${escapeHtml(a.id)}</td><td>${escapeHtml(a.detectorId)}</td><td>${escapeHtml(a.severity)}</td><td>${escapeHtml(a.channel)}</td><td>${escapeHtml(a.quality)}</td><td>${escapeHtml(a.evidence)}</td><td>${escapeHtml(a.message)}</td></tr>`,
        )
        .join('')
    : '<tr><td colspan="7">No anomaly findings.</td></tr>';
  const recRows = report.recommendations.length
    ? report.recommendations
        .map(
          (r) =>
            `<tr><td>${escapeHtml(r.id)}</td><td>${escapeHtml(r.actionType)}</td><td>${escapeHtml(r.priority)}</td><td>${escapeHtml(r.quality)}</td><td>${escapeHtml(r.evidence)}</td><td>${escapeHtml(r.requiresHumanReview)}</td><td>${escapeHtml(r.title)}</td></tr>`,
        )
        .join('')
    : '<tr><td colspan="7">No recommendations.</td></tr>';
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';">
<title>GridPulse Report — ${escapeHtml(report.reportId)}</title>
<style>body{font-family:system-ui,sans-serif;color:#0e1f3d;margin:24px;}table{width:100%;border-collapse:collapse;margin:8px 0;}th,td{border:1px solid #dde3ee;padding:6px;text-align:left;}th{background:#f5f7fb;}</style>
</head>
<body>
<main>
<h1>GridPulse Report — ${escapeHtml(report.reportType)}</h1>
${synthBanner}
<p><strong>Run ID:</strong> ${escapeHtml(report.runId)} | <strong>Asset:</strong> ${escapeHtml(report.assetId)} | <strong>Storage:</strong> ${escapeHtml(report.storageStatus)} | <strong>Human Review Required:</strong> ${escapeHtml(report.requiresHumanReview)}</p>
<h2>Critical Issues</h2><ul>${critList}</ul>
<h2>Anomaly Findings</h2><table><caption>Anomaly events</caption><thead><tr><th scope="col">ID</th><th scope="col">Detector</th><th scope="col">Severity</th><th scope="col">Channel</th><th scope="col">Quality</th><th scope="col">Evidence</th><th scope="col">Message</th></tr></thead><tbody>${anomRows}</tbody></table>
<h2>Recommendations</h2><table><caption>Operational recommendations</caption><thead><tr><th scope="col">ID</th><th scope="col">Action</th><th scope="col">Priority</th><th scope="col">Quality</th><th scope="col">Evidence</th><th scope="col">Human Review</th><th scope="col">Title</th></tr></thead><tbody>${recRows}</tbody></table>
<h2>Missing-Data Disclosures</h2><ul>${report.missingDataDisclosures.map((d) => `<li>${escapeHtml(d)}</li>`).join('')}</ul>
<h2>Known Limitations</h2><ul>${report.knownLimitations.map((l) => `<li>${escapeHtml(l)}</li>`).join('')}</ul>
</main>
</body>
</html>\n`;
}

/**
 * Deterministic SYNTHETIC demonstration preview fixture.
 * Clearly labeled synthetic — NEVER represents real utility telemetry or storage.
 */
export const SYNTHETIC_PREVIEW_REPORT: ClientReportViewModel = {
  schemaVersion: 'gridpulse.report.v1',
  reportId: 'rpt-synth-preview-stage7d',
  reportType: 'TRANSFORMER_OPERATIONAL_ASSESSMENT',
  storageStatus: 'IN_MEMORY_GENERATED',
  isSynthetic: true,
  runId: 'run-synth-preview-00000000',
  assetId: 'TX-SYNTH-PREVIEW-01',
  generationTimestampUtc: '2026-07-15T00:00:00+00:00',
  telemetryDigest: 'unavailable-in-static-preview',
  configDigest: 'unavailable-in-static-preview',
  requiresHumanReview: true,
  evidenceCounts: { MEASURED: 6, CALCULATED: 3, MODELED: 2 },
  qualityCounts: { GOOD: 9, SUSPECT: 2 },
  criticalIssues: [],
  anomalies: [
    {
      id: 'evt-synth-preview-01',
      detectorId: 'M4_THERMAL_RESIDUAL',
      severity: 'WARNING',
      channel: 'top_oil_temp',
      quality: 'GOOD',
      evidence: 'MODELED',
      message: 'SYNTHETIC PREVIEW: Measured top-oil diverged from one-step-ahead modeled reference.',
    },
  ],
  recommendations: [
    {
      id: 'rec-synth-preview-01',
      actionType: 'ENGINEERING_REVIEW',
      priority: 'MEDIUM',
      quality: 'GOOD',
      evidence: 'MODELED',
      requiresHumanReview: true,
      title: 'SYNTHETIC PREVIEW: Review thermal residual finding with engineering staff',
    },
  ],
  missingDataDisclosures: [
    'This is a static synthetic UI preview fixture, not a live pipeline run.',
    'Persistent audit storage, database IDs, and maintenance history are not configured.',
  ],
  knownLimitations: [
    'SYNTHETIC DATA ONLY: Not field-validated utility telemetry or customer results.',
    'PDF export is NOT implemented; supported client exports are JSON, CSV, and semantic HTML.',
    'All recommendations require human engineering review.',
  ],
  unsupportedExports: ['PDF'],
};
