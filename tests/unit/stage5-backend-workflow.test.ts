/**
 * GridPulse — Stage 5.5–5.8 Backend, RBAC, Tenant Isolation, Workflow & Integration Tests
 * Executed locally against compiled TypeScript output via Node's built-in test runner
 * (zero extra packages installed; compatible with Vitest when added later).
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {
  createSignedSessionToken,
  parseCookieHeader,
  verifyFirebaseIdTokenBoundary,
  verifySignedSessionToken,
} from '../../lib/auth/session';
import {
  InMemoryOperationalRepository,
  OPERATIONAL_SCHEMA_VERSION,
  type RecommendationRecord,
} from '../../lib/firebase/repository';
import {
  AuthorizationError,
  requirePermission,
  requireTenantAccess,
  type VerifiedActor,
} from '../../lib/permissions/roles';
import {
  StorageConflictError,
  StorageIntegrityError,
  uploadAuditArtifactToSupabase,
} from '../../lib/supabase/storage';
import { validateRecommendationId } from '../../lib/validation/schemas';
import { getAllowedNextStates } from '../../lib/validation/workflow-transitions';
import {
  generateGroundedExplanation,
  getAiProviderStatus,
  validateExplanationSafety,
} from '../../services/ai/explanation';
import { transitionRecommendationState } from '../../services/alerts/workflow';
import { invokeScientificPipelineBridge } from '../../services/analytics/pipeline-client';

const TEST_SECRET = 'synth-only-session-signing-secret-32chars!';

function makeRec(overrides: Partial<RecommendationRecord> = {}): RecommendationRecord {
  return {
    schemaVersion: OPERATIONAL_SCHEMA_VERSION,
    tenantId: 'tenant-a',
    recommendationId: 'rec-0123456789abcdef01234567',
    assetId: 'TX-SYNTH-A1',
    assetClass: 'distribution_transformer',
    runId: 'run-0123456789abcdef01234567',
    policyId: 'pol-synth',
    policyDigest: 'a'.repeat(64),
    ruleId: 'TX_ENG_01',
    ruleVersion: '5.3.0',
    actionType: 'ENGINEERING_REVIEW',
    priority: 'HIGH',
    title: 'SYNTHETIC Engineering review for loading excursion',
    explanation: 'Persistent SYNTHETIC screening excursion; qualified engineer review required.',
    quality: 'GOOD',
    evidence: 'CALCULATED',
    sourceEventIds: ['evt-0123456789abcdef01234567'],
    sourceMeasurementRefs: ['loading_ratio_pu@2026-07-01T10:30:00+00:00'],
    limitations: ['Anomaly does not establish a physical fault.'],
    missingInformation: ['DGA telemetry unavailable.'],
    alternativeExplanations: ['Temporary peak demand.'],
    requiresHumanReview: true,
    suggestedReviewRole: 'electrical_engineer',
    anchorStartTimeUtc: '2026-07-01T10:00:00.000Z',
    endTimeUtc: '2026-07-01T10:30:00.000Z',
    createdAtUtc: '2026-07-01T12:00:00.000Z',
    updatedAtUtc: '2026-07-01T12:00:00.000Z',
    workflowState: 'OPEN',
    workflowVersion: 1,
    assigneeUid: null,
    actionPlanSummary: null,
    resolutionNotes: null,
    dismissalReason: null,
    isSynthetic: true,
    ...overrides,
  };
}

const ENG_A: VerifiedActor = {
  uid: 'usr-eng-a',
  email: 'eng@tenant-a.example',
  tenantId: 'tenant-a',
  role: 'ENGINEER',
  authSource: 'hmac_session_cookie',
};

const ADMIN_A: VerifiedActor = {
  uid: 'usr-admin-a',
  email: 'admin@tenant-a.example',
  tenantId: 'tenant-a',
  role: 'TENANT_ADMIN',
  authSource: 'hmac_session_cookie',
};

const RO_A: VerifiedActor = {
  uid: 'usr-ro-a',
  email: 'ro@tenant-a.example',
  tenantId: 'tenant-a',
  role: 'READ_ONLY',
  authSource: 'hmac_session_cookie',
};

const ENG_B: VerifiedActor = {
  uid: 'usr-eng-b',
  email: 'eng@tenant-b.example',
  tenantId: 'tenant-b',
  role: 'ENGINEER',
  authSource: 'hmac_session_cookie',
};

test('HMAC session token signs, verifies, rejects tampering and expiry', () => {
  const token = createSignedSessionToken(
    { uid: 'u1', email: 'u1@example.com', tenantId: 'tenant-a', role: 'ENGINEER' },
    { secret: TEST_SECRET, nowSeconds: 1000, ttlSeconds: 60 },
  );
  const actor = verifySignedSessionToken(token, { secret: TEST_SECRET, nowSeconds: 1010 });
  assert.equal(actor.uid, 'u1');
  assert.equal(actor.tenantId, 'tenant-a');
  assert.equal(actor.role, 'ENGINEER');

  assert.throws(() =>
    verifySignedSessionToken(`${token}tampered`, { secret: TEST_SECRET, nowSeconds: 1010 }),
  );
  assert.throws(() =>
    verifySignedSessionToken(token, { secret: TEST_SECRET, nowSeconds: 2000 }),
  );
});

test('Firebase bearer token boundary fails closed without live credentials/SDK', async () => {
  await assert.rejects(() => verifyFirebaseIdTokenBoundary('fake-jwt'), /not configured/i);
});

test('RBAC and tenant isolation deny privilege escalation and cross-tenant access', () => {
  assert.throws(() => requirePermission(RO_A, 'recommendation:resolve'), AuthorizationError);
  assert.throws(() => requireTenantAccess(ENG_B, 'tenant-a'), AuthorizationError);
  assert.doesNotThrow(() => requireTenantAccess(ENG_A, 'tenant-a'));
});

test('Workflow enforces transitions, immutability, reasons, concurrency, idempotency, and tenant isolation', async () => {
  const repo = new InMemoryOperationalRepository();
  repo.seedUser({
    uid: 'usr-eng-a',
    tenantId: 'tenant-a',
    displayName: 'Engineer A',
    email: 'eng@tenant-a.example',
    role: 'ENGINEER',
    active: true,
  });
  await repo.upsertRecommendation(makeRec());

  // Cross-tenant blocked
  await assert.rejects(
    () =>
      transitionRecommendationState({
        repo,
        actor: ENG_B,
        tenantId: 'tenant-a',
        recommendationId: 'rec-0123456789abcdef01234567',
        request: {
          targetState: 'ACKNOWLEDGED',
          expectedVersion: 1,
          reason: null,
          resolutionNotes: null,
          actionPlanSummary: null,
          assigneeUid: null,
          idempotencyKey: 'k-cross',
        },
      }),
    AuthorizationError,
  );

  // READ_ONLY blocked
  await assert.rejects(
    () =>
      transitionRecommendationState({
        repo,
        actor: RO_A,
        tenantId: 'tenant-a',
        recommendationId: 'rec-0123456789abcdef01234567',
        request: {
          targetState: 'ACKNOWLEDGED',
          expectedVersion: 1,
          reason: null,
          resolutionNotes: null,
          actionPlanSummary: null,
          assigneeUid: null,
          idempotencyKey: 'k-ro',
        },
      }),
    AuthorizationError,
  );

  // OPEN -> RESOLVED skipped transition rejected
  await assert.rejects(
    () =>
      transitionRecommendationState({
        repo,
        actor: ENG_A,
        tenantId: 'tenant-a',
        recommendationId: 'rec-0123456789abcdef01234567',
        request: {
          targetState: 'RESOLVED',
          expectedVersion: 1,
          reason: null,
          resolutionNotes: 'Attempted skip',
          actionPlanSummary: null,
          assigneeUid: null,
          idempotencyKey: 'k-skip',
        },
      }),
    /not permitted/i,
  );

  // Valid OPEN -> ACKNOWLEDGED with idempotent replay
  const ack = await transitionRecommendationState({
    repo,
    actor: ADMIN_A,
    tenantId: 'tenant-a',
    recommendationId: 'rec-0123456789abcdef01234567',
    request: {
      targetState: 'ACKNOWLEDGED',
      expectedVersion: 1,
      reason: null,
      resolutionNotes: null,
      actionPlanSummary: null,
      assigneeUid: 'usr-eng-a',
      idempotencyKey: 'k-ack-1',
    },
    nowUtc: '2026-07-01T12:05:00.000Z',
  });
  assert.equal(ack.recommendation.workflowState, 'ACKNOWLEDGED');
  assert.equal(ack.recommendation.workflowVersion, 2);
  assert.equal(ack.recommendation.priority, 'HIGH'); // scientific priority untouched
  assert.equal(ack.recommendation.evidence, 'CALCULATED'); // evidence untouched

  const replay = await transitionRecommendationState({
    repo,
    actor: ADMIN_A,
    tenantId: 'tenant-a',
    recommendationId: 'rec-0123456789abcdef01234567',
    request: {
      targetState: 'ACKNOWLEDGED',
      expectedVersion: 1,
      reason: null,
      resolutionNotes: null,
      actionPlanSummary: null,
      assigneeUid: 'usr-eng-a',
      idempotencyKey: 'k-ack-1',
    },
  });
  assert.equal(replay.idempotentReplay, true);

  // Version conflict rejected
  await assert.rejects(
    () =>
      transitionRecommendationState({
        repo,
        actor: ENG_A,
        tenantId: 'tenant-a',
        recommendationId: 'rec-0123456789abcdef01234567',
        request: {
          targetState: 'UNDER_REVIEW',
          expectedVersion: 1,
          reason: null,
          resolutionNotes: null,
          actionPlanSummary: null,
          assigneeUid: null,
          idempotencyKey: 'k-stale',
        },
      }),
    /version mismatch/i,
  );

  // Dismissal without reason rejected
  await assert.rejects(
    () =>
      transitionRecommendationState({
        repo,
        actor: ENG_A,
        tenantId: 'tenant-a',
        recommendationId: 'rec-0123456789abcdef01234567',
        request: {
          targetState: 'DISMISSED',
          expectedVersion: 2,
          reason: null,
          resolutionNotes: null,
          actionPlanSummary: null,
          assigneeUid: null,
          idempotencyKey: 'k-dis-empty',
        },
      }),
    /requires a documented reason/i,
  );

  // ACKNOWLEDGED -> DISMISSED with reason -> terminal
  const dis = await transitionRecommendationState({
    repo,
    actor: ENG_A,
    tenantId: 'tenant-a',
    recommendationId: 'rec-0123456789abcdef01234567',
    request: {
      targetState: 'DISMISSED',
      expectedVersion: 2,
      reason: 'Scheduled load transfer during planned test window.',
      resolutionNotes: null,
      actionPlanSummary: null,
      assigneeUid: null,
      idempotencyKey: 'k-dis-ok',
    },
  });
  assert.equal(dis.recommendation.workflowState, 'DISMISSED');

  // Cannot reopen terminal DISMISSED
  await assert.rejects(
    () =>
      transitionRecommendationState({
        repo,
        actor: ENG_A,
        tenantId: 'tenant-a',
        recommendationId: 'rec-0123456789abcdef01234567',
        request: {
          targetState: 'UNDER_REVIEW',
          expectedVersion: 3,
          reason: null,
          resolutionNotes: null,
          actionPlanSummary: null,
          assigneeUid: null,
          idempotencyKey: 'k-reopen',
        },
      }),
    /not permitted/i,
  );

  const history = await repo.listTransitions('tenant-a', 'rec-0123456789abcdef01234567');
  assert.equal(history.length, 2);
});

test('Bounded AI explanation returns deterministic fallback and blocks unsafe text', async () => {
  const rec = makeRec();
  const out = await generateGroundedExplanation(rec, { allowExternal: false });
  assert.equal(out.mode, 'deterministic_fallback');
  assert.equal(out.safetyCheckPassed, true);
  assert.equal(out.groundedToRecommendationId, rec.recommendationId);

  const bad = validateExplanationSafety(
    `Asset ${rec.assetId} ${rec.recommendationId}: confirmed fault, will fail soon.`,
    rec,
  );
  assert.equal(bad.safe, false);
});

test('Unconfigured Supabase storage and scientific bridge fail closed', async () => {
  await assert.rejects(
    () =>
      uploadAuditArtifactToSupabase({
        tenantId: 'tenant-a',
        runId: 'run-1',
        payloadBytes: new TextEncoder().encode('{}'),
      }),
    /not configured/i,
  );

  const bridgeRes = await invokeScientificPipelineBridge({
    payload: {},
    idempotencyKey: 'idem-1',
  });
  assert.equal(bridgeRes.ok, false);
  assert.equal(bridgeRes.status, 503);
});

test('Stage 5.9: malformed cookies, future iat, exp <= iat, and invalid recommendation IDs rejected', () => {
  // M-01A: malformed percent encoding throws clean AuthenticationError (401), not URIError
  assert.throws(() => parseCookieHeader('gp_session=%E0%A4%A', 'gp_session'), /Malformed session cookie/i);

  // M-06: future iat rejected beyond 60s skew
  const futureTok = createSignedSessionToken(
    { uid: 'u1', email: null, tenantId: 'tenant-a', role: 'ENGINEER' },
    { secret: TEST_SECRET, nowSeconds: 5000, ttlSeconds: 60 },
  );
  assert.throws(
    () => verifySignedSessionToken(futureTok, { secret: TEST_SECRET, nowSeconds: 1000 }),
    /future/i,
  );

  // L-05: malformed recommendation ID rejected
  assert.throws(() => validateRecommendationId('../secret'), /rec-/);
  assert.equal(
    validateRecommendationId('rec-0123456789abcdef01234567'),
    'rec-0123456789abcdef01234567',
  );

  // M-05A: allowed workflow buttons match server transition matrix
  assert.deepEqual(getAllowedNextStates('OPEN'), ['ACKNOWLEDGED', 'UNDER_REVIEW', 'DISMISSED']);
  assert.deepEqual(getAllowedNextStates('RESOLVED'), []);
  assert.deepEqual(getAllowedNextStates('DISMISSED'), []);
});

test('Stage 5.9: Supabase immutable create-only conflict and read-back SHA-256 verification', async () => {
  process.env.SUPABASE_URL = 'https://real-proj.supabase.co';
  process.env.SUPABASE_SERVICE_ROLE_KEY = 'real-service-role-key-1234567890';
  process.env.SUPABASE_STORAGE_BUCKET = 'audit-bucket';
  try {
    // 1. 409 conflict -> StorageConflictError (no overwrite)
    await assert.rejects(
      () =>
        uploadAuditArtifactToSupabase({
          tenantId: 'tenant-a',
          runId: 'run-test',
          payloadBytes: new TextEncoder().encode('{"a":1}'),
          fetchImpl: async () => new Response('exists', { status: 409 }),
        }),
      StorageConflictError,
    );

    // 2. Read-back mismatch -> StorageIntegrityError
    await assert.rejects(
      () =>
        uploadAuditArtifactToSupabase({
          tenantId: 'tenant-a',
          runId: 'run-test',
          payloadBytes: new TextEncoder().encode('{"a":1}'),
          fetchImpl: async (_input, init) => {
            if (init?.method === 'POST') return new Response('', { status: 200 });
            return new Response('{"corrupted":true}', { status: 200 });
          },
        }),
      StorageIntegrityError,
    );

    // 3. Create-only (x-upsert: false) + matching read-back succeeds
    const payload = new TextEncoder().encode('{"a":1}');
    const seenHeaders: string[] = [];
    const receipt = await uploadAuditArtifactToSupabase({
      tenantId: 'tenant-a',
      runId: 'run-test',
      payloadBytes: payload,
      fetchImpl: async (_input, init) => {
        if (init?.method === 'POST') {
          const hdrs = init.headers as Record<string, string>;
          seenHeaders.push(hdrs['x-upsert']);
          return new Response('', { status: 200 });
        }
        return new Response(payload, { status: 200 });
      },
    });
    assert.deepEqual(seenHeaders, ['false']);
    assert.equal(receipt.readBackVerified, true);
  } finally {
    delete process.env.SUPABASE_URL;
    delete process.env.SUPABASE_SERVICE_ROLE_KEY;
    delete process.env.SUPABASE_STORAGE_BUCKET;
  }
});

test('Stage 5.9: Gemini secondary provider path and strict grounding safety checks', async () => {
  const rec = makeRec();
  const status = getAiProviderStatus();
  assert.equal(status.geminiImplemented, true);

  // Altered priority rejected
  assert.equal(
    validateExplanationSafety(
      `${rec.assetId} ${rec.recommendationId} ${rec.actionType} ${rec.evidence} ${rec.quality} priority LOW`,
      rec,
    ).safe,
    false,
  );
  // Fabricated number rejected
  assert.equal(
    validateExplanationSafety(
      `${rec.assetId} ${rec.recommendationId} ${rec.actionType} ${rec.priority} ${rec.evidence} ${rec.quality} load 999 kVA`,
      rec,
    ).safe,
    false,
  );
  // Evidence upgrade rejected
  const inferredRec = makeRec({ evidence: 'INFERRED' });
  assert.equal(
    validateExplanationSafety(
      `${inferredRec.assetId} ${inferredRec.recommendationId} ${inferredRec.actionType} ${inferredRec.priority} ${inferredRec.evidence} ${inferredRec.quality} evidence MEASURED`,
      inferredRec,
    ).safe,
    false,
  );

  // Gemini secondary path executes when Groq is absent and Gemini key is set
  process.env.GEMINI_API_KEY = 'synth-gemini-key-not-real';
  try {
    const validText = `${rec.assetId} ${rec.recommendationId}: ${rec.actionType} priority ${rec.priority} (${rec.evidence}, ${rec.quality}).`;
    const res = await generateGroundedExplanation(rec, {
      allowExternal: true,
      fetchImpl: async (url) => {
        assert.match(String(url), /generativelanguage\.googleapis\.com/);
        return new Response(
          JSON.stringify({
            candidates: [{ content: { parts: [{ text: validText }] } }],
          }),
          { status: 200 },
        );
      },
    });
    assert.equal(res.mode, 'gemini_grounded');
    assert.equal(res.safetyCheckPassed, true);
  } finally {
    delete process.env.GEMINI_API_KEY;
  }
});

test('Stage 5.10: Supabase HTTP 400 duplicate vs unrelated error and auth/network failures', async () => {
  process.env.SUPABASE_URL = 'https://real-proj.supabase.co';
  process.env.SUPABASE_SERVICE_ROLE_KEY = 'real-service-role-key-1234567890';
  process.env.SUPABASE_STORAGE_BUCKET = 'audit-bucket';
  try {
    // HTTP 400 explicit duplicate -> StorageConflictError
    await assert.rejects(
      () =>
        uploadAuditArtifactToSupabase({
          tenantId: 'tenant-a',
          runId: 'run-dup400',
          payloadBytes: new TextEncoder().encode('{}'),
          fetchImpl: async () =>
            new Response(
              JSON.stringify({ statusCode: '409', error: 'Duplicate', message: 'The resource already exists' }),
              { status: 400 },
            ),
        }),
      StorageConflictError,
    );

    // HTTP 400 unrelated error -> StorageIntegrityError (NOT conflict)
    await assert.rejects(
      () =>
        uploadAuditArtifactToSupabase({
          tenantId: 'tenant-a',
          runId: 'run-bad400',
          payloadBytes: new TextEncoder().encode('{}'),
          fetchImpl: async () =>
            new Response(JSON.stringify({ error: 'InvalidPath', message: 'Malformed key' }), {
              status: 400,
            }),
        }),
      StorageIntegrityError,
    );

    // HTTP 401/403 -> StorageIntegrityError
    for (const status of [401, 403]) {
      await assert.rejects(
        () =>
          uploadAuditArtifactToSupabase({
            tenantId: 'tenant-a',
            runId: `run-${status}`,
            payloadBytes: new TextEncoder().encode('{}'),
            fetchImpl: async () => new Response('denied', { status }),
          }),
        StorageIntegrityError,
      );
    }

    // Read-back failure -> StorageIntegrityError
    await assert.rejects(
      () =>
        uploadAuditArtifactToSupabase({
          tenantId: 'tenant-a',
          runId: 'run-rfail',
          payloadBytes: new TextEncoder().encode('{}'),
          fetchImpl: async (_input, init) => {
            if (init?.method === 'POST') return new Response('', { status: 200 });
            return new Response('missing', { status: 500 });
          },
        }),
      StorageIntegrityError,
    );
  } finally {
    delete process.env.SUPABASE_URL;
    delete process.env.SUPABASE_SERVICE_ROLE_KEY;
    delete process.env.SUPABASE_STORAGE_BUCKET;
  }
});

test('Stage 5.10: strict explanation grounding (timestamps, units, indirect upgrades, causal claims, lineage)', async () => {
  const rec = makeRec({
    explanation: 'Observed peak 1.18 pu on loading_ratio_pu during screening window.',
    anchorStartTimeUtc: '2026-07-01T10:30:00.000Z',
    evidence: 'CALCULATED',
  });
  const base = `${rec.assetId} ${rec.recommendationId}: ${rec.actionType} priority ${rec.priority} (${rec.evidence}, ${rec.quality}).`;

  // Legitimate exact quantity + unit and exact recorded date pass
  assert.equal(
    validateExplanationSafety(`${base} Peak was 1.18 pu on 2026-07-01.`, rec).safe,
    true,
  );

  // Timestamp-digit laundering rejected (10, 30, 2026 from timestamp NOT allowed as standalone claims)
  assert.equal(validateExplanationSafety(`${base} Count reached 30.`, rec).safe, false);
  assert.equal(validateExplanationSafety(`${base} Load hit 10.`, rec).safe, false);

  // Unit substitution, omission, and unsupported conversion rejected
  assert.equal(validateExplanationSafety(`${base} Peak was 1.18 kW.`, rec).safe, false);
  assert.equal(validateExplanationSafety(`${base} Peak was 1.18.`, rec).safe, false);
  assert.equal(validateExplanationSafety(`${base} Peak was 1180 W.`, rec).safe, false);

  // Indirect evidence upgrade rejected (record evidence is CALCULATED, not MEASURED)
  assert.equal(
    validateExplanationSafety(`${base} Direct measurement showed elevated load.`, rec).safe,
    false,
  );
  assert.equal(
    validateExplanationSafety(`${base} Confirmed by measurement on transformer.`, rec).safe,
    false,
  );

  // Unsupported causal claims rejected
  assert.equal(
    validateExplanationSafety(`${base} This was caused by aging paper.`, rec).safe,
    false,
  );
  assert.equal(
    validateExplanationSafety(`${base} Root cause is winding turn fault.`, rec).safe,
    false,
  );

  // Invented source event ID rejected
  assert.equal(
    validateExplanationSafety(`${base} Related evt-ffffffffffffffffffffffff.`, rec).safe,
    false,
  );

  // Changed actionType rejected
  assert.equal(
    validateExplanationSafety(`${base} Consider MAINTENANCE_REVIEW instead.`, rec).safe,
    false,
  );

  // Invalid LLM provider output falls back cleanly to deterministic_fallback
  process.env.GEMINI_API_KEY = 'synth-gemini-key-not-real';
  try {
    const out = await generateGroundedExplanation(rec, {
      allowExternal: true,
      fetchImpl: async () =>
        new Response(
          JSON.stringify({
            candidates: [{ content: { parts: [{ text: `${base} Peak was 1.18 kW caused by fault.` }] } }],
          }),
          { status: 200 },
        ),
    });
    assert.equal(out.mode, 'deterministic_fallback');
    assert.equal(out.safetyCheckPassed, true);
  } finally {
    delete process.env.GEMINI_API_KEY;
  }
});

test('Stage 5.11: production explain route hardcodes allowExternal=false and ignores user overrides', () => {
  const routePath = path.join(
    process.cwd(),
    'app',
    'api',
    'recommendations',
    '[id]',
    'explain',
    'route.ts',
  );
  const src = fs.readFileSync(routePath, 'utf8');
  const matches = [...src.matchAll(/allowExternal\s*:\s*([A-Za-z0-9_]+)/g)].map((m) => m[1]);
  assert.deepEqual(matches, ['false']);
  assert.doesNotMatch(src, /request\.json\(|searchParams\.get\(['"]allowExternal/);
});
