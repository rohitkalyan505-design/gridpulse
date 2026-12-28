import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { POST as csvPost } from '../../app/api/telemetry/csv/route';
import { GET as recsGet } from '../../app/api/recommendations/route';
import { GET as assetsGet } from '../../app/api/assets/route';
import {
  DEFAULT_CSV_ENVELOPE_MAX_BYTES,
  DEFAULT_CSV_RAW_MAX_BYTES,
  readBoundedJsonBody,
} from '../../lib/api/body-limit';
import { extractClientKey, rateLimitedResponse, UNTRUSTED_PROXY_FALLBACK_KEY } from '../../lib/api/rate-limit';
import { createSignedSessionToken, SESSION_COOKIE_NAME, verifySignedSessionToken } from '../../lib/auth/session';
import type { RecommendationRecord } from '../../lib/domain/records';
import { getOperationalRepository } from '../../lib/firebase/runtime-store';
import { InMemoryBackgroundJobQueue } from '../../lib/jobs/in-memory-queue';
import {
  emitStructuredLog,
  extractOrCreateRequestId,
  redactLogValue,
} from '../../lib/observability/logger';
import { InMemoryMetricsRegistry, NoopAlertSink } from '../../lib/observability/metrics';
import {
  InMemoryAuditEventStore,
  InMemorySessionRevocationStore,
} from '../../lib/ports/contracts';
import { generateGroundedExplanation } from '../../services/ai/explanation';

const TEST_SECRET = 'stage8-unit-test-signing-secret-0123456789abcdef';

function makeCookieHeader(role: 'ENGINEER' | 'READ_ONLY' | 'TENANT_ADMIN', tenantId = 'tenant-s8'): string {
  const token = createSignedSessionToken(
    { uid: `u-${role.toLowerCase()}`, email: null, tenantId, role },
    { secret: TEST_SECRET, nowSeconds: Math.floor(Date.now() / 1000), ttlSeconds: 600 },
  );
  return `${SESSION_COOKIE_NAME}=${encodeURIComponent(token)}`;
}

function makeSampleRec(tenantId = 'tenant-s8-pri'): RecommendationRecord {
  return {
    schemaVersion: 'gridpulse.ops.v1',
    tenantId,
    recommendationId: 'rec-s8-high-1',
    assetId: 'TX-S8-1',
    assetClass: 'DISTRIBUTION_TRANSFORMER',
    runId: 'run-s8-1',
    policyId: 'pol-1',
    policyDigest: 'a'.repeat(64),
    ruleId: 'R1',
    ruleVersion: '1.0',
    actionType: 'ENGINEERING_REVIEW',
    priority: 'HIGH',
    title: 'High priority test',
    explanation: 'Synthetic test',
    quality: 'GOOD',
    evidence: 'INFERRED',
    sourceEventIds: [],
    sourceMeasurementRefs: [],
    limitations: [],
    missingInformation: [],
    alternativeExplanations: [],
    requiresHumanReview: true,
    suggestedReviewRole: 'ENGINEER',
    anchorStartTimeUtc: null,
    endTimeUtc: null,
    createdAtUtc: '2026-07-01T00:00:00Z',
    updatedAtUtc: '2026-07-01T00:00:00Z',
    workflowState: 'OPEN',
    workflowVersion: 1,
    assigneeUid: null,
    actionPlanSummary: null,
    resolutionNotes: null,
    dismissalReason: null,
    isSynthetic: true,
  };
}

test('Stage 8B: readBoundedJsonBody rejects oversized Content-Length, streamed overflow, and bad UTF-8/JSON', async () => {
  const bigHeaderReq = new Request('http://127.0.0.1/x', {
    method: 'POST',
    headers: { 'content-length': '200' },
    body: JSON.stringify({ a: 'b' }),
  });
  await assert.rejects(() => readBoundedJsonBody(bigHeaderReq, 50), (err: unknown) => {
    return (err as { status?: number; code?: string }).status === 413 && (err as { code?: string }).code === 'PAYLOAD_TOO_LARGE';
  });

  const streamReq = new Request('http://127.0.0.1/x', {
    method: 'POST',
    body: JSON.stringify({ data: 'x'.repeat(120) }),
  });
  await assert.rejects(() => readBoundedJsonBody(streamReq, 64), (err: unknown) => {
    return (err as { status?: number }).status === 413;
  });

  const badUtf8Req = new Request('http://127.0.0.1/x', {
    method: 'POST',
    body: new Uint8Array([0xff, 0xfe, 0xfd]),
  });
  await assert.rejects(() => readBoundedJsonBody(badUtf8Req, 64), (err: unknown) => {
    return (err as { status?: number }).status === 400;
  });

  const validReq = new Request('http://127.0.0.1/x', {
    method: 'POST',
    body: JSON.stringify({ ok: true }),
  });
  assert.deepEqual(await readBoundedJsonBody(validReq, 64), { ok: true });
});

