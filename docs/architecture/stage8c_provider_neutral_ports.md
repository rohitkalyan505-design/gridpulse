# GridPulse — Stage 8C: Provider-Neutral Ports, Vendor Migration Map & `SCI-01` Decision

> **Status:** Active architectural contract. **No database, authentication, storage, queue, or AI provider has been selected or installed.**

## 1. Twelve Domain Port Contracts (`lib/ports/contracts.ts`)

1. `AuthenticationProvider` — bearer/credential verification + readiness check.
2. `SessionProvider` — short-lived session issue/verify with integer `iat`/`exp` and `jti`.
3. `SessionRevocationStore` — revocation lookup (`InMemorySessionRevocationStore` provided strictly for dev/tests).
4. `AssetRepository` — tenant-scoped asset CRUD contracts.
5. `TelemetryRepository` — immutable batch metadata (`rawSourceSha256`, `rowsAccepted`/`rowsRejected`, `evidence`).
6. `AnomalyRepository` — tenant/asset/run-scoped M1–M7 anomaly event summaries.
7. `RecommendationRepository` — query with `assetId`/`state`/`priority` + OCC transitions.
8. `ReportRepository` — `gridpulse.report.v1` lineage metadata (`IN_MEMORY_GENERATED` vs `DURABLE_VERIFIED`).
9. `FileStorageProvider` — create-only immutable writes with mandatory SHA-256 read-back verification.
10. `RateLimitStore` — distributed-capable rate-limit interface replacing single-process memory.
11. `AuditEventStore` — append-only tenant-scoped audit trail (`InMemoryAuditEventStore` for dev/tests).
12. `BackgroundJobQueue` — `CREATED`/`QUEUED`/`RUNNING`/`COMPLETED`/`FAILED`/`CANCELLED` lifecycle with idempotency keys and retry caps.

Every port exposes `ProviderMetadata` (`providerName`, `persistence: 'in_memory_development_only' | 'durable_persistent'`, `distributed: boolean`) so callers can never confuse ephemeral memory adapters with durable production storage.

## 2. Vendor-Path Migration Strategy (Zero Breaking Moves)

Existing modules are preserved intact to maintain 100% compatibility with Stages 5–7 tests:

| Existing Module | Current Role | Future Migration Path (After Gate A) |
|---|---|---|
| `lib/firebase/repository.ts` | Defines `OperationalRepository` + `InMemoryOperationalRepository` | Keep domain types exported; implement selected DB adapter behind `AssetRepository` / `RecommendationRepository` / `AuditEventStore`. |
| `lib/firebase/runtime-store.ts` | Returns ephemeral `InMemoryOperationalRepository` | Swap factory to return selected durable adapter when configured; fail closed if misconfigured in prod. |
| `lib/firebase/config.ts` | Checks Firebase env placeholders | Isolate inside `lib/adapters/<selected-auth>/` only if Firebase is chosen. |
| `lib/supabase/storage.ts` | Create-only REST upload + SHA-256 read-back | Wrap inside `FileStorageProvider` adapter if Supabase is chosen, or replace cleanly via the same port. |
| `services/ai/explanation.ts` | Deterministic template + locked Groq/Gemini drafts | Keep customer API locked to `allowExternal: false` until separate safety sign-off. |

## 3. Scientific Contract Review — `SCI-01`: `OverloadCycle.sensor_id`

**Observed in `scientific/contracts/results.py:244-270`:**
`OverloadCycle` records `cycle_id`, `start_time`, `end_time`, `duration_seconds`, `peak_loading_ratio_pu`, `peak_apparent_power_kva`, `severity`, `continuity_break_detected`, `quality`, and `evidence` — it does **not** include `sensor_id` or `source_measurement_refs`.

**Decision (Stage 8C):** **DO NOT mutate `OverloadCycle` silently in this stage.**
- **Why:**
  1. Adding a field changes `OverloadCycle.to_dict()` output and canonical JSON serialization, which can alter pinned run digests (`config_digest` / downstream snapshots) and serialized schemas.
  2. An overload cycle aggregates multiple RMS/power observations across multiple sensors/phases (a single `sensor_id: str` is scientifically misleading unless expressed as a tuple of provenance references such as `source_measurement_refs: Tuple[str, ...]`).
  3. Current fail-closed behavior (preventing `M1` loading excursions from asserting independent physical corroboration without genuine multi-sensor provenance) is **safe**.
- **Recommended future versioned change (requires explicit founder approval under Gate D):** Introduce optional `source_measurement_refs: Tuple[str, ...] = ()` in a versioned scientific schema bump (`pipeline_version` increment) with dedicated migration tests and re-pinned snapshots.

## 4. Scientific Documentation Review — `SCI-04`: `M7_DRIFT` `evaluated_samples`

Verified in `docs/architecture/scientific_engine.md:328`: the exact accounting behavior when duplicate UTC timestamps skip Theil–Sen/Mann–Kendall (`PARTIAL`, `drift_detected=False`) is already accurately documented. No duplication or code mutation required.
