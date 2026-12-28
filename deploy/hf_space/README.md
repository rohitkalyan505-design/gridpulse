---
title: GridPulse Scientific Engine
emoji: ⚡
colorFrom: blue
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# GridPulse Scientific Engine — Hugging Face Spaces Deployment Adapter

> **Status:** Deployment artifact prepared locally. **NOT** deployed and **NOT** live-verified.

## Runtime Profile (CPU Basic — Target)

- **Hardware:** 2 vCPU, 16 GB RAM, 50 GB **non-persistent** disk (wiped on every restart/rebuild).
- **Sleep Behavior:** Auto-sleeps after **48 hours** of no incoming HTTP traffic.
- **Availability Notice:** Free CPU Spaces do **NOT** guarantee 24/7 uptime or low cold-start latency. Do NOT rely on this tier for safety-critical or SLA-bound electrical operations.
- **Account Policy Verification:** Verify directly in your Hugging Face dashboard whether Docker Spaces with dynamic CPU compute are enabled on your individual free account tier before activating (`UNKNOWN` until tested in the live HF dashboard).

## Required Space Secrets (NEVER Commit Values)

- `SCIENTIFIC_SERVICE_API_KEY` (minimum 16 random characters; 32+ recommended)
- Optional (when PostgreSQL ingestion key adapter is wired):
  - `GRIDPULSE_INGEST_KEY_PEPPER`
  - `SUPABASE_URL`
  - `SUPABASE_SERVICE_ROLE_KEY`
  - `SUPABASE_STORAGE_BUCKET`

## Operational Guidance

1. **Cold Starts & Retries:** Clients calling `/v1/ingest`, `/v1/ingestion/csv`, or `/v1/pipeline/run` should use generous timeouts (30–60 s on wake-up), exponential backoff on `502`/`503`/`504`, and **always supply a deterministic `idempotency_key`** so retried live telemetry batches are safely deduplicated.
2. **No Local State:** Never persist customer telemetry, API keys, or audit artifacts to the container filesystem. All durable state belongs in Supabase PostgreSQL and private Supabase Storage buckets.
3. **Health Check:** `GET /health` returns `{ ok: true, service: "gridpulse-scientific", ingest_key_store_configured: <bool> }`.
4. **Live Ingestion Status:** Until a PostgreSQL `ApiKeyLookupProtocol` adapter is attached in `entrypoint.py`, `POST /v1/ingest` intentionally fails closed with `503 INGEST_KEY_STORE_NOT_CONFIGURED`.
