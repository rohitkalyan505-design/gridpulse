/**
 * GridPulse — Stage 9 Remediation & Security Closure Tests
 * Covers: Supabase Auth membershipResolver & jti revocation, role reconciliation,
 * Storage HTTP 400 duplicate / orphan cleanup / siteIds enforcement,
 * Telegram/Resend persistent dedupe hooks & tenant scoping,
 * 0001/0002/0003 SQL/RLS static privilege-escalation checks, and deployment configs.
 *
 * ZERO real network calls, ZERO real DB mutations, ZERO real secrets.
 */

import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { createSignedSessionToken, extractSignedSessionJti, verifyRequestActor } from '@/lib/auth/session';
import { InMemorySessionRevocationStore } from '@/lib/ports/contracts';
import { fromSiteRole, requireTenantAccess, toSiteRole } from '@/lib/permissions/roles';
import {
  createSupabaseMembershipResolver,
  SupabaseAuthProvider,
  SupabaseSessionRevocationStore,
} from '@/lib/supabase/auth';
import {
  buildScopedStoragePath,
  SupabasePrivateStorageAdapter,
} from '@/lib/supabase/storage-adapter';
import { ResendEmailAdapter } from '@/services/alerts/resend';
import { TelegramNotificationAdapter } from '@/services/alerts/telegram';

const FAKE_SUPABASE_URL = 'https://gridpulse-test.supabase.local';
const FAKE_ANON_KEY = 'anon-test-value-not-real';
const FAKE_SERVICE_KEY = 'service-test-value-not-real';

test('Stage 9 role reconciliation preserves least privilege and existing RBAC', () => {
  assert.equal(toSiteRole('PLATFORM_ADMIN'), 'platform_admin');
  assert.equal(toSiteRole('TENANT_ADMIN'), 'site_admin');
  assert.equal(toSiteRole('ENGINEER'), 'site_admin');
  assert.equal(toSiteRole('READ_ONLY'), 'viewer');

  assert.equal(fromSiteRole('platform_admin'), 'PLATFORM_ADMIN');
  assert.equal(fromSiteRole('site_admin'), 'ENGINEER');
  assert.equal(fromSiteRole('site_admin', 'TENANT_ADMIN'), 'TENANT_ADMIN');
  assert.equal(fromSiteRole('viewer'), 'READ_ONLY');
  assert.equal(fromSiteRole('unknown_role'), null);
});

test('Stage 9 SupabaseAuthProvider rejects user_metadata spoofing and blocks claims-only PLATFORM_ADMIN', async () => {
  const provider = new SupabaseAuthProvider({
    supabaseUrl: FAKE_SUPABASE_URL,
    anonKey: FAKE_ANON_KEY,
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          id: 'user-123',
          email: 'eng@example.invalid',
          app_metadata: { organization_id: 'org-1', site_role: 'site_admin', site_ids: ['site-a'] },
          user_metadata: { role: 'PLATFORM_ADMIN', tenant_id: 'org-evil' },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
  });

  const actor = await provider.verifyCredential('fake-jwt-token');
  assert.equal(actor.uid, 'user-123');
  assert.equal(actor.tenantId, 'org-1');
  assert.equal(actor.role, 'ENGINEER');
  assert.deepEqual(actor.siteIds, ['site-a']);
  assert.equal(actor.authSource, 'supabase_jwt');
  assert.equal((await provider.getHealthStatus()).liveReady, false);

  // Even app_metadata cannot mint PLATFORM_ADMIN without authoritative membershipResolver
  const platformSpoof = new SupabaseAuthProvider({
    supabaseUrl: FAKE_SUPABASE_URL,
    anonKey: FAKE_ANON_KEY,
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          id: 'user-p',
          app_metadata: { organization_id: 'org-1', role: 'PLATFORM_ADMIN', site_role: 'platform_admin' },
        }),
        { status: 200 },
      ),
  });
  await assert.rejects(() => platformSpoof.verifyCredential('tok'), /missing required/);
});

