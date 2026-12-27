# GridPulse Stage 6 — Technical Readiness & Architecture Reference

> **Honest Status Notice:** GridPulse Stages 6.1–6.6 are **implemented and locally tested** using synthetic data and in-memory/mock test adapters only. Zero live cloud providers, zero customer deployments, zero field validation, and zero predictive accuracy claims exist.

---

## 1. System & Pipeline Architecture

- **Scientific Pipeline (Steps 1–8):** `RawTelemetryBatch` → Ingestion (`scientific/ingestion/`) → Validation (`scientific/validation/`) → Electrical Features & Loading (`scientific/features/`) → Thermal Modeling IEEE C57.91 / IEC 60076-7 (`scientific/thermal/`) → Phase Imbalance (`scientific/imbalance/`) → Anomaly Detection M1–M7 (`scientific/anomaly/`) → Decision Support Core + `TransformerRuleAdapter` (`scientific/decisions/`).
- **Determinism:** Strict UTC (`+00:00`) timestamps everywhere; zero wall-clock fallbacks inside `scientific/`; SHA-256 `run_id`, `config_digest`, `telemetry_digest`, `event_id`, and `recommendation_id`.
- **Evidence & Provenance Model:** Every output retains `MEASURED`, `CALCULATED`, `MODELED`, `INFERRED`, or `UNKNOWN` via conservative monotonicity (never upgrading evidence or quality).

## 2. API Contracts & Pagination Examples

### Public Liveness
- `GET /api/health` → `200 OK`
  `{"ok":true,"service":"gridpulse-web","status":"alive"}` (`Cache-Control: no-store`).

### Administrative Diagnostics
- `GET /api/status` → Requires verified `PLATFORM_ADMIN` actor (`401`/`403`/`503` otherwise).

### Dedicated Tenant-Scoped Asset Detail
- `GET /api/assets/[id]` → Requires verified actor + `asset:read` permission + strict `validateAssetId()` (`[A-Za-z0-9._-]+`, max 128 chars, no `..`). Returns uniform `404 NOT_FOUND` for nonexistent or cross-tenant IDs under the caller's tenant scope (avoids existence leaks). Used directly by `AssetDetailView` (no 100-item client-side search truncation).

### Paginated Tenant Endpoints
- `GET /api/assets?limit=50&cursor=<base64url>`
- `GET /api/recommendations?assetId=<id>&state=OPEN&limit=50&cursor=<base64url>`
- Validation rules (`lib/api/pagination.ts`):
  - `limit`: integer `1..100` (default `50`); rejects booleans, `"true"`/`"false"`, floats, `<= 0`, `> 100`, non-numeric strings with `400 VALIDATION_ERROR`.
  - `cursor`: strict canonical unpadded base64url (`/^[A-Za-z0-9_-]+$/`, no `=`, no whitespace, no newlines) encoding `{"v":1,"o":<0..1,000,000>}` with exact round-trip verification.
- **Known Limitation (M-04 — Offset Pagination):**
  - The current v1 cursor is an **encoded offset**, **NOT** opaque and **NOT** tamper-proof.
  - Concurrent insertions or deletions before `offset` can cause **duplicate or skipped records** across pages.
  - Tenant filtering and authorization always execute **before** pagination.
  - A future Stage 7 database-backed repository should adopt **deterministic keyset pagination** using a stable sort key and unique ID (with optional HMAC cursor integrity protection).
- Example response envelope:
```json
{
  "ok": true,
  "tenantId": "tenant-a",
  "total": 120,
  "assets": [],
  "pagination": {
    "limit": 50,
    "offset": 0,
    "returned": 50,
    "total": 120,
    "hasMore": true,
    "nextCursor": "eyJ2IjoxLCJvIjo1MH0"
  }
}
```

### Cookie-Authenticated Mutations & Proxy Requirements
- `POST /api/auth/session` (returns `503 AUTH_NOT_CONFIGURED` until Stage 7 provider selection)
- `DELETE /api/auth/session`
- `POST /api/recommendations/[id]/transition`
- `POST /api/recommendations/[id]/explain` (hardcoded `{ allowExternal: false }`)
- All require valid same-origin `Origin` header (and compatible `Sec-Fetch-Site`) when a session cookie is present.
- Trusted-proxy IP extraction is **disabled by default**. Enabling it requires both `GRIDPULSE_TRUST_PROXY_HEADERS=true` and an explicit canonical `GRIDPULSE_TRUST_PROXY_HOPS` value (`1..10`) matching the verified appending proxy chain, with direct origin access restricted. No cloud proxy has been configured or verified.

## 3. Operational Workflows (`lib/workflows/`)

