# GridPulse Stage 5 — Integration Foundation & Operational Status

> **Stage 8A Policy Reconciliation Note:** Firebase Auth, Firestore, Supabase Storage, Groq, and Gemini references below reflect the **historical Stage 5 adapter drafts**. Final database, authentication, storage, and AI provider selections are **paused and deferred** pending founder free-tier evaluation. See `docs/architecture/stage8c_provider_neutral_ports.md` and `docs/architecture/stage8d_provider_requirements.md` for the active provider-neutral contract boundaries.

This document explicitly separates **what is implemented and tested locally**, **what is an adapter/interface boundary**, and **what requires external credentials, hardware, or live customer onboarding**.

## 1. Integration Matrix

| Component | Path | Status | Requires Credentials / Extra Packages | Live Verified |
|---|---|---|---|---|
| Deterministic Scientific Engine (Steps 1–7) | `scientific/{contracts,ingestion,validation,features,thermal,imbalance,pipeline,anomaly}/` | Implemented & tested locally | None | N/A (pure Python; synthetic tests only) |
| Operational Decision Support (Step 8) | `scientific/decisions/` | Implemented & tested locally | None | N/A (pure Python; synthetic tests only) |
| Python Service Bridge | `scientific/api/service.py` | Handler implemented & tested locally (`m5_integrity_only` explicit mode) | `fastapi`, `uvicorn`, `SCIENTIFIC_SERVICE_API_KEY` to serve over HTTP | No |
| Local Verified Audit Artifact Store | `scientific/api/storage.py` | Implemented & tested locally (create-only + SHA-256 read-back) | Local filesystem directory | Local tests only |
| Supabase Storage Adapter (files ONLY) | `scientific/api/storage.py`, `lib/supabase/storage.ts` | Adapter implemented (`x-upsert: false` + GET read-back SHA-256); fails closed when unconfigured | `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET` | No |
| Firebase Auth & Firestore | `lib/auth/session.ts`, `lib/firebase/config.ts`, `lib/firebase/repository.ts` | Boundary, RBAC, tenant scoping, server-component guard, and in-memory repo implemented (`liveAuthReady=false`; `gridpulse-dev` allowed if real keys supplied) | `firebase`, `firebase-admin`, service-account env vars in `.env.local` | No |
| Workflow Lifecycle Engine | `services/alerts/workflow.ts` | Implemented & tested locally | Persistent Firestore repository for production | Local tests only |
| Bounded Grounded AI Explanation | `services/ai/explanation.ts` | Deterministic fallback + strict grounding/numeric validator + Groq primary & Gemini REST secondary paths implemented | `GROQ_API_KEY` (primary), `GEMINI_API_KEY` (secondary) | No |
| Meter / SCADA Telemetry Connector | `services/integrations/boundaries.ts` | Interface boundary only | Customer meter/head-end API specs & credentials | No |
| AMI / AMISP Head-End Connector | `services/integrations/boundaries.ts` | Interface boundary only | AMISP partner API specs & onboarding | No |
| CMMS / Work-Order Connector | `services/integrations/boundaries.ts` | Draft-review interface boundary only | CMMS API credentials (e.g., SAP PM / Maximo / ServiceNow) | No |
| Notification Provider | `services/alerts/notifications.ts` | Unconfigured boundary only (never claims delivery) | Email/SMS/webhook provider credentials | No |
| Customer Data Export | `scientific/pipeline/contracts.py`, `scientific/decisions/serialization.py` | Implemented locally (RFC 8259 compact JSON + SHA-256 pagination) | None | Local tests only |

## 2. Safety & Reliability Guarantees

- **Idempotency:** Scientific `run_id`, anomaly `event_id`, and decision `recommendation_id` are deterministic content/identity hashes; workflow transitions honor `idempotencyKey` and optimistic concurrency `expectedVersion`.
- **No silent fabrication:** `audit_artifact_ref` stays `null` until real upload verification succeeds.
- **No unsafe retries:** Operational mutations and CMMS calls are never automatically retried.
- **LLM isolation:** Groq/Gemini never run inside `scientific/`, never change priority/evidence, and fall back cleanly to deterministic summaries when keys are absent or grounding fails.
- **Zero fake customer data:** Empty unauthenticated/unpersisted UI views explicitly state no data / authentication required / insufficient evidence — never presenting empty queues as healthy assets.

## 3. External Requirements Before Pilot / Production

1. Install and pin `firebase`, `firebase-admin`, `@supabase/supabase-js` (optional — REST adapter already present), `vitest`, `@playwright/test`, `fastapi`, `uvicorn`.
2. Provision real `.env.local` / deployment secrets (never commit to Git).
3. Implement concrete Firestore `OperationalRepository` backing `lib/firebase/repository.ts` with Firestore security rules enforcing `tenantId` isolation.
4. Implement real distributed rate limiting before multi-instance deployment.
5. Validate against real calibrated customer transformer telemetry, maintenance history, and engineering sign-off (synthetic tests do not establish field performance).