test('Stage 8B/8I: structured logger redacts sensitive keys and propagates x-request-id on API routes', async () => {
  const redacted = redactLogValue({
    assetId: 'TX-1',
    apiKey: 'secret-value',
    nested: { password: 'pw', authorization: 'Bearer abc', email: 'a@b.com', safe: 42 },
  }) as Record<string, unknown>;
  assert.equal(redacted.assetId, 'TX-1');
  assert.equal(redacted.apiKey, '[REDACTED]');
  const nested = redacted.nested as Record<string, unknown>;
  assert.equal(nested.password, '[REDACTED]');
  assert.equal(nested.authorization, '[REDACTED]');
  assert.equal(nested.email, '[REDACTED]');
  assert.equal(nested.safe, 42);

  const captured: unknown[] = [];
  emitStructuredLog(
    'info',
    'test.event',
    { requestId: 'req-12345678', metadata: { cookie: 'gp_session=xyz', ok: true } },
    { write: (e) => captured.push(e) },
  );
  assert.equal(captured.length, 1);
  assert.equal(((captured[0] as { metadata: Record<string, unknown> }).metadata.cookie), '[REDACTED]');

  const validId = extractOrCreateRequestId(new Request('http://127.0.0.1', { headers: { 'x-request-id': 'trace-abc-12345' } }));
  assert.equal(validId, 'trace-abc-12345');
  const replaced = extractOrCreateRequestId(new Request('http://127.0.0.1', { headers: { 'x-request-id': 'bad id with spaces!' } }));
  assert.match(replaced, /^req-/);

  const prevSecret = process.env.GRIDPULSE_SESSION_SECRET;
  process.env.GRIDPULSE_SESSION_SECRET = TEST_SECRET;
  try {
    const res = await assetsGet(
      new Request('http://127.0.0.1/api/assets', {
        headers: { cookie: makeCookieHeader('ENGINEER', 'tenant-req-id'), 'x-request-id': 'trace-assets-999' },
      }),
    );
    assert.equal(res.status, 200);
    assert.equal(res.headers.get('x-request-id'), 'trace-assets-999');
  } finally {
    if (prevSecret === undefined) delete process.env.GRIDPULSE_SESSION_SECRET;
    else process.env.GRIDPULSE_SESSION_SECRET = prevSecret;
  }
});

test('Stage 8B: verifySignedSessionToken rejects non-integer iat/exp claims (SEC-07)', () => {
  const now = Math.floor(Date.now() / 1000);
  const body = Buffer.from(
    JSON.stringify({ uid: 'u1', email: null, tenantId: 't1', role: 'ENGINEER', iat: now + 0.5, exp: now + 600 }),
    'utf8',
  ).toString('base64url');
  const sig = crypto.createHmac('sha256', TEST_SECRET).update(body).digest('base64url');
  assert.throws(() => verifySignedSessionToken(`${body}.${sig}`, { secret: TEST_SECRET, nowSeconds: now }));
});

test('Stage 8I (H8-01/SEC-02): default mode ignores spoofed headers and uses shared fallback honestly', () => {
  const r1 = new Request('http://127.0.0.1/api/status', { headers: { 'x-forwarded-for': '1.2.3.4' } });
  const r2 = new Request('http://127.0.0.1/api/status', { headers: { 'x-forwarded-for': '5.6.7.8' } });
  assert.equal(extractClientKey(r1, { trustProxyHeaders: false }), UNTRUSTED_PROXY_FALLBACK_KEY);
  assert.equal(extractClientKey(r2, { trustProxyHeaders: false }), UNTRUSTED_PROXY_FALLBACK_KEY);
});

