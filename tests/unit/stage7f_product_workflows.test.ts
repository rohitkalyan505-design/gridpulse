import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {
  ANOMALY_DETECTOR_CATALOG,
  CSV_ALLOWED_UNIT_RULES,
  CSV_INGESTION_LIMITS,
  DECISION_ACTION_DEFINITIONS,
  describeAssetAssessmentState,
  EVIDENCE_DEFINITIONS,
  filterRecommendationsByFacet,
  PRIORITY_BAND_DEFINITIONS,
  summarizeReportTraceability,
} from '../../lib/product/catalog';
import { SYNTHETIC_PREVIEW_REPORT } from '../../lib/reports/export';

test('Stage 7F: evidence and priority definitions preserve locked J1/scientific boundaries', () => {
  assert.deepEqual(
    EVIDENCE_DEFINITIONS.map((e) => e.code),
    ['MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN'],
  );
  assert.deepEqual(
    PRIORITY_BAND_DEFINITIONS.map((p) => p.band),
    ['INFO', 'LOW', 'MEDIUM', 'HIGH', 'URGENT'],
  );
  for (const p of PRIORITY_BAND_DEFINITIONS) {
    assert.equal(p.impliesConfirmedFault, false);
  }
  const maint = DECISION_ACTION_DEFINITIONS.find((d) => d.actionType === 'MAINTENANCE_REVIEW');
  assert.ok(maint);
  assert.equal(maint.requiresCorroboration, true);
});

test('Stage 7F: anomaly detector catalog matches exact M1-M7 detector IDs', () => {
  assert.deepEqual(
    ANOMALY_DETECTOR_CATALOG.map((d) => d.detectorId),
    [
      'M1_EXCURSION',
      'M2_RATE_OF_CHANGE',
      'M3_CONSISTENCY',
      'M4_THERMAL_RESIDUAL',
      'M5_TELEMETRY_INTEGRITY',
      'M6_BASELINE_MAD',
      'M7_DRIFT',
    ],
  );
  const m6 = ANOMALY_DETECTOR_CATALOG.find((d) => d.detectorId === 'M6_BASELINE_MAD');
  assert.ok(m6?.unevaluatedNote.toLowerCase().includes('never as a healthy baseline'));
});

test('Stage 7F: CSV unit rules match scientific validation rules and stay offline-only', () => {
  assert.equal(CSV_INGESTION_LIMITS.uploadEndpointAvailable, false);
  assert.equal(CSV_INGESTION_LIMITS.maxInputBytes, 10 * 1024 * 1024);
  assert.equal(CSV_INGESTION_LIMITS.maxRows, 50_000);
  assert.equal(CSV_INGESTION_LIMITS.maxFieldBytes, 4_096);
  const currentRule = CSV_ALLOWED_UNIT_RULES.find((r) => r.measurementType.startsWith('Current'));
  assert.deepEqual(currentRule?.allowedUnits, ['A', 'mA', 'kA']);
  const pfRule = CSV_ALLOWED_UNIT_RULES.find((r) => r.measurementType.startsWith('Power Factor'));
  assert.deepEqual(pfRule?.allowedUnits, ['ratio', 'pu', 'percent', '%']);
});

test('Stage 7F: asset freshness descriptors never report missing/unassessed assets as healthy', () => {
  const noData = describeAssetAssessmentState('NO_DATA');
  assert.equal(noData.isMonitored, false);
  assert.match(noData.explanation, /does not imply healthy/i);

  const insuff = describeAssetAssessmentState('INSUFFICIENT_EVIDENCE');
  assert.equal(insuff.isMonitored, false);

  const unknown = describeAssetAssessmentState('UNEXPECTED_STATE');
  assert.equal(unknown.isMonitored, false);
  assert.match(unknown.explanation, /UNKNOWN/);

  const ok = describeAssetAssessmentState('SUCCEEDED');
  assert.equal(ok.isMonitored, true);
});

test('Stage 7F: filterRecommendationsByFacet filters by priority, state, and query', () => {
  const sample = [
    { priority: 'HIGH', workflowState: 'OPEN', assetId: 'TX-01', title: 'Thermal residual', actionType: 'ENGINEERING_REVIEW' },
    { priority: 'LOW', workflowState: 'RESOLVED', assetId: 'TX-02', title: 'Minor gap', actionType: 'DATA_QUALITY_INVESTIGATION' },
    { priority: 'MEDIUM', workflowState: 'OPEN', assetId: 'TX-03', title: 'Drift screening', actionType: 'INCREASED_MONITORING' },
  ];
  assert.equal(filterRecommendationsByFacet(sample, { priority: 'HIGH' }).length, 1);
  assert.equal(filterRecommendationsByFacet(sample, { workflowState: 'OPEN' }).length, 2);
  assert.equal(filterRecommendationsByFacet(sample, { priority: 'ALL', workflowState: 'OPEN', query: 'drift' }).length, 1);
  assert.equal(filterRecommendationsByFacet(sample, { priority: 'URGENT' }).length, 0);
});

test('Stage 7F: report traceability summary preserves in-memory and unsupported PDF disclosures', () => {
  const summary = summarizeReportTraceability(SYNTHETIC_PREVIEW_REPORT);
  assert.equal(summary.hasTelemetryDigest, false);
  assert.equal(summary.hasConfigDigest, false);
  assert.equal(summary.isInMemoryOnly, true);
  assert.equal(summary.pdfSupported, false);

  const realDigest = summarizeReportTraceability({
    telemetryDigest: 'a'.repeat(64),
    configDigest: 'b'.repeat(64),
    storageStatus: 'IN_MEMORY_GENERATED',
    unsupportedExports: ['PDF'],
  });
  assert.equal(realDigest.hasTelemetryDigest, true);
  assert.equal(realDigest.hasConfigDigest, true);
  assert.equal(realDigest.isInMemoryOnly, true);
  assert.equal(realDigest.pdfSupported, false);
});

test('Stage 7F: product guide exists and no fake upload endpoint exists under app/api', () => {
  const root = process.cwd();
  const guide = fs.readFileSync(path.join(root, 'docs', 'product_guide.md'), 'utf8');
  assert.match(guide, /NOT.*a production-deployed/i);
  assert.match(guide, /M6_BASELINE_MAD/);
  assert.match(guide, /PDF.*NOT supported/i);
  assert.equal(fs.existsSync(path.join(root, 'app', 'api', 'upload')), false);
});