test('Stage 9 membershipResolver separates platform_admins from tenant tables and denies inactive users', async () => {
  // Tenant row claiming PLATFORM_ADMIN MUST be rejected when platform_admins is empty
  const rogueTenantResolver = createSupabaseMembershipResolver({
    supabaseUrl: FAKE_SUPABASE_URL,
    serviceRoleKey: FAKE_SERVICE_KEY,
    fetchImpl: async (input) => {
      const url = String(input);
      if (url.includes('/platform_admins')) return new Response('[]', { status: 200 });
      if (url.includes('/organization_members')) {
        return new Response(
          JSON.stringify([{ organization_id: 'org-1', role: 'PLATFORM_ADMIN', site_role: 'platform_admin' }]),
          { status: 200 },
        );
      }
      return new Response('[]', { status: 200 });
    },
  });
  assert.equal(await rogueTenantResolver('u-rogue'), null);

  // Authorized platform admin inside public.platform_admins succeeds
  const realPlatformResolver = createSupabaseMembershipResolver({
    supabaseUrl: FAKE_SUPABASE_URL,
    serviceRoleKey: FAKE_SERVICE_KEY,
    fetchImpl: async (input) => {
      const url = String(input);
      if (url.includes('/platform_admins')) return new Response(JSON.stringify([{ user_id: 'u-root' }]), { status: 200 });
      return new Response('[]', { status: 200 });
    },
  });
  const rootMembership = await realPlatformResolver('u-root');
  assert.equal(rootMembership?.role, 'PLATFORM_ADMIN');
  assert.equal(rootMembership?.active, true);

  // Normal member resolves live siteIds
  const memberResolver = createSupabaseMembershipResolver({
    supabaseUrl: FAKE_SUPABASE_URL,
    serviceRoleKey: FAKE_SERVICE_KEY,
    fetchImpl: async (input) => {
      const url = String(input);
      if (url.includes('/platform_admins')) return new Response('[]', { status: 200 });
      if (url.includes('/organization_members')) {
        return new Response(
          JSON.stringify([{ organization_id: 'org-1', role: 'ENGINEER', site_role: 'site_admin' }]),
          { status: 200 },
        );
      }
      if (url.includes('/site_memberships')) {
        return new Response(JSON.stringify([{ site_id: 'site-a' }]), { status: 200 });
      }
      return new Response('[]', { status: 200 });
    },
  });
  const resolved = await memberResolver('u-eng');
  assert.equal(resolved?.role, 'ENGINEER');
  assert.deepEqual(resolved?.siteIds, ['site-a']);
});

test('Stage 9 HMAC jti revocation rejects revoked tokens and fails closed when revocation store fails', async () => {
  const secret = 's'.repeat(40);
  const prevSecret = process.env.GRIDPULSE_SESSION_SECRET;
  process.env.GRIDPULSE_SESSION_SECRET = secret;
  try {
    const token = createSignedSessionToken(
      { uid: 'u1', email: 'u1@example.invalid', tenantId: 'org-1', role: 'ENGINEER' },
      { secret },
    );
    const jti = extractSignedSessionJti(token);
    assert.ok(jti);

    const store = new InMemorySessionRevocationStore();
    const req = new Request('https://gridpulse.local/api/assets', {
      headers: { Cookie: `gp_session=${encodeURIComponent(token)}` },
    });

    // Valid before revoke
    const okActor = await verifyRequestActor(req, { revocationStore: store });
    assert.equal(okActor.uid, 'u1');

    // Rejected after revoke
    await store.revoke(jti!, Math.floor(Date.now() / 1000) + 3600);
    await assert.rejects(() => verifyRequestActor(req, { revocationStore: store }), /revoked/i);

    // Unreachable revocation store fails closed (503)
    const downStore = new SupabaseSessionRevocationStore({
      supabaseUrl: FAKE_SUPABASE_URL,
      serviceRoleKey: FAKE_SERVICE_KEY,
      fetchImpl: async () => new Response('down', { status: 503 }),
    });
    await assert.rejects(() => verifyRequestActor(req, { revocationStore: downStore }), /unreachable/i);
  } finally {
    if (prevSecret === undefined) delete process.env.GRIDPULSE_SESSION_SECRET;
    else process.env.GRIDPULSE_SESSION_SECRET = prevSecret;
  }
});