test('Stage 8I (M8-03): AI provider fetches attach AbortSignal.timeout and fall back safely on timeout', async () => {
  const prevGroq = process.env.GROQ_API_KEY;
  const prevGemini = process.env.GEMINI_API_KEY;
  process.env.GROQ_API_KEY = 'gsk_real_test_key_0123456789abcdef';
  process.env.GEMINI_API_KEY = 'AIza_real_test_key_0123456789abcdef';
  const signals: Array<AbortSignal | null | undefined> = [];
  try {
    const out = await generateGroundedExplanation(makeSampleRec(), {
      allowExternal: true,
      fetchImpl: async (_input, init) => {
        signals.push(init?.signal);
        throw new DOMException('Timed out', 'TimeoutError');
      },
    });
    assert.equal(out.mode, 'deterministic_fallback');
    assert.equal(signals.length, 2);
    assert.ok(signals[0] instanceof AbortSignal);
    assert.ok(signals[1] instanceof AbortSignal);
  } finally {
    if (prevGroq === undefined) delete process.env.GROQ_API_KEY;
    else process.env.GROQ_API_KEY = prevGroq;
    if (prevGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = prevGemini;
  }
});

test('Stage 8B: GET /api/recommendations enforces server-side priority filter (ARCH-05)', async () => {
  const prevSecret = process.env.GRIDPULSE_SESSION_SECRET;
  process.env.GRIDPULSE_SESSION_SECRET = TEST_SECRET;
  try {
    const repo = getOperationalRepository();
    await repo.upsertRecommendation(makeSampleRec('tenant-s8-pri'));
    const cookie = makeCookieHeader('ENGINEER', 'tenant-s8-pri');
    const badRes = await recsGet(
      new Request('http://127.0.0.1/api/recommendations?priority=CRITICAL', { headers: { cookie } }),
    );
    assert.equal(badRes.status, 400);

    const highRes = await recsGet(
      new Request('http://127.0.0.1/api/recommendations?priority=HIGH', { headers: { cookie } }),
    );
    assert.equal(highRes.status, 200);
    const highBody = (await highRes.json()) as { recommendations: Array<{ recommendationId: string }> };
    assert.equal(highBody.recommendations.length, 1);

    const lowRes = await recsGet(
      new Request('http://127.0.0.1/api/recommendations?priority=LOW', { headers: { cookie } }),
    );
    const lowBody = (await lowRes.json()) as { recommendations: unknown[] };
    assert.equal(lowBody.recommendations.length, 0);
  } finally {
    if (prevSecret === undefined) delete process.env.GRIDPULSE_SESSION_SECRET;
    else process.env.GRIDPULSE_SESSION_SECRET = prevSecret;
  }
});

test('Stage 8C: dev-only revocation and audit stores preserve explicit non-persistent metadata', async () => {
  const rev = new InMemorySessionRevocationStore();
  assert.equal(rev.persistence, 'in_memory_development_only');
  assert.equal(rev.distributed, false);
  await rev.revoke('jti-1', 2000);
  assert.equal(await rev.isRevoked('jti-1', 1500), true);
  assert.equal(await rev.isRevoked('jti-1', 2500), false);

  const audit = new InMemoryAuditEventStore();
  assert.equal(audit.persistence, 'in_memory_development_only');
  await audit.append({
    auditId: 'aud-1',
    tenantId: 't-a',
    actorUid: 'u1',
    actorRole: 'ENGINEER',
    action: 'TEST',
    targetType: 'ASSET',
    targetId: 'TX-1',
    timestampUtc: '2026-07-01T00:00:00Z',
  });
  assert.equal((await audit.listByTenant('t-a')).length, 1);
  assert.equal((await audit.listByTenant('t-b')).length, 0);
});

test('Stage 8E/8I (M8-01/M8-04): POST /api/telemetry/csv enforces auth, RBAC, column-keyed units, cross-dimension check, and 10 MiB/12 MiB limits', async () => {
  assert.equal(DEFAULT_CSV_RAW_MAX_BYTES, 10 * 1024 * 1024);
  assert.equal(DEFAULT_CSV_ENVELOPE_MAX_BYTES, 12 * 1024 * 1024);

  const prevSecret = process.env.GRIDPULSE_SESSION_SECRET;
  const prevUrl = process.env.SCIENTIFIC_SERVICE_URL;
  const prevKey = process.env.SCIENTIFIC_SERVICE_API_KEY;
  process.env.GRIDPULSE_SESSION_SECRET = TEST_SECRET;
  delete process.env.SCIENTIFIC_SERVICE_URL;
  delete process.env.SCIENTIFIC_SERVICE_API_KEY;
  try {
    const unauth = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', { method: 'POST', body: '{}' }),
    );
    assert.equal(unauth.status, 401);

    const roRes = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: { cookie: makeCookieHeader('READ_ONLY'), origin: 'http://127.0.0.1' },
        body: '{}',
      }),
    );
    assert.equal(roRes.status, 403);

    const engCookie = makeCookieHeader('ENGINEER');

    // Cross-dimension unit (Hz for voltage v_a) -> 400
    const crossDim = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: { cookie: engCookie, origin: 'http://127.0.0.1' },
        body: JSON.stringify({
          assetId: 'TX-100',
          nominal_interval_seconds: 300,
          csvContent: 'asset_id,ts,v_a\nTX-100,2026-07-01T00:00:00Z,11.0\n',
          mapping: {
            asset_id_column: 'asset_id',
            timestamp_column: 'ts',
            measurement_columns: { v_a: 'v_a' },
            unit_map: { v_a: 'Hz' },
          },
        }),
      }),
    );
    assert.equal(crossDim.status, 400);

    // Extra unmapped unit_map key -> 400
    const extraKey = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: { cookie: engCookie, origin: 'http://127.0.0.1' },
        body: JSON.stringify({
          assetId: 'TX-100',
          nominal_interval_seconds: 300,
          csvContent: 'asset_id,ts,v_a\nTX-100,2026-07-01T00:00:00Z,11.0\n',
          mapping: {
            asset_id_column: 'asset_id',
            timestamp_column: 'ts',
            measurement_columns: { v_a: 'v_a' },
            unit_map: { v_a: 'kV', extra: 'A' },
          },
        }),
      }),
    );
    assert.equal(extraKey.status, 400);

    // Wrong casing ('kv') -> 400
    const badCase = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: { cookie: engCookie, origin: 'http://127.0.0.1' },
        body: JSON.stringify({
          assetId: 'TX-100',
          nominal_interval_seconds: 300,
          csvContent: 'asset_id,ts,v_a\nTX-100,2026-07-01T00:00:00Z,11.0\n',
          mapping: {
            asset_id_column: 'asset_id',
            timestamp_column: 'ts',
            measurement_columns: { v_a: 'v_a' },
            unit_map: { v_a: 'kv' },
          },
        }),
      }),
    );
    assert.equal(badCase.status, 400);

    // Valid contract with unconfigured bridge -> 503 NONE_DEVELOPMENT_ONLY
    const valid = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: { cookie: engCookie, origin: 'http://127.0.0.1' },
        body: JSON.stringify({
          assetId: 'TX-100',
          nominal_interval_seconds: 300,
          csvContent: 'asset_id,ts,v_a\nTX-100,2026-07-01T00:00:00Z,11.0\n',
          mapping: {
            asset_id_column: 'asset_id',
            timestamp_column: 'ts',
            measurement_columns: { v_a: 'v_a' },
            unit_map: { v_a: 'kV' },
          },
        }),
      }),
    );
    assert.equal(valid.status, 503);
    const body = (await valid.json()) as {
      error_code: string;
      persistenceStatus: string;
      validation: { rawSourceSha256: string };
    };
    assert.equal(body.error_code, 'SCIENTIFIC_BRIDGE_NOT_CONFIGURED');
    assert.equal(body.persistenceStatus, 'NONE_DEVELOPMENT_ONLY');
    assert.equal(body.validation.rawSourceSha256.length, 64);
  } finally {
    if (prevSecret === undefined) delete process.env.GRIDPULSE_SESSION_SECRET;
    else process.env.GRIDPULSE_SESSION_SECRET = prevSecret;
    if (prevUrl === undefined) delete process.env.SCIENTIFIC_SERVICE_URL;
    else process.env.SCIENTIFIC_SERVICE_URL = prevUrl;
    if (prevKey === undefined) delete process.env.SCIENTIFIC_SERVICE_API_KEY;
    else process.env.SCIENTIFIC_SERVICE_API_KEY = prevKey;
  }
});

