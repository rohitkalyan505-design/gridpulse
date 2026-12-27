import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildAnomaliesCsvExport,
  buildReportHtmlExport,
  buildReportJsonExport,
  escapeHtml,
  sanitizeCsvCell,
  SYNTHETIC_PREVIEW_REPORT,
} from '@/lib/reports/export';

test('Stage 7D: sanitizeCsvCell neutralizes formula injection while preserving numbers', () => {
  assert.equal(sanitizeCsvCell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0");
  assert.equal(sanitizeCsvCell('+1+1'), "'+1+1");
  assert.equal(sanitizeCsvCell('-1+1'), "'-1+1");
  assert.equal(sanitizeCsvCell('@SUM(A1:A2)'), "'@SUM(A1:A2)");
  assert.equal(sanitizeCsvCell('  =SUM(A1)'), "'  =SUM(A1)");
  assert.equal(sanitizeCsvCell('\t=1'), "'\t=1");
  assert.equal(sanitizeCsvCell('\r=1'), `"'${'\r'}=1"`);
  assert.equal(sanitizeCsvCell('\n=1'), `"'${'\n'}=1"`);
  assert.equal(sanitizeCsvCell('\u00a0=1'), "'\u00a0=1");
  assert.equal(sanitizeCsvCell('a,"b"\nc'), '"a,""b""\nc"');
  assert.equal(sanitizeCsvCell(-12.5), '-12.5');
  assert.equal(sanitizeCsvCell(null), '');
  assert.equal(sanitizeCsvCell(true), 'true');
});

test('Stage 7D: escapeHtml neutralizes XSS vectors and special characters', () => {
  assert.equal(
    escapeHtml('<script>alert("x")</script> & \'y\''),
    '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#39;y&#39;',
  );
  assert.equal(escapeHtml(null), '—');
});

test('Stage 7D: client JSON, CSV, and HTML exports preserve honesty markers and safety', () => {
  const jsonText = buildReportJsonExport(SYNTHETIC_PREVIEW_REPORT);
  const parsed = JSON.parse(jsonText);
  assert.equal(parsed.schemaVersion, 'gridpulse.report.v1');
  assert.equal(parsed.storageStatus, 'IN_MEMORY_GENERATED');
  assert.equal(parsed.isSynthetic, true);
  assert.equal(parsed.requiresHumanReview, true);
  assert.deepEqual(parsed.unsupportedExports, ['PDF']);

  const hostile = {
    ...SYNTHETIC_PREVIEW_REPORT,
    anomalies: [
      {
        id: 'evt-x',
        detectorId: 'M1',
        severity: 'CRITICAL' as const,
        channel: 'v_a',
        quality: 'GOOD',
        evidence: 'MEASURED',
        message: '=HYPERLINK("http://evil") <script>alert(1)</script>',
      },
    ],
  };
  const csvText = buildAnomaliesCsvExport(hostile);
  assert.ok(csvText.includes('"\'=HYPERLINK(""http://evil"") <script>alert(1)</script>"'));

  const htmlText = buildReportHtmlExport(hostile);
  assert.ok(htmlText.includes("Content-Security-Policy"));
  assert.ok(htmlText.includes("default-src 'none'"));
  assert.ok(!htmlText.includes('<script>alert(1)</script>'));
  assert.ok(htmlText.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
  assert.ok(htmlText.includes('SYNTHETIC DATA ONLY'));
  assert.ok(htmlText.includes('IN_MEMORY_GENERATED'));
  assert.ok(!htmlText.includes('https://'));
});
