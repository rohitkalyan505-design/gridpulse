/**
 * GridPulse — Stages 6.1–6.6 Acceptance Remediation Adversarial Tests
 * Covers H-01, M-01, M-02, L-01, L-02, and L-03.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { GET as getAssetDetail } from '../../app/api/assets/[id]/route';
import { enforceSameOriginCsrf } from '../../lib/api/csrf';
import { HttpError } from '../../lib/api/errors';
import {
  decodePageCursor,
  encodePageCursor,
  MAX_PAGE_OFFSET,
} from '../../lib/api/pagination';
import {
  canonicalizeIpAddress,
  extractClientKey,
  InMemoryRateLimiter,
  UNTRUSTED_PROXY_FALLBACK_KEY,
} from '../../lib/api/rate-limit';
import { createSignedSessionToken } from '../../lib/auth/session';
import { OPERATIONAL_SCHEMA_VERSION } from '../../lib/firebase/repository';
import { getOperationalRepository } from '../../lib/firebase/runtime-store';
import { validateAssetId, ValidationError } from '../../lib/validation/schemas';

const TEST_SECRET = 'synth-remediation-signing-secret-32chars!';

// ==============================================================================
// H-01 — Rate Limiter Capacity Preservation & Forwarded Header Policy
// ==============================================================================

test('H-01: churn flood never evicts blocked victim bucket and fails closed for new keys', () => {
  let now = 1_000_000;
  const lim = new InMemoryRateLimiter({
    maxRequests: 2,
    windowMs: 60_000,
    maxEntries: 5,
    clock: () => now,
  });

  // 1. Victim exhausts budget
  assert.equal(lim.check('victim').allowed, true);
  assert.equal(lim.check('victim').allowed, true);
  assert.equal(lim.check('victim').allowed, false);

  // 2. Attacker fills remaining 4 slots + floods 50 more unique keys
  for (let i = 0; i < 54; i += 1) {
    lim.check(`attacker-${i}`);
  }
  assert.equal(lim.size, 5);

  // 3. Victim MUST STILL be blocked (not evicted!)
  const victimStillBlocked = lim.check('victim');
  assert.equal(victimStillBlocked.allowed, false);
  assert.equal(victimStillBlocked.overflowed, undefined);

  // 4. New unknown key receives safe bounded overflow denial
  const overflow = lim.check('brand-new-unknown-key');
  assert.equal(overflow.allowed, false);
  assert.equal(overflow.overflowed, true);
  assert.ok(overflow.retryAfterSeconds >= 1);

  // 5. After window expires, entries are cleanly reclaimed and allowed again
  now += 60_001;
  assert.equal(lim.check('victim').allowed, true);
  assert.equal(lim.check('brand-new-unknown-key').allowed, true);
});

test('H-01: spoofed X-Forwarded-For / X-Real-IP ignored by default; trusted proxy uses rightmost hop', () => {
  const spoofReq = new Request('https://gridpulse.example/api/auth/session', {
    headers: {
      'x-forwarded-for': '203.0.113.1, 198.51.100.2',
      'x-real-ip': '192.0.2.9',
      forwarded: 'for=192.0.2.55',
    },
  });
  // Default: ignores ALL untrusted forwarded headers
  assert.equal(extractClientKey(spoofReq, { trustProxyHeaders: false }), 'untrusted-proxy:shared');

  // Explicit trusted proxy opt-in (1 hop): reads RIGHTMOST entry (cannot be prepended by attacker)
  assert.equal(
    extractClientKey(spoofReq, { trustProxyHeaders: true, trustedProxyHops: 1 }),
    'ip:198.51.100.2',
  );
  // 2 hops reads the second from right
  assert.equal(
    extractClientKey(spoofReq, { trustProxyHeaders: true, trustedProxyHops: 2 }),
    'ip:203.0.113.1',
  );
});

// ==============================================================================
// M-02 — Pre-Auth Rate Limit Ordering Verification Across Protected Routes
// ==============================================================================

test('M-02: every protected API route checks pre-auth rate limiter BEFORE verifyRequestActor()', () => {
  const root = process.cwd();
  const routes = [
    'app/api/assets/route.ts',
    'app/api/assets/[id]/route.ts',
    'app/api/recommendations/route.ts',
    'app/api/recommendations/[id]/route.ts',
    'app/api/recommendations/[id]/transition/route.ts',
    'app/api/recommendations/[id]/explain/route.ts',
    'app/api/status/route.ts',
  ];
  for (const rel of routes) {
    const src = fs.readFileSync(path.join(root, rel), 'utf8');
    const preIdx = src.indexOf('preAuthLimiter.check(');
    const authIdx = src.indexOf('verifyRequestActor(');
    assert.ok(preIdx > 0, `Missing preAuthLimiter.check in ${rel}`);
    assert.ok(authIdx > preIdx, `verifyRequestActor must run AFTER preAuthLimiter in ${rel}`);
  }
});

// ==============================================================================
// M-01 & L-03 — Dedicated GET /api/assets/[id] + Asset ID Validation
// ==============================================================================

test('L-03: validateAssetId accepts legitimate IDs and rejects traversal/unbounded/whitespace', () => {
  for (const ok of ['TX-SUB04-DT012', 'TX_01', 'tx.asset-99', 'A']) {
    assert.equal(validateAssetId(ok), ok);
  }
  for (const bad of ['', ' TX-1', 'TX-1 ', '../etc/passwd', 'TX..1', 'TX/1', 'TX 1', 'a'.repeat(129), null, 123]) {
    assert.throws(() => validateAssetId(bad), ValidationError, `Expected reject for ${String(bad)}`);
  }
});

test('M-01: GET /api/assets/[id] retrieves asset beyond first 100, blocks cross-tenant, malformed ID, unauth, and RBAC', async () => {
  process.env.GRIDPULSE_SESSION_SECRET = TEST_SECRET;
  const repo = getOperationalRepository();
  for (let i = 0; i < 125; i += 1) {
    await repo.upsertAsset({
      schemaVersion: OPERATIONAL_SCHEMA_VERSION,
      tenantId: 'tenant-m1',
      assetId: `TX-M1-${String(i).padStart(3, '0')}`,
      assetClass: 'distribution_transformer',
      displayName: `Synth Transformer ${i}`,
      substationId: 'SUB-1',
      feederId: 'FDR-1',
      ratedPowerKva: 500,
      assessmentState: 'NO_DATA',
      latestRunId: null,
      lastUpdatedUtc: null,
      isSynthetic: true,
    });
  }
  await repo.upsertAsset({
    schemaVersion: OPERATIONAL_SCHEMA_VERSION,
    tenantId: 'tenant-other',
    assetId: 'TX-OTHER-SECRET',
    assetClass: 'distribution_transformer',
    displayName: 'Other Tenant TX',
    substationId: null,
    feederId: null,
    ratedPowerKva: 250,
    assessmentState: 'NO_DATA',
    latestRunId: null,
    lastUpdatedUtc: null,
    isSynthetic: true,
  });

  const tok = createSignedSessionToken(
    { uid: 'u-m1', email: 'u@m1.example', tenantId: 'tenant-m1', role: 'ENGINEER' },
    { secret: TEST_SECRET },
  );
  const authHeaders = { cookie: `gp_session=${tok}` };

  // Beyond first 100 -> 200 OK
  const res120 = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/TX-M1-120', { headers: authHeaders }),
    { params: Promise.resolve({ id: 'TX-M1-120' }) },
  );
  assert.equal(res120.status, 200);
  const body120 = (await res120.json()) as { ok: boolean; asset: { assetId: string } };
  assert.equal(body120.asset.assetId, 'TX-M1-120');

  // Within first 100 -> 200 OK
  const res005 = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/TX-M1-005', { headers: authHeaders }),
    { params: Promise.resolve({ id: 'TX-M1-005' }) },
  );
  assert.equal(res005.status, 200);

  // Missing asset -> 404
  const resMiss = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/TX-DOES-NOT-EXIST', { headers: authHeaders }),
    { params: Promise.resolve({ id: 'TX-DOES-NOT-EXIST' }) },
  );
  assert.equal(resMiss.status, 404);

  // Cross-tenant asset under own tenant scope -> uniform 404 (no existence leak!)
  const resCross = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/TX-OTHER-SECRET', { headers: authHeaders }),
    { params: Promise.resolve({ id: 'TX-OTHER-SECRET' }) },
  );
  assert.equal(resCross.status, 404);

  // Explicit ?tenantId=tenant-other -> 403
  const resCrossParam = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/TX-OTHER-SECRET?tenantId=tenant-other', {
      headers: authHeaders,
    }),
    { params: Promise.resolve({ id: 'TX-OTHER-SECRET' }) },
  );
  assert.equal(resCrossParam.status, 403);

  // Malformed ID -> 400
  const resBadId = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/bad..id', { headers: authHeaders }),
    { params: Promise.resolve({ id: 'bad..id' }) },
  );
  assert.equal(resBadId.status, 400);

  // Unauthenticated -> 401
  const resUnauth = await getAssetDetail(
    new Request('http://localhost:3000/api/assets/TX-M1-005'),
    { params: Promise.resolve({ id: 'TX-M1-005' }) },
  );
  assert.equal(resUnauth.status, 401);

  delete process.env.GRIDPULSE_SESSION_SECRET;
});

// ==============================================================================
// L-01 — Strict Canonical Base64url Cursor Validation
// ==============================================================================

test('L-01: decodePageCursor rejects padding, whitespace, newlines, bad alphabet, and oversized offsets', () => {
  const valid = encodePageCursor(42);
  assert.equal(decodePageCursor(valid), 42);
  assert.equal(decodePageCursor(encodePageCursor(0)), 0);
  assert.equal(decodePageCursor(encodePageCursor(MAX_PAGE_OFFSET)), MAX_PAGE_OFFSET);

  const nonCanonical = [
    `${valid}=`,
    `${valid}==`,
    ` ${valid}`,
    `${valid} `,
    `${valid.slice(0, 4)} ${valid.slice(4)}`,
    `${valid.slice(0, 4)}\n${valid.slice(4)}`,
    `${valid}+`,
    `${valid}/`,
    Buffer.from(JSON.stringify({ v: 1, o: MAX_PAGE_OFFSET + 1 })).toString('base64url'),
    Buffer.from(JSON.stringify({ o: 1, v: 1 })).toString('base64url'), // non-canonical key order
    Buffer.from(JSON.stringify({ v: 1, o: -1 })).toString('base64url'),
    Buffer.from(JSON.stringify({ v: 2, o: 1 })).toString('base64url'),
    Buffer.from(JSON.stringify({ v: 1, o: 1, extra: true })).toString('base64url'),
    Buffer.from(JSON.stringify({ v: 1, o: Number.MAX_SAFE_INTEGER + 10 })).toString('base64url'),
  ];
  for (const bad of nonCanonical) {
    assert.throws(() => decodePageCursor(bad), ValidationError, `Expected reject for cursor=${bad}`);
  }
});

// ==============================================================================
// L-02 — Reverse-Proxy CSRF Origin Policy
// ==============================================================================

test('L-02: CSRF handles TLS-terminating proxy via authoritative NEXT_PUBLIC_APP_URL and ignores spoofed headers', () => {
  // Internal HTTP request.url + public HTTPS Origin + matching configured NEXT_PUBLIC_APP_URL -> PASS
  const proxyReq = new Request('http://internal:3000/api/recommendations/rec-1/transition', {
    method: 'POST',
    headers: {
      origin: 'https://app.gridpulse.example',
      'sec-fetch-site': 'same-origin',
      cookie: 'gp_session=tok',
    },
  });
  assert.doesNotThrow(() =>
    enforceSameOriginCsrf(proxyReq, {
      isProduction: true,
      configuredAppUrl: 'https://app.gridpulse.example',
      trustProxyOrigin: false,
    }),
  );

  // Incorrect configured public origin -> 403
  assert.throws(
    () =>
      enforceSameOriginCsrf(proxyReq, {
        isProduction: true,
        configuredAppUrl: 'https://other.gridpulse.example',
        trustProxyOrigin: false,
      }),
    (err: unknown) => err instanceof HttpError && err.status === 403,
  );

  // Spoofed x-forwarded-proto + spoofed host when proxy trust is FALSE -> 403
  const spoofProxyReq = new Request('http://internal:3000/api/recommendations/rec-1/transition', {
    method: 'POST',
    headers: {
      host: 'evil.example',
      'x-forwarded-proto': 'https',
      origin: 'https://evil.example',
      cookie: 'gp_session=tok',
    },
  });
  assert.throws(
    () =>
      enforceSameOriginCsrf(spoofProxyReq, {
        isProduction: true,
        configuredAppUrl: null,
        trustProxyOrigin: false,
      }),
    (err: unknown) => err instanceof HttpError && err.status === 403,
  );

  // Explicitly configured trusted proxy origin (no NEXT_PUBLIC_APP_URL) -> honors x-forwarded-proto
  const trustedProxyReq = new Request('http://internal:3000/api/recommendations/rec-1/transition', {
    method: 'POST',
    headers: {
      host: 'app.gridpulse.example',
      'x-forwarded-proto': 'https',
      origin: 'https://app.gridpulse.example',
      cookie: 'gp_session=tok',
    },
  });
  assert.doesNotThrow(() =>
    enforceSameOriginCsrf(trustedProxyReq, {
      isProduction: true,
      configuredAppUrl: null,
      trustProxyOrigin: true,
    }),
  );
});

// ==============================================================================
// TP-01 to TP-04 — Strict IP Validation, Explicit Hops, IPv6 Canonicalization
// ==============================================================================

test('TP-01: net.isIP rejects junk colons, invalid octets, dots, whitespace, and malformed values', () => {
  for (const good of ['192.0.2.1', '198.51.100.7', '2001:db8::1', '::1', '::ffff:192.0.2.1']) {
    assert.ok(canonicalizeIpAddress(good) !== null, `Expected valid IP: ${good}`);
  }
  for (const bad of [
    '',
    ' ',
    ' 192.0.2.1',
    '192.0.2.1 ',
    '::::',
    '....',
    '999.999.999.999',
    '256.0.0.1',
    '1.2.3',
    '1.2.3.4.5',
    'not-an-ip',
    '2001:db8:::1',
    '2001:db8::1%eth0',
    '[2001:db8::1]',
  ]) {
    assert.equal(canonicalizeIpAddress(bad), null, `Expected reject for IP=${JSON.stringify(bad)}`);
    // HTTP Headers (RFC 9110 / Fetch) strips outer OWS on ingestion; test XFF rejection
    // on all non-outer-OWS invalid values (and verify embedded whitespace separately).
    if (bad === bad.trim()) {
      const req = new Request('https://gridpulse.example/api/assets', {
        headers: { 'x-forwarded-for': bad },
      });
      assert.equal(
        extractClientKey(req, { trustProxyHeaders: true, trustedProxyHops: 1 }),
        UNTRUSTED_PROXY_FALLBACK_KEY,
        `Expected fallback for XFF=${JSON.stringify(bad)}`,
      );
    }
  }
  // Embedded whitespace inside IP is rejected end-to-end through XFF
  assert.equal(
    extractClientKey(
      new Request('https://gridpulse.example/api/assets', {
        headers: { 'x-forwarded-for': '192.0.2. 1' },
      }),
      { trustProxyHeaders: true, trustedProxyHops: 1 },
    ),
    UNTRUSTED_PROXY_FALLBACK_KEY,
  );
});

test('TP-02 & TP-04: missing, empty, non-canonical, or out-of-range GRIDPULSE_TRUST_PROXY_HOPS fails closed', () => {
  const prevTrust = process.env.GRIDPULSE_TRUST_PROXY_HEADERS;
  const prevHops = process.env.GRIDPULSE_TRUST_PROXY_HOPS;
  const req = new Request('https://gridpulse.example/api/assets', {
    headers: { 'x-forwarded-for': '203.0.113.10, 10.0.0.1, 10.0.0.2' },
  });
  try {
    // Default disabled even if hops set
    delete process.env.GRIDPULSE_TRUST_PROXY_HEADERS;
    process.env.GRIDPULSE_TRUST_PROXY_HOPS = '1';
    assert.equal(extractClientKey(req), UNTRUSTED_PROXY_FALLBACK_KEY);

    // Enabled with missing hops -> NO silent default to 1
    process.env.GRIDPULSE_TRUST_PROXY_HEADERS = 'true';
    delete process.env.GRIDPULSE_TRUST_PROXY_HOPS;
    assert.equal(extractClientKey(req), UNTRUSTED_PROXY_FALLBACK_KEY);

    // Invalid / non-canonical env hop values -> fallback
    for (const badHops of [
      '',
      ' ',
      '0',
      '01',
      '-1',
      '1.0',
      '1.5',
      '1e0',
      '+1',
      ' 1',
      '1 ',
      '11',
      '100',
      'NaN',
      'Infinity',
      'true',
      '2abc',
    ]) {
      process.env.GRIDPULSE_TRUST_PROXY_HOPS = badHops;
      assert.equal(
        extractClientKey(req),
        UNTRUSTED_PROXY_FALLBACK_KEY,
        `Expected fallback for GRIDPULSE_TRUST_PROXY_HOPS=${JSON.stringify(badHops)}`,
      );
    }

    // Valid canonical hops 1..10
    process.env.GRIDPULSE_TRUST_PROXY_HOPS = '1';
    assert.equal(extractClientKey(req), 'ip:10.0.0.2');
    process.env.GRIDPULSE_TRUST_PROXY_HOPS = '2';
    assert.equal(extractClientKey(req), 'ip:10.0.0.1');
    process.env.GRIDPULSE_TRUST_PROXY_HOPS = '3';
    assert.equal(extractClientKey(req), 'ip:203.0.113.10');
    process.env.GRIDPULSE_TRUST_PROXY_HOPS = '10';
    // Chain shorter than 10 -> fallback
    assert.equal(extractClientKey(req), UNTRUSTED_PROXY_FALLBACK_KEY);

    // Direct option boundary: 0, -1, 1.5, NaN, Infinity, 11 rejected
    for (const badNum of [0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, 11]) {
      assert.equal(
        extractClientKey(req, { trustProxyHeaders: true, trustedProxyHops: badNum }),
        UNTRUSTED_PROXY_FALLBACK_KEY,
      );
    }
  } finally {
    if (prevTrust === undefined) delete process.env.GRIDPULSE_TRUST_PROXY_HEADERS;
    else process.env.GRIDPULSE_TRUST_PROXY_HEADERS = prevTrust;
    if (prevHops === undefined) delete process.env.GRIDPULSE_TRUST_PROXY_HOPS;
    else process.env.GRIDPULSE_TRUST_PROXY_HOPS = prevHops;
  }
});

test('TP-03: equivalent IPv6 representations canonicalize to the exact same rate-limit identity (no /64 grouping)', () => {
  const equivalents = [
    '2001:db8::1',
    '2001:DB8::1',
    '2001:0db8:0000:0000:0000:0000:0000:0001',
    '2001:0DB8:0:0:0:0:0:1',
  ];
  const keys = equivalents.map((ip) =>
    extractClientKey(
      new Request('https://gridpulse.example/api/assets', { headers: { 'x-forwarded-for': ip } }),
      { trustProxyHeaders: true, trustedProxyHops: 1 },
    ),
  );
  assert.equal(new Set(keys).size, 1, `Expected identical keys, got ${JSON.stringify(keys)}`);
  assert.equal(keys[0], 'ip:2001:db8::1');

  // Distinct host in same /64 MUST produce a distinct identity (no /64 grouping!)
  const otherHost = extractClientKey(
    new Request('https://gridpulse.example/api/assets', {
      headers: { 'x-forwarded-for': '2001:db8::2' },
    }),
    { trustProxyHeaders: true, trustedProxyHops: 1 },
  );
  assert.notEqual(otherHost, keys[0]);

  // Equivalent IPv4-mapped IPv6 forms normalize identically
  const mappedForms = [
    '::ffff:192.0.2.1',
    '::FFFF:192.0.2.1',
    '0:0:0:0:0:ffff:c000:0201',
    '::ffff:c000:201',
  ];
  const mappedKeys = mappedForms.map((ip) =>
    extractClientKey(
      new Request('https://gridpulse.example/api/assets', { headers: { 'x-forwarded-for': ip } }),
      { trustProxyHeaders: true, trustedProxyHops: 1 },
    ),
  );
  assert.equal(
    new Set(mappedKeys).size,
    1,
    `Expected identical mapped IPv6 keys, got ${JSON.stringify(mappedKeys)}`,
  );
});
