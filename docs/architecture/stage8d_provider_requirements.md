# GridPulse — Stage 8D: Provider Comparison Requirements Matrix (Gate A Pending)

> **GATE A — BLOCKED:** No database, authentication, storage, queue, or hosting provider has been selected or approved by the founder. This document defines **objective, vendor-neutral evaluation criteria only** — it does **not** select, endorse, or install any provider.

| Requirement Domain | Mandatory Security / Product Criterion | Free-Tier Risk / Question to Verify Before Selection | Port Contract (`lib/ports/contracts.ts`) |
|---|---|---|---|
| **Authentication** | Server-verified tokens; custom `tenantId` & `role` claims set only by trusted admin code; MFA option; zero client-trusted roles. | MAU limits, custom-claim support, email verification quotas, vendor lock-in on password hashes. | `AuthenticationProvider`, `SessionProvider` |
| **Session Lifecycle & Revocation** | Short-lived tokens, integer `iat`/`exp`, explicit logout revocation (`jti` or session table), rotation support. | Read/write quota cost per revocation check; TTL expiry automation. | `SessionRevocationStore` |
| **Tenant-Aware Operational DB** | Atomic optimistic concurrency (`expectedVersion`), idempotency-key uniqueness, strict tenant isolation (RLS / security rules), keyset pagination index `(tenantId, updatedAt, id)`. | Storage cap (MB/GB), idle pause/cold-start policies, concurrent connection limits, transaction support. | `AssetRepository`, `RecommendationRepository`, `ReportRepository` |
| **Durable Telemetry Storage** | Handles 5-min multi-channel time-series (`SUMMARY_ONLY` ~44 KB, gzipped `compact` ~634 KB / 5,000 records); clean retention/partitioning. | Free-tier row/storage exhaustion if raw/full JSON is stored inline. | `TelemetryRepository`, `AnomalyRepository` |
| **Immutable File / Report Storage** | Create-only writes (`overwrite=false`), GET read-back SHA-256 verification, tenant-prefixed paths, signed private downloads. | Total GB limit, egress bandwidth cap, object-count cap, versioning availability. | `FileStorageProvider` |
| **Audit Event Store** | Append-only immutability (no update/delete by app roles), indexed by `(tenantId, timestampUtc)`, exportable JSON/CSV. | Retention window limits and write throughput caps. | `AuditEventStore` |
| **Distributed Rate Limiting** | Shared atomic sliding-window or token-bucket counters across all app instances; fail-closed on store outage. | Command/request quotas on free serverless Redis/KV tiers. | `RateLimitStore` |
| **Background Job Queue** | Durable enqueue, retry/backoff, dead-letter handling, idempotency deduplication, tenant ownership. | Serverless execution timeout caps (e.g., 10–60s vs ~6s for `n=5000` pipeline run). | `BackgroundJobQueue` |
| **Backup, Export & Portability** | Automated scheduled backups, point-in-time recovery (if offered), standard SQL/JSON/object export with zero proprietary lock-in. | Free tiers frequently omit automated backups or PITR — document manual export drill requirement. | All repositories |
| **Free-Tier Commercial Terms** | Verify whether commercial pilot usage is permitted on the free tier, pause-on-inactivity behavior, and upgrade pricing cliff. | Some free tiers forbid commercial use or auto-pause after 7 days of inactivity. | Operational gate |

## Required Founder Decision Before Stage 8D Implementation Can Begin

1. **Identity / Auth provider** (or explicit decision to self-host an open-source auth service).
2. **Operational & Telemetry database provider(s)** (verifying atomic OCC + RLS/rules + keyset indexing).
3. **Immutable artifact / file storage provider** (verifying create-only + SHA-256 read-back + egress limits).
4. **Rate-limit store & job-queue hosting strategy** (single container vs serverless + KV).
5. **Confirm whether any paid tier budget (> ₹0) is approved** when free-tier limits are reached.

*Once approved, each provider will be implemented cleanly as an isolated adapter fulfilling `lib/ports/contracts.ts`, accompanied by integration tests, security rules tests, authenticated Playwright E2E tests, and a backup/restore drill.*
