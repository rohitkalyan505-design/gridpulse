# GridPulse — Stage 8E: Customer Onboarding & HTTP CSV Ingestion Guide

> **Persistence Notice:** Durable onboarding and telemetry storage remain **blocked pending Gate A (Stage 8D provider selection)**. `POST /api/telemetry/csv` validates requests and enforces security boundaries, delegates parsing to Python `scientific/ingestion/csv_adapter.py` when `SCIENTIFIC_SERVICE_URL` is configured, and explicitly returns `persistenceStatus: "NONE_DEVELOPMENT_ONLY"`.

## 1. Onboarding Sequence (Provider-Independent)
1. **Organization / Tenant Registration:** Assign immutable `tenantId`, authorized admin UID, retention policy, and timezone display preference (storage remains strictly UTC `+00:00`).
2. **Asset & Transformer Registration:** Capture unique `assetId` (`[A-Za-z0-9._-]+`, max 128 chars), display name, asset class, substation/feeder refs, and rated power (`kVA`) with explicit provenance (`ASSET_VERIFIED`, `FACTORY_TEST`, or `UNKNOWN`).
3. **Telemetry Source Onboarding:** Record meter/logger identity, nominal interval (`s`), CT/VT ratios, calibration date, and declared source UTC offset (`Z` or `±HH:MM`).
4. **CSV Column Mapping:** Declare explicit `CsvColumnMapping` (`asset_id_column`, `timestamp_column`, `measurement_columns`, `unit_map`). No header guessing or unit inference.
5. **Data-Quality Acceptance & Quarantine:** Review accepted vs rejected counts, logical `csv_row_number` / physical line issues, and `raw_source_sha256` before accepting a batch for downstream assessment.

## 2. HTTP CSV Contract (`POST /api/telemetry/csv`)
- **Auth & Safety:** CSRF same-origin check, pre-auth `60 req/min/client`, per-account `30 req/min`, `pipeline:run` RBAC, tenant scoping, `x-request-id` correlation ID, strict UTF-8.
- **Supported Transports & Size Ceilings (enforced while streaming):**
  - **Preferred — Raw `Content-Type: text/csv`:** max **`10 MiB`** (`10,485,760` raw UTF-8 bytes) with zero JSON escaping overhead (supports adversarial quotes, newlines, and control characters up to full 10 MiB). Supply metadata via headers: `x-gridpulse-asset-id`, `x-gridpulse-interval-seconds`, `x-gridpulse-mapping` (JSON `CsvColumnMapping`), optional `x-gridpulse-strict`, `x-gridpulse-strict-headers`.
  - **Backward-compatible — `Content-Type: application/json`:** max **`12 MiB`** JSON envelope (`12,582,912` bytes) and **`10 MiB`** raw CSV bytes. Because JSON escaping expands quotes/newlines/control chars (2×–6×), quote/newline-heavy CSVs should migrate to raw `text/csv` transport.
- **Schema Alignment with `CsvColumnMapping` & `CsvIngestionConfig`:**
  - `assetId` (string, validated via `validateAssetId`)
  - `nominal_interval_seconds` (strictly positive finite number)
  - `csvContent` (non-empty UTF-8 CSV string)
  - `mapping.asset_id_column` / `mapping.timestamp_column` (non-empty CSV column names)
  - `mapping.measurement_columns`: `{ "<csv_col>": "<canonical_channel_tag>" }`
  - `mapping.unit_map`: `{ "<csv_col>": "<case_sensitive_unit_for_tag>" }` (keyed by **CSV column name**, matching `CsvColumnMapping` verbatim; per-measurement-type unit check with `Object.hasOwn()` rejecting cross-dimension or inherited keys)
  - Optional: `mapping.source_utc_offset` (`Z` or `±HH:MM`), `strict` (boolean), `strict_headers` (boolean)
- **Python Bridge Forwarding:** Forwards to `POST /v1/ingestion/csv` on `scientific/api/service.py` (reuses `parse_csv_telemetry()` directly — zero duplicate CSV parser).
- **Unconfigured Bridge Behavior:** Returns `503 SCIENTIFIC_BRIDGE_NOT_CONFIGURED` with `{ ok: false, persistenceStatus: "NONE_DEVELOPMENT_ONLY", validation: { assetId, rawSourceSha256, byteLength } }` — never fabricates parsing or persistence.
- **Outcome Classification:** Clearly distinguish `ACCEPTED`, `REJECTED`, `PARTIALLY_ACCEPTED`, and `REQUIRES_ENGINEERING_REVIEW`.
- **Canonical Case-Sensitive Units:** Matches `scientific/validation/rules.py` (`V`/`kV`, `A`/`mA`/`kA`, `W`/`kW`/`MW`, `VAR`/`kVAR`/`MVAR`, `VA`/`kVA`/`MVA`, `ratio`/`pu`/`percent`/`%`, `Hz`, `degC`/`C`/`°C`).
- **Evidence Boundary:** Uploaded records carry `MEASURED` only when source provenance verifies calibrated measurement; otherwise `UNKNOWN`. Zero synthetic telemetry is ever substituted.