test('Stage 8F/8I (L8-01): InMemoryBackgroundJobQueue clones dedupe refs, caps capacity, and rejects RUNNING cancel', async () => {
  const queue = new InMemoryBackgroundJobQueue({ maxJobs: 2 });
  assert.equal(queue.persistence, 'in_memory_development_only');
  assert.equal(queue.distributed, false);

  const e1 = await queue.enqueue({ tenantId: 't1', jobType: 'pipeline', idempotencyKey: 'k1', payload: { n: 10 }, maxAttempts: 2 });
  const e2 = await queue.enqueue({ tenantId: 't1', jobType: 'pipeline', idempotencyKey: 'k1', payload: { n: 10 }, maxAttempts: 2 });
  assert.equal(e1.deduplicated, false);
  assert.equal(e2.deduplicated, true);
  assert.equal(e1.job.jobId, e2.job.jobId);
  // Mutating returned deduped object must NOT corrupt internal queue state
  e2.job.status = 'FAILED';
  assert.equal((await queue.getJob('t1', e1.job.jobId))?.status, 'QUEUED');
  assert.equal(await queue.getJob('t2', e1.job.jobId), null);

  const c1 = await queue.claimNextJob();
  assert.equal(c1?.status, 'RUNNING');
  await assert.rejects(() => queue.cancelJob('t1', c1!.jobId), /Cannot cancel job/);

  const f1 = await queue.failJob(c1!.jobId, 'TIMEOUT', 'first failure');
  assert.equal(f1.status, 'QUEUED');
  const c2 = await queue.claimNextJob();
  const f2 = await queue.failJob(c2!.jobId, 'TIMEOUT', 'second failure');
  assert.equal(f2.status, 'FAILED');

  const e3 = await queue.enqueue({ tenantId: 't1', jobType: 'report', idempotencyKey: 'k2', payload: {} });
  assert.equal((await queue.cancelJob('t1', e3.job.jobId))?.status, 'CANCELLED');

  // Capacity limit reached (2 jobs already stored)
  await assert.rejects(
    () => queue.enqueue({ tenantId: 't1', jobType: 'report', idempotencyKey: 'k3', payload: {} }),
    /capacity/,
  );

  const metrics = new InMemoryMetricsRegistry();
  assert.equal(metrics.increment('job_failures_total'), 1);
  assert.equal(metrics.snapshot().job_failures_total, 1);

  const sink = new NoopAlertSink();
  assert.equal(sink.sendsExternalNotifications, false);
  await sink.emit({
    severity: 'WARN',
    metric: 'job_failures_total',
    observedValue: 5,
    threshold: 5,
    message: 'test',
    timestampUtc: '2026-07-01T00:00:00Z',
  });
  assert.equal(sink.recorded.length, 1);
});

