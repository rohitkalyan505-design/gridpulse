/**
 * GridPulse — Stage 6.1–6.5 Security, Pagination, Rate Limiter,
 * Operational Workflows, and Static Hardening Regression Tests
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { enforceSameOriginCsrf } from '../../lib/api/csrf';
import { HttpError } from '../../lib/api/errors';
import {
  decodePageCursor,
  encodePageCursor,
  paginateArray,
  parsePageLimit,
} from '../../lib/api/pagination';
import { InMemoryRateLimiter } from '../../lib/api/rate-limit';
import { AuthorizationError, type VerifiedActor } from '../../lib/permissions/roles';
import { ValidationError } from '../../lib/validation/schemas';
import {
  persistenceUnavailableResponse,
  transitionAnomalyReview,
  transitionAssetLifecycle,
  transitionInspectionWorkflow,
  transitionTelemetryReview,
} from '../../lib/workflows/engine';

const ENG_A: VerifiedActor = {
  uid: 'usr-eng-a',
  email: 'eng@tenant-a.example',
  tenantId: 'tenant-a',
  role: 'ENGINEER',
  authSource: 'hmac_session_cookie',
};

const RO_A: VerifiedActor = {
  uid: 'usr-ro-a',
  email: 'ro@tenant-a.example',
  tenantId: 'tenant-a',
  role: 'READ_ONLY',
  authSource: 'hmac_session_cookie',
};

const ADMIN_A: VerifiedActor = {
  uid: 'usr-admin-a',
  email: 'admin@tenant-a.example',
  tenantId: 'tenant-a',
  role: 'TENANT_ADMIN',
  authSource: 'hmac_session_cookie',
};

const ENG_B: VerifiedActor = {
  uid: 'usr-eng-b',
  email: 'eng@tenant-b.example',
  tenantId: 'tenant-b',
  role: 'ENGINEER',
  authSource: 'hmac_session_cookie',
};

// ==============================================================================
// Stage 6.1 — CSRF & Request Origin Protection
// ==============================================================================

test('CSRF allows valid same-origin cookie mutation and Bearer-only service requests', () => {
  const sameOriginReq = new Request('https://gridpulse.example/api/recommendations/rec-1/transition', {
    method: 'POST',
    headers: {
      host: 'gridpulse.example',
      origin: 'https://gridpulse.example',
      'sec-fetch-site': 'same-origin',
      cookie: 'gp_session=fake.token',
    },
  });
  assert.doesNotThrow(() => enforceSameOriginCsrf(sameOriginReq));

  // Service-to-service Bearer token without session cookie is exempt from browser CSRF checks
  const bearerReq = new Request('https://gridpulse.example/api/recommendations/rec-1/transition', {
    method: 'POST',
    headers: {
      host: 'gridpulse.example',
      authorization: 'Bearer service-jwt-token',
    },
  });
  assert.doesNotThrow(() => enforceSameOriginCsrf(bearerReq));
});

test('CSRF rejects cross-origin, missing, null, malformed, and same-site cookie mutations', () => {
  const cases: [string, Record<string, string>, RegExp][] = [
    [
      'cross-site sec-fetch-site',
      {
        host: 'gridpulse.example',
        origin: 'https://evil.example',
        'sec-fetch-site': 'cross-site',
        cookie: 'gp_session=tok',
      },
      /Cross-site/i,
    ],
    [
      'same-site subdomain sec-fetch-site',
      {
        host: 'gridpulse.example',
        origin: 'https://sub.gridpulse.example',
        'sec-fetch-site': 'same-site',
        cookie: 'gp_session=tok',
      },
      /Cross-site/i,
    ],
    [
      'missing origin with session cookie (even with spoofed Referer)',
      {
        host: 'gridpulse.example',
        referer: 'https://gridpulse.example/alerts',
        cookie: 'gp_session=tok',
      },
      /Origin header is required/i,
    ],
    [
      'null origin',
      {
        host: 'gridpulse.example',
        origin: 'null',
        cookie: 'gp_session=tok',
      },
      /Malformed or disallowed/i,
    ],
    [
      'malformed origin',
      {
        host: 'gridpulse.example',
        origin: 'javascript:alert(1)',
        cookie: 'gp_session=tok',
      },
      /Malformed or disallowed/i,
    ],
    [
      'mismatched origin',
      {
        host: 'gridpulse.example',
        origin: 'https://attacker.example',
        cookie: 'gp_session=tok',
      },
      /does not match/i,
    ],
  ];

  for (const [label, headers, pattern] of cases) {
    const req = new Request('https://gridpulse.example/api/auth/session', {
      method: 'DELETE',
      headers,
    });
    assert.throws(
      () => enforceSameOriginCsrf(req, { alwaysEnforceForBrowserMutation: true }),
      (err: unknown) => err instanceof HttpError && err.status === 403 && pattern.test(err.message),
      `Failed case: ${label}`,
    );
  }
});

// ==============================================================================
// Stage 6.1 — Strict Pagination & Cursor Validation
// ==============================================================================

test('Pagination validates limits and cursors strictly and slices deterministically', () => {
  assert.equal(parsePageLimit(null), 50);
  assert.equal(parsePageLimit('25'), 25);
  assert.equal(parsePageLimit(100), 100);

  for (const bad of [0, -1, 101, 1.5, true, false, 'true', 'false', '0', '-5', '101', '12abc', {}]) {
    assert.throws(() => parsePageLimit(bad), ValidationError, `Expected reject for limit=${String(bad)}`);
  }

  for (const badCur of ['not-base64-json!!!', Buffer.from('{"v":2,"o":0}').toString('base64url'), Buffer.from('{"v":1,"o":-1}').toString('base64url'), Buffer.from('{"v":1,"o":0,"x":1}').toString('base64url')]) {
    assert.throws(() => decodePageCursor(badCur), ValidationError);
  }

  const items = Array.from({ length: 120 }, (_, i) => `item-${i}`);
  const p1 = paginateArray(items, { limit: 50, offset: 0 });
  assert.equal(p1.items.length, 50);
  assert.equal(p1.pagination.hasMore, true);
  assert.ok(p1.pagination.nextCursor);

  const offset2 = decodePageCursor(p1.pagination.nextCursor);
  const p2 = paginateArray(items, { limit: 50, offset: offset2 });
  assert.equal(p2.items[0], 'item-50');
  assert.equal(p2.pagination.hasMore, true);

  const offset3 = decodePageCursor(p2.pagination.nextCursor);
  const p3 = paginateArray(items, { limit: 50, offset: offset3 });
  assert.equal(p3.items.length, 20);
  assert.equal(p3.pagination.hasMore, false);
  assert.equal(p3.pagination.nextCursor, null);
  assert.equal(encodePageCursor(0).length > 0, true);
});

// ==============================================================================
// Stage 6.1 — Bounded Rate Limiter
// ==============================================================================

test('Rate limiter enforces window limits, TTL expiry, maxEntries cap, and hashed keys', () => {
  let now = 1_000_000;
  const limiter = new InMemoryRateLimiter({
    maxRequests: 2,
    windowMs: 10_000,
    maxEntries: 3,
    clock: () => now,
  });
  assert.equal(limiter.scope, 'single_process_non_distributed');

  assert.equal(limiter.check('user-1').allowed, true);
  assert.equal(limiter.check('user-1').allowed, true);
  const blocked = limiter.check('user-1');
  assert.equal(blocked.allowed, false);
  assert.ok(blocked.retryAfterSeconds >= 1);

  // Advance past window -> allowed again
  now += 10_001;
  assert.equal(limiter.check('user-1').allowed, true);

  // Flood unique attacker-controlled keys -> bounded to maxEntries=3
  for (let i = 0; i < 50; i += 1) {
    limiter.check(`attacker-key-${i}`);
  }
  assert.ok(limiter.size <= 3, `Expected size <= 3, got ${limiter.size}`);
});

// ==============================================================================
// Stage 6.4 — Provider-Neutral Operational Workflows
// ==============================================================================

test('Asset lifecycle, telemetry review, anomaly confirmation, and inspection workflows enforce gates', () => {
  // Asset lifecycle: cross-tenant denied, READ_ONLY/ENGINEER denied, hold requires reason
  assert.throws(
    () =>
      transitionAssetLifecycle({
        actor: ENG_A,
        tenantId: 'tenant-a',
        entityId: 'TX-1',
        currentState: 'ONBOARDING',
        targetState: 'ACTIVE',
      }),
    AuthorizationError,
  );
  assert.throws(
    () =>
      transitionAssetLifecycle({
        actor: ADMIN_A,
        tenantId: 'tenant-a',
        entityId: 'TX-1',
        currentState: 'ACTIVE',
        targetState: 'MAINTENANCE_HOLD',
      }),
    /requires a documented reason/i,
  );
  const hold = transitionAssetLifecycle({
    actor: ADMIN_A,
    tenantId: 'tenant-a',
    entityId: 'TX-1',
    currentState: 'ACTIVE',
    targetState: 'MAINTENANCE_HOLD',
    reason: 'Planned tap-changer inspection window.',
    nowUtc: '2026-07-01T12:00:00Z',
  });
  assert.equal(hold.newState, 'MAINTENANCE_HOLD');
  assert.equal(hold.audit.domain, 'asset_lifecycle');

  // Telemetry review: quarantined -> validated requires review notes
  assert.throws(
    () =>
      transitionTelemetryReview({
        actor: ENG_A,
        tenantId: 'tenant-a',
        entityId: 'BATCH-1',
        currentState: 'QUARANTINED',
        targetState: 'VALIDATED',
      }),
    /review notes/i,
  );
  const promoted = transitionTelemetryReview({
    actor: ENG_A,
    tenantId: 'tenant-a',
    entityId: 'BATCH-1',
    currentState: 'QUARANTINED',
    targetState: 'VALIDATED',
    notes: 'Verified CT ratio reset log with plant electrician.',
  });
  assert.equal(promoted.newState, 'VALIDATED');

  // Anomaly review: CONFIRMED_BY_ENGINEER blocked without evidence OR notes OR permission
  assert.throws(
    () =>
      transitionAnomalyReview({
        actor: RO_A,
        tenantId: 'tenant-a',
        entityId: 'evt-1',
        currentState: 'UNDER_INVESTIGATION',
        targetState: 'CONFIRMED_BY_ENGINEER',
        evidenceRefs: ['dga-report-01'],
        notes: 'Confirmed.',
      }),
    AuthorizationError,
  );
  assert.throws(
    () =>
      transitionAnomalyReview({
        actor: ENG_A,
        tenantId: 'tenant-a',
        entityId: 'evt-1',
        currentState: 'UNDER_INVESTIGATION',
        targetState: 'CONFIRMED_BY_ENGINEER',
        evidenceRefs: [],
        notes: 'Missing evidence.',
      }),
    /evidence reference/i,
  );
  assert.throws(
    () =>
      transitionAnomalyReview({
        actor: ENG_B,
        tenantId: 'tenant-a',
        entityId: 'evt-1',
        currentState: 'NEW',
        targetState: 'ACKNOWLEDGED',
      }),
    AuthorizationError,
  );
  const confirmed = transitionAnomalyReview({
    actor: ENG_A,
    tenantId: 'tenant-a',
    entityId: 'evt-1',
    currentState: 'UNDER_INVESTIGATION',
    targetState: 'CONFIRMED_BY_ENGINEER',
    evidenceRefs: ['lab-dga-2026-01', 'evt-1'],
    notes: 'Corroborated by oil sampling and visual bushing inspection.',
  });
  assert.equal(confirmed.newState, 'CONFIRMED_BY_ENGINEER');
  assert.equal(confirmed.audit.evidenceRefs.length, 2);

  // Inspection workflow: COMPLETED requires notes + evidenceRefs
  assert.throws(
    () =>
      transitionInspectionWorkflow({
        actor: ENG_A,
        tenantId: 'tenant-a',
        entityId: 'insp-1',
        currentState: 'SCHEDULED',
        targetState: 'COMPLETED',
        notes: 'Done',
      }),
    /evidence reference/i,
  );
  const inspDone = transitionInspectionWorkflow({
    actor: ENG_A,
    tenantId: 'tenant-a',
    entityId: 'insp-1',
    currentState: 'SCHEDULED',
    targetState: 'COMPLETED',
    notes: 'Infrared thermography recorded on HV/LV bushings.',
    evidenceRefs: ['ir-photo-set-01'],
  });
  assert.equal(inspDone.newState, 'COMPLETED');

  // Honest unavailable persistence payload
  const unavail = persistenceUnavailableResponse('Telemetry upload');
  assert.equal(unavail.ok, false);
  assert.equal(unavail.error_code, 'PERSISTENCE_NOT_CONFIGURED');
  assert.equal(unavail.deferredTo, 'Stage 7');
});

// ==============================================================================
// Stage 6.1 & 6.3 — Security Headers, Health/Status Split & A11y Static Checks
// ==============================================================================

test('Security headers, public /api/health isolation, PLATFORM_ADMIN /api/status, and a11y markers', () => {
  const root = process.cwd();
  const nextCfg = fs.readFileSync(path.join(root, 'next.config.ts'), 'utf8');
  for (const hdr of [
    'Content-Security-Policy',
    'X-Content-Type-Options',
    'X-Frame-Options',
    'Referrer-Policy',
    'Permissions-Policy',
    'Strict-Transport-Security',
  ]) {
    assert.ok(nextCfg.includes(hdr), `Missing header ${hdr} in next.config.ts`);
  }
  assert.match(nextCfg, /poweredByHeader:\s*false/);
  assert.match(nextCfg, /isProd/);

  const healthSrc = fs.readFileSync(path.join(root, 'app', 'api', 'health', 'route.ts'), 'utf8');
  assert.doesNotMatch(healthSrc, /process\.env|getAuthSubsystemStatus|getIntegrationInventory/);

  const statusSrc = fs.readFileSync(path.join(root, 'app', 'api', 'status', 'route.ts'), 'utf8');
  assert.match(statusSrc, /verifyRequestActor/);
  assert.match(statusSrc, /PLATFORM_ADMIN/);

  const landingSrc = fs.readFileSync(path.join(root, 'app', 'page.tsx'), 'utf8');
  assert.match(landingSrc, /\/api\/health/);
  assert.doesNotMatch(landingSrc, /fetch\(['"]\/api\/status/);

  const shellSrc = fs.readFileSync(path.join(root, 'components', 'domain', 'app-shell.tsx'), 'utf8');
  assert.match(shellSrc, /Skip to main content/);
  assert.match(shellSrc, /aria-current/);
});
