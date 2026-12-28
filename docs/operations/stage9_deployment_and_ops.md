# GridPulse — Stage 9 Deployment, Operations & Recovery Guide

> **Status:** `DEVELOPMENT READY` — Local adapters, SQL migrations, Dockerfile, tests, and config templates are prepared. **NOT** deployed, **NOT** cloud-verified, and **NOT** production-ready.

## 1. Locked Target Service Map

| Layer | Locked Provider | Local Artifact | Live Status |
|---|---|---|---|
| Authentication | Supabase Auth | [auth.ts](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/lib/supabase/auth.ts) | NOT CONNECTED |
| Core DB & Time-Series | Supabase PostgreSQL | [0001_gridpulse_core_schema.sql](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/supabase/migrations/0001_gridpulse_core_schema.sql) | NOT APPLIED |
| Tenant Isolation | PostgreSQL RLS (`ENABLE` + `FORCE`) | [0002_gridpulse_rls_policies.sql](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/supabase/migrations/0002_gridpulse_rls_policies.sql) | NOT APPLIED |
| Raw Files & Evidence | Supabase Storage (private buckets) | [storage.ts](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/lib/supabase/storage.ts), [storage-adapter.ts](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/lib/supabase/storage-adapter.ts) | NOT CONNECTED |
| Frontend Hosting | Vercel | [vercel.json](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/vercel.json) | **BLOCKED (Hobby non-commercial ToS)** |
| Scientific & Ingestion Engine | Hugging Face Docker Space (CPU Basic target) | [Dockerfile](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/deploy/hf_space/Dockerfile), [entrypoint.py](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/deploy/hf_space/entrypoint.py) | NOT DEPLOYED |
| Live Telemetry Ingestion | FastAPI `POST /v1/ingest` (hashed site API keys) | [ingest.py](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/scientific/api/ingest.py) | LOCAL HANDLER ONLY |
| Mobile Alerts (`HIGH`/`URGENT`) | Telegram Bot API | [telegram.ts](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/services/alerts/telegram.ts) | NOT CONNECTED |
| Email Alerts & Summaries | Resend | [resend.ts](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/services/alerts/resend.ts) | NOT CONNECTED |

## 2. Critical Restrictions & Upgrade Triggers

1. **Vercel Hobby Commercial Restriction:** Vercel's Hobby plan strictly prohibits commercial/revenue-generating deployments. Any commercial GridPulse deployment requires **Vercel Pro** or an approved commercial-friendly host.
2. **Supabase Free (500 MB DB / 1 GB Storage / 1-week pause):**
   - No automatic backups or PITR on Free — run scheduled `pg_dump` exports before any schema change or pilot intake.
   - Monitor `pg_database_size(current_database())` weekly; evaluate monthly range partitioning on `telemetry_readings` at ~150 MB (30%) and plan archival/upgrade before 350 MB (70%).
   - Projects auto-pause after **1 week of inactivity**; keep-alive or Pro upgrade required for unattended pilots.
3. **Hugging Face Spaces (CPU Basic):**
   - Free CPU Basic sleeps after **48 hours** of no incoming HTTP traffic and has **non-persistent disk (50 GB)**.
   - Verify Docker Space availability on your individual $0 account inside the HF dashboard before activation (`UNKNOWN` until checked).
   - Clients must retry `502`/`503`/`504` with deterministic `idempotency_key` headers/fields.
4. **Resend Free Cap:** 3,000 emails/month and **100 emails/day** (resets midnight UTC). Never use for high-frequency telemetry chatter; reserve for `HIGH`/`URGENT` alerts and periodic owner summaries.
5. **Telegram Bot API:** Users must start/authorize the bot (`/start`) before private delivery works. Respect `429 retry_after` and keep global broadcasts well below 30 msg/s (1 msg/s per private chat).

## 3. Data, Auth & Tenant Flow

```
User Browser -> Vercel (Next.js) -> Supabase Auth (/auth/v1/user, app_metadata)
                                 -> Supabase PostgreSQL (RLS ENABLE + FORCE)
                                 -> Supabase Storage (private bucket, signed URLs after tenant check)

Meter / Edge Gateway -> Hugging Face Space FastAPI POST /v1/ingest
                     -> SHA-256(+pepper) lookup in public.ingestion_api_keys
                     -> server-derived organization_id & site_id (rejects mismatch 403)
                     -> strict UTC + SI units + CT/PT ratio + idempotency dedupe
```

## 4. Degraded Modes, Secret Rotation & Incident Recovery

- **Degraded Auth:** Unconfigured Supabase Auth fails closed (`503 AUTH_NOT_CONFIGURED`).
- **Degraded Ingestion:** Missing PostgreSQL `ApiKeyLookupProtocol` fails closed (`503 INGEST_KEY_STORE_NOT_CONFIGURED`). Clients retry safely using `idempotency_key`.
- **Degraded Notifications:** Telegram/Resend failures return `{ delivered: false }`, never fabricate success, and never mutate scientific alert severity.
- **Secret Rotation:**
  - Site API keys: insert new hashed key → update edge gateway → verify traffic → set `revoked_at_utc` on old key.
  - `SCIENTIFIC_SERVICE_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `TELEGRAM_BOT_TOKEN`, `RESEND_API_KEY`: rotate in provider dashboard, update Space/Vercel secrets, redeploy, and verify `/health` + admin `/api/status`.
- **Open Pre-Existing Tracked Items:** `SEC-02` (distributed rate-limit store + verified proxy chain), `SCI-01` (`OverloadCycle.sensor_id` deferred Gate D).

## 5. Field Pilot Prerequisites (Not Yet Met)

- Real Supabase staging project + applied migrations + live cross-tenant RLS test proof.
- Real Hugging Face Space (or paid container host) deployment + live `POST /v1/ingest` round-trip proof.
- PostgreSQL `ApiKeyLookupProtocol` implementation wired into `deploy/hf_space/entrypoint.py`.
- Commercial hosting resolution for Vercel (`Pro` or approved alternative).
- Live Telegram (`/start`) and Resend (verified domain) delivery test.
- Founder sign-off and real utility telemetry/NDA approval.
