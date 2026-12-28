# GridPulse — Stage 8F: Async Processing, Observability & Disaster Recovery

> **Honest Status Notice:** `InMemoryBackgroundJobQueue`, `InMemoryMetricsRegistry`, and `NoopAlertSink` are **single-process, ephemeral, development-only implementations**. No distributed queue, live alert notification sink, automated cloud backup, or production deployment is configured yet.

## 1. Background Job Contract (`lib/ports/contracts.ts`, `lib/jobs/in-memory-queue.ts`)
- **Lifecycle:** `CREATED` → `QUEUED` → `RUNNING` → `COMPLETED` | `FAILED` | `CANCELLED`.
- **Safety Guarantees:**
  - Idempotency deduplication scoped per `(tenantId, idempotencyKey)`.
  - Retry ceiling (`maxAttempts`, default `3`, max `10`); retries transition `RUNNING → QUEUED` until attempts are exhausted, then `FAILED` with explicit `lastErrorCode` and `lastErrorMessage`.
  - Strict tenant ownership on `getJob()`, `cancelJob()`, and `listJobs()`.
  - Zero silent error swallowing — every transition emits a structured log event with `jobId` and `tenantId`.

## 2. Structured Observability (`lib/observability/logger.ts`, `metrics.ts`)
- Single-line JSON logs with `timestampUtc`, `level`, `event`, `requestId`, `jobId`, `tenantId`, `route`, `status`, `errorCode`, `durationMs`, and recursively redacted `metadata` (strips secrets, passwords, tokens, API keys, cookies, emails).
- **Proposed Metrics & Alert Thresholds (not SLA guarantees):**
  - `api_errors_total` (10), `auth_failures_total` (25), `ingestion_failures_total` (10), `job_failures_total` (5), `storage_failures_total` (3), `rate_limit_blocks_total` (50).
- **External Notifications:** Disabled (`NoopAlertSink.sendsExternalNotifications = false`). No external webhook/email/SMS alerts are sent without explicit founder approval.

## 3. Backup, Retention & Proposed Recovery Targets
- **Proposed Targets (NOT achieved guarantees — requires Stage 8D persistent providers):**
  - **RPO (proposed):** ≤ 24 h for operational metadata & workflow audit logs; raw telemetry retained immutably in object storage.
  - **RTO (proposed):** ≤ 4 h for controlled pilot restoration via scripted database + object restore.
- **Retention Tiers (proposed):**
  - Raw immutable CSV/JSON telemetry: tenant-configurable (e.g., 12–36 months).
  - Compact scientific results & `SUMMARY_ONLY` run records: 36+ months.
  - Workflow transition & audit logs: append-only, immutable per regulatory/customer policy.
- **Verification Requirement:** At least one full restore drill (verify row counts, SHA-256 artifact checksums, tenant rules, and `run_id` replayability) must pass before any controlled pilot.
- **Deployment & Rollback Checklist:** Versioned migrations only, immutable artifact storage (no overwrites), health + readiness probe gates, instant app rollback without mutating append-only audit history.