Provider-neutral deterministic state machines returning immutable `OperationalAuditEvent` (`gridpulse.workflow.audit.v1`):
- **Asset Lifecycle:** `ONBOARDING → ACTIVE ↔ MAINTENANCE_HOLD → DECOMMISSIONED` (requires `asset:write` + reason for hold/decommission).
- **Telemetry Review:** `RECEIVED → VALIDATING → VALIDATED | QUARANTINED | REJECTED` (human notes required to promote `QUARANTINED → VALIDATED`).
- **Anomaly Review:** `NEW → ACKNOWLEDGED → UNDER_INVESTIGATION → CONFIRMED_BY_ENGINEER | FALSE_POSITIVE | DISMISSED` (`CONFIRMED_BY_ENGINEER` strictly requires `recommendation:resolve`, non-empty `evidenceRefs`, and non-empty `notes`).
- **Inspection Review:** `NOT_REQUESTED → REQUESTED → SCHEDULED → COMPLETED | CANCELLED` (`COMPLETED` requires `notes` + `evidenceRefs`).
- **Recommendation Lifecycle:** Existing hardened workflow in `services/alerts/workflow.ts` (OCC, idempotency, immutable scientific fields).

## 4. Python Scientific Service Bridge (`scientific/api/service.py`)

- Supports `anomaly_mode="m5_integrity_only"` (default, backward compatible) and explicit `anomaly_mode="configured_detectors"` (M1–M5, M7 subset validation; never claims full M1–M7 unless enabled — returns exact `enabled_detectors` list).
- Supports `include_records` strict boolean (default `true` for backward compatibility; `false` returns `SUMMARY_ONLY` payload ~42 KB raw / ~5.2 KB gzip!).
- **Deployment status:** Optional runtime dependencies (`fastapi`, `uvicorn`, `pydantic`) are documented in `scientific/requirements-api.txt` and are **NOT installed** in the base environment.

## 5. Reproducible Synthetic Performance Benchmarks

Run via: `python -u -m scientific.benchmarks.benchmark_pipeline`

Measured on Python `3.12.10` (Windows, single-threaded, synthetic 3-phase 500 kVA ONAN transformer, 13 channels, 5-min intervals, M1–M5 + M7(`max_pairwise_samples=500`) + Decision Support):

| `N` | Pipeline (ms) | Full JSON (raw / gz) | Compact JSON (raw / gz) | `SUMMARY_ONLY` (raw / gz) | RSS Peak (MB) |
|---:|---:|---:|---:|---:|---:|
| `100` | `134.34` | `2.41 MB` / `80.2 KB` | `194.7 KB` / `14.7 KB` | `44.6 KB` / `5.8 KB` | `25.82` |
| `500` | `479.51` | `12.21 MB` / `346.6 KB` | `798.3 KB` / `41.8 KB` | `42.0 KB` / `5.2 KB` | `44.59` |
| `1,000` | `1,295.54` | `24.40 MB` / `679.1 KB` | `1.56 MB` / `75.9 KB` | `42.0 KB` / `5.3 KB` | `84.68` |
| `2,880` | `4,074.78` | `70.61 MB` / `1.92 MB` | `4.41 MB` / `200.9 KB` | `42.0 KB` / `5.2 KB` | `171.00` |

> **Important:** These are single-transformer synthetic measurements. Linear extrapolation does **not** establish verified fleet production capacity.

## 6. Deferred Scientific Contract Analysis: `OverloadCycle.sensor_id`

- **Finding:** `OverloadCycle` in `scientific/contracts/results.py` currently omits `sensor_id` / provenance references, causing `M1` loading excursions to fail closed for independent corroboration.
- **Why deferred:** Adding `sensor_id` (or `source_measurement_refs`) alters `OverloadCycle.to_dict()`, downstream serialized snapshots, and potentially contract schema expectations. Per Stage 6 governance, it is **NOT** silently mutated. Recommended for explicit Founder approval in a versioned scientific contract update (alongside thermal `ONE_STEP_AHEAD_PRIOR_STATE` damping review).

## 7. Local Development & Testing Commands

- Python tests: `python -m unittest discover -s scientific/tests -p "test_*.py" -q`
- Python benchmark: `python -u -m scientific.benchmarks.benchmark_pipeline`
- TypeScript check: `npx tsc --noEmit --incremental false`
- Unit tests (Node built-in runner, zero extra packages): `node scripts/run-unit-tests.mjs`
- ESLint: `npm run lint`
- Production build: `npm run build`
- **Not installed / NOT run:** Vitest, Playwright, `fastapi`/`uvicorn`.

## 8. Deferred Infrastructure Integration Points (Stage 7)

All provider-specific work remains deferred pending Founder free-tier provider selection:
1. Final database provider & persistent `OperationalRepository` implementation.
2. Authentication provider replacing/implementing `verifyFirebaseIdTokenBoundary()` and `POST /api/auth/session`.
3. Tenant database security rules (Firestore rules / RLS).
4. Persistent file/blob storage for telemetry CSV/JSON & gzipped audit artifacts.
5. Distributed `RateLimiter` adapter replacing single-process `InMemoryRateLimiter`.
6. Async job queue & telemetry ingestion endpoints (`/api/telemetry/upload`, `/api/pipeline/run`).
7. Live deployment, monitoring, backup/restore drills, real customer onboarding, and field validation.