test('Stage 9 SupabasePrivateStorageAdapter enforces siteIds, HTTP 400 duplicate, orphan cleanup, and SHA-256 read-back', async () => {
  const bytes = Buffer.from('{"ok":true}\n', 'utf8');
  const expectedSha = crypto.createHash('sha256').update(bytes).digest('hex');
  const stored = new Map<string, Uint8Array>();
  let deletedUrls: string[] = [];

  const adapter = new SupabasePrivateStorageAdapter({
    supabaseUrl: FAKE_SUPABASE_URL,
    serviceRoleKey: FAKE_SERVICE_KEY,
    bucket: 'gridpulse-private-test',
    maxUploadBytes: 1024,
    fetchImpl: async (input, init) => {
      const url = String(input);
      if (url.includes('/object/sign/')) {
        return new Response(
          JSON.stringify({ signedURL: '/object/sign/gridpulse-private-test/demo?token=signed-demo' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (init?.method === 'DELETE') {
        deletedUrls.push(url);
        stored.delete(url);
        return new Response('', { status: 200 });
      }
      if (init?.method === 'POST') {
        if (url.endsWith('/dup400.json')) {
          return new Response(JSON.stringify({ statusCode: '409', error: 'Duplicate', message: 'The resource already exists' }), { status: 400 });
        }
        stored.set(url, url.endsWith('/corrupt.json') ? Buffer.from('CORRUPTED') : new Uint8Array(init.body as Buffer));
        return new Response('{}', { status: 200 });
      }
      const hit = stored.get(url);
      if (!hit) return new Response('', { status: 404 });
      return new Response(Buffer.from(hit), { status: 200 });
    },
  });

  const scopedKey = buildScopedStoragePath({
    organizationId: 'org-1',
    siteId: 'site-a',
    category: 'raw',
    objectKey: 'batch-01.json',
  });
  const receipt = await adapter.putImmutableObjectForActor({
    actor: { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', authSource: 'supabase_jwt', siteIds: ['site-a'] },
    targetTenantId: 'org-1',
    siteId: 'site-a',
    category: 'raw',
    objectKey: 'batch-01.json',
    bytes,
    contentType: 'application/json',
    expectedClientSha256: expectedSha,
  });
  assert.equal(receipt.sha256, expectedSha);

  // Cross-site upload and download denied for engineer limited to site-a
  await assert.rejects(
    () =>
      adapter.putImmutableObjectForActor({
        actor: { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', authSource: 'supabase_jwt', siteIds: ['site-a'] },
        targetTenantId: 'org-1',
        siteId: 'site-b',
        category: 'raw',
        objectKey: 'batch-02.json',
        bytes,
        contentType: 'application/json',
      }),
    /not authorized for site/,
  );
  await assert.rejects(
    () =>
      adapter.createSignedUrlAfterAuth({
        actor: { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', authSource: 'supabase_jwt', siteIds: ['site-a'] },
        targetTenantId: 'org-1',
        objectKey: 'org/org-1/site/site-b/raw/secret.json',
      }),
    /not authorized for site/,
  );

  // HTTP 400 Supabase Duplicate throws StorageConflictError
  await assert.rejects(
    () =>
      adapter.putImmutableObject({
        tenantId: 'org-1',
        objectKey: 'raw/dup400.json',
        bytes,
        contentType: 'application/json',
      }),
    /already exists/,
  );

  // Corrupted read-back triggers DELETE cleanup
  deletedUrls = [];
  await assert.rejects(
    () =>
      adapter.putImmutableObject({
        tenantId: 'org-1',
        objectKey: 'raw/corrupt.json',
        bytes,
        contentType: 'application/json',
      }),
    /cleanup=deleted/,
  );
  assert.equal(deletedUrls.length, 1);

  const signed = await adapter.createSignedUrlAfterAuth({
    actor: { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', authSource: 'supabase_jwt', siteIds: ['site-a'] },
    targetTenantId: 'org-1',
    objectKey: scopedKey,
    expiresInSeconds: 300,
  });
  assert.ok(signed.signedUrl.includes('/storage/v1/object/sign/'));
  requireTenantAccess(
    { uid: 'u1', email: null, tenantId: 'org-1', role: 'READ_ONLY', authSource: 'supabase_jwt' },
    'org-1',
  );
});

test('Stage 9 Telegram and Resend enforce tenant scope, external dedupeChecker, and isolate onReceipt errors', async () => {
  let tgCalls = 0;
  const tg = new TelegramNotificationAdapter({
    botToken: '123456:FAKE_TOKEN_FOR_UNIT_TEST_ONLY',
    allowedChatIds: ['987654321'],
    allowedTenantIds: ['org-1'],
    dedupeChecker: async (k) => k === 'already-sent',
    onReceipt: async () => { throw new Error('receipt sink down'); },
    fetchImpl: async () => {
      tgCalls += 1;
      return new Response(JSON.stringify({ ok: true, result: { message_id: 9 } }), { status: 200 });
    },
  });

  // Wrong tenant blocked
  const wrongTenant = await tg.send({
    tenantId: 'org-2',
    recommendationId: 'rec-1',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: 'alert',
    recipientRef: '987654321',
  });
  assert.equal(wrongTenant.delivered, false);
  assert.equal(tgCalls, 0);

  // External dedupe suppresses send
  const extDup = await tg.send({
    tenantId: 'org-1',
    recommendationId: 'rec-1',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: 'alert',
    recipientRef: '987654321',
    dedupeKey: 'already-sent',
  });
  assert.equal(extDup.suppressed, true);
  assert.equal(tgCalls, 0);

  // Receipt sink failure does NOT break delivery result
  const okTg = await tg.send({
    tenantId: 'org-1',
    recommendationId: 'rec-2',
    assetId: 'TX-1',
    priority: 'URGENT',
    summary: 'alert',
    recipientRef: '987654321',
    dedupeKey: 'fresh-tg',
  });
  assert.equal(okTg.delivered, true);

  let emCalls = 0;
  const em = new ResendEmailAdapter({
    apiKey: 're_fake_test_key_not_real',
    fromEmail: 'alerts@gridpulse.invalid',
    dedupeChecker: async (k) => k === 'em-already-sent',
    onReceipt: async () => { throw new Error('receipt sink down'); },
    fetchImpl: async () => {
      emCalls += 1;
      return new Response(JSON.stringify({ id: 'em-1' }), { status: 200 });
    },
  });
  const emDup = await em.send({
    tenantId: 'org-1',
    recommendationId: 'rec-1',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: 'alert',
    recipientRef: 'owner@example.invalid',
    dedupeKey: 'em-already-sent',
  });
  assert.equal(emDup.suppressed, true);
  assert.equal(emCalls, 0);

  const emOk = await em.send({
    tenantId: 'org-1',
    recommendationId: 'rec-2',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: '<script>alert(1)</script>',
    recipientRef: 'owner@example.invalid',
    dedupeKey: 'em-fresh',
  });
  assert.equal(emOk.delivered, true);
});

test('Stage 9 forward-only migration 0003 closes S9-RLS-01 through S9-RLS-07 statically', () => {
  const root = process.cwd();
  const m1 = fs.readFileSync(path.join(root, 'supabase', 'migrations', '0001_gridpulse_core_schema.sql'), 'utf8');
  const m2 = fs.readFileSync(path.join(root, 'supabase', 'migrations', '0002_gridpulse_rls_policies.sql'), 'utf8');
  const m3 = fs.readFileSync(path.join(root, 'supabase', 'migrations', '0003_stage9_security_hardening.sql'), 'utf8');

  // 0001 & 0002 preserved; 0003 fixes every SQL finding forward-only
  assert.ok(m1.includes('key_hash_sha256'));
  assert.ok(m2.includes('ENABLE ROW LEVEL SECURITY'));

  // S9-RLS-01: platform_admins table & gp_is_platform_admin reads ONLY platform_admins
  assert.ok(m3.includes('CREATE TABLE IF NOT EXISTS public.platform_admins'));
  assert.ok(m3.includes('platform_admins_deny_clients'));
  const fnMatch = m3.match(/CREATE OR REPLACE FUNCTION public\.gp_is_platform_admin\(\)[\s\S]*?\$\$;/);
  assert.ok(fnMatch && fnMatch[0].includes('public.platform_admins') && !fnMatch[0].includes('organization_members'));
  assert.ok(m3.includes("role IN ('TENANT_ADMIN', 'ENGINEER', 'READ_ONLY')"));
  assert.ok(m3.includes("site_role IN ('site_admin', 'viewer')"));

  // S9-RLS-06: role <-> site_role pairing CHECK
  assert.ok(m3.includes('chk_org_members_role_pair'));

  // S9-RLS-02: immutable tenant key & scientific field triggers + DELETE revocations
  for (const sym of [
    'gp_prevent_org_id_change',
    'gp_prevent_org_site_change',
    'gp_protect_decision_scientific_fields',
    'gp_protect_alert_scientific_fields',
    'REVOKE DELETE ON TABLE',
  ]) {
    assert.ok(m3.includes(sym), `Missing ${sym} in 0003`);
  }

  // S9-RLS-03: audit_logs server-derived actor_role & append-only lock
  assert.ok(m3.includes('gp_enforce_audit_log_actor'));
  assert.ok(m3.includes('gp_deny_audit_mutation'));
  assert.ok(m3.includes('REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_logs'));

  // S9-RLS-04: composite tenant FKs
  for (const fk of [
    'fk_raw_files_transformer_scoped',
    'fk_telemetry_raw_file_scoped',
    'fk_alerts_decision_scoped',
    'fk_reports_transformer_scoped',
    'fk_reports_storage_file_scoped',
    'fk_audit_logs_site_scoped',
  ]) {
    assert.ok(m3.includes(fk), `Missing ${fk} in 0003`);
  }

  // S9-RLS-05: storage.objects guarded policies
  assert.ok(m3.includes('gp_storage_path_has_access'));
  assert.ok(m3.includes('gp_storage_deny_update'));
  assert.ok(m3.includes('gp_storage_deny_delete'));

  // S9-ING-01 & S9-AUTH-01 persistent tables
  assert.ok(m3.includes('CREATE TABLE IF NOT EXISTS public.ingestion_idempotency_keys'));
  assert.ok(m3.includes('CREATE TABLE IF NOT EXISTS public.revoked_sessions'));
  assert.ok(m3.includes('ingestion_idempotency_deny_clients'));
  assert.ok(m3.includes('revoked_sessions_deny_clients'));
});

test('AUDIT-NEW-01: verifyRequestActor enforces signed valid jti and server-page guard checks revocation', async () => {
  const secret = 'k'.repeat(40);
  const prevSecret = process.env.GRIDPULSE_SESSION_SECRET;
  process.env.GRIDPULSE_SESSION_SECRET = secret;
  const store = new InMemorySessionRevocationStore();
  const sign = (payload: Record<string, unknown>) => {
    const body = Buffer.from(JSON.stringify(payload), 'utf8').toString('base64url');
    const sig = crypto.createHmac('sha256', secret).update(body).digest('base64url');
    return `${body}.${sig}`;
  };
  const now = Math.floor(Date.now() / 1000);
  const makeReq = (tok: string) =>
    new Request('https://gridpulse.local/api/assets', {
      headers: { Cookie: `gp_session=${encodeURIComponent(tok)}` },
    });

  try {
    // Missing jti -> rejected even when validly signed
    const noJti = sign({ uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', iat: now, exp: now + 3600 });
    await assert.rejects(() => verifyRequestActor(makeReq(noJti), { revocationStore: store }), /Missing required session jti/);

    // Empty / malformed jti -> rejected
    const emptyJti = sign({ uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', jti: '', iat: now, exp: now + 3600 });
    await assert.rejects(() => verifyRequestActor(makeReq(emptyJti), { revocationStore: store }), /Malformed session jti/);
    const badJti = sign({ uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', jti: 'bad jti!', iat: now, exp: now + 3600 });
    await assert.rejects(() => verifyRequestActor(makeReq(badJti), { revocationStore: store }), /Malformed session jti/);

    // Altered jti breaks signature
    const validTok = createSignedSessionToken(
      { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', jti: 'jti-valid-0001' },
      { secret, nowSeconds: now },
    );
    const [, validSig] = validTok.split('.');
    const alteredBody = Buffer.from(
      JSON.stringify({ uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', jti: 'jti-other-9999', iat: now, exp: now + 3600 }),
      'utf8',
    ).toString('base64url');
    await assert.rejects(() => verifyRequestActor(makeReq(`${alteredBody}.${validSig}`), { revocationStore: store }), /Invalid session signature/);

    // Expired session -> rejected
    const expiredTok = createSignedSessionToken(
      { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', jti: 'jti-expired-01' },
      { secret, nowSeconds: now - 7200, ttlSeconds: 60 },
    );
    await assert.rejects(() => verifyRequestActor(makeReq(expiredTok), { revocationStore: store }), /expired/i);

    // Missing GRIDPULSE_SESSION_SECRET -> fail closed 503
    delete process.env.GRIDPULSE_SESSION_SECRET;
    await assert.rejects(() => verifyRequestActor(makeReq(validTok), { revocationStore: store }), /GRIDPULSE_SESSION_SECRET/);

    // Server component guard also enforces requireJti: true and revocation store
    const guardSrc = fs.readFileSync(path.join(process.cwd(), 'lib', 'auth', 'server-page-guard.ts'), 'utf8');
    assert.ok(guardSrc.includes('requireJti: true'));
    assert.ok(guardSrc.includes('SupabaseSessionRevocationStore'));
  } finally {
    if (prevSecret === undefined) delete process.env.GRIDPULSE_SESSION_SECRET;
    else process.env.GRIDPULSE_SESSION_SECRET = prevSecret;
  }
});

test('AUDIT-NEW-04, 05, 06: storage org-path denial, deterministic membership query, and notification dedupe failure isolation', async () => {
  // AUDIT-NEW-04: Non-admin engineer denied org-level storage path without site/
  const storage = new SupabasePrivateStorageAdapter({
    supabaseUrl: FAKE_SUPABASE_URL,
    serviceRoleKey: FAKE_SERVICE_KEY,
    bucket: 'gp-test',
    fetchImpl: async () => new Response(JSON.stringify({ signedURL: '/object/sign/gp-test/ok?t=1' }), { status: 200 }),
  });
  await assert.rejects(
    () =>
      storage.createSignedUrlAfterAuth({
        actor: { uid: 'u1', email: null, tenantId: 'org-1', role: 'ENGINEER', authSource: 'supabase_jwt', siteIds: ['site-a'] },
        targetTenantId: 'org-1',
        objectKey: 'org/org-1/audit/report.json',
      }),
    /without a site scope/,
  );
  const adminSigned = await storage.createSignedUrlAfterAuth({
    actor: { uid: 'u-adm', email: null, tenantId: 'org-1', role: 'TENANT_ADMIN', authSource: 'supabase_jwt' },
    targetTenantId: 'org-1',
    objectKey: 'org/org-1/audit/report.json',
  });
  assert.ok(adminSigned.signedUrl.includes('/storage/v1/object/sign/'));

  // AUDIT-NEW-05: membershipResolver passes deterministic ORDER BY and optional targetTenantId
  const seenUrls: string[] = [];
  const resolver = createSupabaseMembershipResolver({
    supabaseUrl: FAKE_SUPABASE_URL,
    serviceRoleKey: FAKE_SERVICE_KEY,
    targetTenantId: 'org-pinned',
    fetchImpl: async (input) => {
      seenUrls.push(String(input));
      return new Response('[]', { status: 200 });
    },
  });
  await resolver('u-multi');
  const omUrl = seenUrls.find((u) => u.includes('/organization_members')) ?? '';
  assert.ok(omUrl.includes('organization_id=eq.org-pinned'));
  assert.ok(omUrl.includes('order=created_at_utc.asc'));

  // AUDIT-NEW-06: throwing dedupeChecker fails closed safely (no exception, no network call) + Resend tenant allowlist
  let tgSent = 0;
  const tg = new TelegramNotificationAdapter({
    botToken: '123456:FAKE_TOKEN_FOR_UNIT_TEST_ONLY',
    allowedChatIds: ['987654321'],
    dedupeChecker: async () => { throw new Error('db blip'); },
    fetchImpl: async () => {
      tgSent += 1;
      return new Response('{}', { status: 200 });
    },
  });
  const tgRes = await tg.send({
    tenantId: 'org-1',
    recommendationId: 'rec-1',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: 'alert',
    recipientRef: '987654321',
  });
  assert.equal(tgRes.delivered, false);
  assert.equal(tgRes.suppressed, true);
  assert.equal(tgSent, 0);

  let emSent = 0;
  const em = new ResendEmailAdapter({
    apiKey: 're_fake_test_key_not_real',
    fromEmail: 'alerts@gridpulse.invalid',
    allowedTenantIds: ['org-1'],
    dedupeChecker: async () => { throw new Error('db blip'); },
    fetchImpl: async () => {
      emSent += 1;
      return new Response('{}', { status: 200 });
    },
  });
  const emTenantDenied = await em.send({
    tenantId: 'org-2',
    recommendationId: 'rec-1',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: 'alert',
    recipientRef: 'owner@example.invalid',
  });
  assert.equal(emTenantDenied.delivered, false);
  assert.equal(emSent, 0);

  const emFailClosed = await em.send({
    tenantId: 'org-1',
    recommendationId: 'rec-1',
    assetId: 'TX-1',
    priority: 'HIGH',
    summary: 'alert',
    recipientRef: 'owner@example.invalid',
  });
  assert.equal(emFailClosed.delivered, false);
  assert.equal(emFailClosed.suppressed, true);
  assert.equal(emSent, 0);
});