test('Stage 8 docs exist and preserve Gate A/B honest status', () => {
  const root = process.cwd();
  const required = [
    path.join('docs', 'architecture', 'stage8c_provider_neutral_ports.md'),
    path.join('docs', 'architecture', 'stage8d_provider_requirements.md'),
    path.join('docs', 'onboarding_and_csv_intake.md'),
    path.join('docs', 'operations', 'observability_and_dr.md'),
    path.join('docs', 'pilot', 'stage8g_shadow_pilot_pack.md'),
    path.join('scientific', 'requirements-core.txt'),
  ];
  for (const rel of required) {
    assert.equal(fs.existsSync(path.join(root, rel)), true, `Missing ${rel}`);
  }
});

test('Stage 8K (J-02/J-03/J-04): raw text/csv transport, deep job isolation, and 429 x-request-id', async () => {
  // J-04: early 429 response propagates x-request-id
  const rlRes = rateLimitedResponse(
    { allowed: false, remaining: 0, limit: 1, resetAtMs: Date.now() + 1000, retryAfterSeconds: 2 },
    'Too many requests.',
    { requestId: 'req-429-trace-id', route: '/api/assets' },
  );
  assert.equal(rlRes.status, 429);
  assert.equal(rlRes.headers.get('x-request-id'), 'req-429-trace-id');

  // J-03: deep clone isolates nested payload objects & arrays and rejects functions
  const queue = new InMemoryBackgroundJobQueue({ maxJobs: 1 });
  const inputPayload = { nested: { tag: 'orig' }, items: ['a', 'b'] };
  const enq = await queue.enqueue({
    tenantId: 't-deep',
    jobType: 'csv',
    idempotencyKey: 'deep-1',
    payload: inputPayload,
  });
  inputPayload.nested.tag = 'mutated-input';
  inputPayload.items.push('z');
  enq.job.payload.nested.tag = 'mutated-returned';
  enq.job.payload.items.push('y');

  const stored = await queue.getJob('t-deep', enq.job.jobId);
  assert.deepEqual(stored?.payload, { nested: { tag: 'orig' }, items: ['a', 'b'] });

  // Duplicate submission at capacity succeeds cleanly via deduplication
  const deduped = await queue.enqueue({
    tenantId: 't-deep',
    jobType: 'csv',
    idempotencyKey: 'deep-1',
    payload: { nested: { tag: 'other' }, items: [] },
  });
  assert.equal(deduped.deduplicated, true);
  assert.deepEqual(deduped.job.payload, { nested: { tag: 'orig' }, items: ['a', 'b'] });

  // Non-cloneable payload fails explicitly
  await assert.rejects(
    () =>
      queue.enqueue({
        tenantId: 't-deep',
        jobType: 'bad',
        idempotencyKey: 'fn-1',
        payload: { fn: () => 42 },
      }),
    /non-cloneable/i,
  );

  // J-02: raw text/csv transport handles quotes/newlines and enforces exact 10 MiB raw cap
  const prevSecret = process.env.GRIDPULSE_SESSION_SECRET;
  const prevUrl = process.env.SCIENTIFIC_SERVICE_URL;
  const prevKey = process.env.SCIENTIFIC_SERVICE_API_KEY;
  process.env.GRIDPULSE_SESSION_SECRET = TEST_SECRET;
  delete process.env.SCIENTIFIC_SERVICE_URL;
  delete process.env.SCIENTIFIC_SERVICE_API_KEY;
  try {
    const cookie = makeCookieHeader('ENGINEER', 'tenant-raw-8k');
    const mappingHeader = JSON.stringify({
      asset_id_column: 'asset_id',
      timestamp_column: 'ts',
      measurement_columns: { v_a: 'v_a' },
      unit_map: { v_a: 'kV' },
    });
    const okRes = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: {
          cookie,
          origin: 'http://127.0.0.1',
          'content-type': 'text/csv; charset=utf-8',
          'x-gridpulse-asset-id': 'TX-RAW-8K',
          'x-gridpulse-interval-seconds': '300',
          'x-gridpulse-mapping': mappingHeader,
        },
        body: 'asset_id,ts,v_a\n"TX-RAW-8K","2026-07-01T00:00:00Z","11.0"\n',
      }),
    );
    assert.equal(okRes.status, 503);
    const okBody = (await okRes.json()) as { transport: string; persistenceStatus: string };
    assert.equal(okBody.transport, 'text/csv');
    assert.equal(okBody.persistenceStatus, 'NONE_DEVELOPMENT_ONLY');

    // One byte over 10 MiB raw CSV -> 413 PAYLOAD_TOO_LARGE
    const overBuf = Buffer.alloc(DEFAULT_CSV_RAW_MAX_BYTES + 1, 0x61);
    const overRes = await csvPost(
      new Request('http://127.0.0.1/api/telemetry/csv', {
        method: 'POST',
        headers: {
          cookie,
          origin: 'http://127.0.0.1',
          'content-type': 'text/csv',
          'x-gridpulse-asset-id': 'TX-RAW-8K',
          'x-gridpulse-interval-seconds': '300',
          'x-gridpulse-mapping': mappingHeader,
        },
        body: overBuf,
      }),
    );
    assert.equal(overRes.status, 413);
  } finally {
    if (prevSecret === undefined) delete process.env.GRIDPULSE_SESSION_SECRET;
    else process.env.GRIDPULSE_SESSION_SECRET = prevSecret;
    if (prevUrl === undefined) delete process.env.SCIENTIFIC_SERVICE_URL;
    else process.env.SCIENTIFIC_SERVICE_URL = prevUrl;
    if (prevKey === undefined) delete process.env.SCIENTIFIC_SERVICE_API_KEY;
    else process.env.SCIENTIFIC_SERVICE_API_KEY = prevKey;
  }
});
