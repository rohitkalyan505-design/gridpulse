# GridPulse — Provider-Independent Product & Operations Guide

> **Honest Scope Notice:** GridPulse is an engineering **decision-support software foundation**, **not** a production-deployed utility platform. All scientific verification to date uses **synthetic datasets only**. No real utility telemetry, customer deployments, or field-validation results exist. Database, authentication, and persistent file-storage provider selections remain intentionally paused pending founder evaluation.

---

## 1. Product Overview

**GridPulse** builds the **Distribution Asset Intelligence Layer (DAIL)** — starting with distribution transformers — across three strictly separated architectural tiers:

1. **Layer 1 — Deterministic Scientific Engine (`scientific/`):** Pure Python, zero network/DB/LLM dependencies, zero wall-clock fallbacks. Executes telemetry validation, electrical feature extraction, transformer loading, phase imbalance, thermal/aging modeling, M1–M7 anomaly screening, and Step 8 decision-support rules.
2. **Layer 2 — Operational Backend & APIs (`lib/`, `app/api/`, `scientific/api/`):** Provider-neutral RBAC, tenant isolation, HMAC session verification boundary, CSRF protection, bounded pre-auth/per-account rate limiting, cursor pagination, append-only workflow transitions, and locked deterministic explanations (`allowExternal: false`).
3. **Layer 3 — Customer-Facing Web Workspace (`app/`, `components/`):** Responsive Next.js App Router UI using reusable, accessible primitives with explicit evidence labels, synthetic banners, and fail-closed authentication gates.

---

## 2. Intended Users & Product Boundaries

| Role | Intended Responsibility |
|---|---|
| `ENGINEER` | Reviews transformer evidence, quality flags, M1–M7 anomalies, and recommendations; records transition rationales. |
| `TENANT_ADMIN` | Manages authorized users/policies within a single server-verified tenant scope. |
| `READ_ONLY` | Inspects authorized assets, recommendations, and reports without mutation authority. |
| `PLATFORM_ADMIN` | Accesses `/admin` integration and runtime-boundary diagnostics only. |

**Strict safety boundaries (never performed by GridPulse):**
- No autonomous electrical switching, breaker control, or protection settings changes.
- No LLM-performed electrical engineering calculations.
- No `0–100` unvalidated health scores, failure probabilities, or remaining-useful-life claims.
- No automatic closure of recommendations without documented human review.

---

## 3. Capability Status Classification

| Capability | Status | Notes |
|---|---|---|
| Deterministic Steps 1–6 electrical/thermal/imbalance engine | **Implemented** | Pure Python; 440+ unit tests; synthetic verification only |
| M1–M7 anomaly detectors & `ScientificPipelineRunner` | **Implemented** | Caller-configured thresholds; zero ML training |
| Step 8 decision support (`J1`–`J5`, `TransformerRuleAdapter`) | **Implemented** | Fails closed without explicit `DecisionPolicyConfig` |
| Offline CSV telemetry adapter (`scientific/ingestion/csv_adapter.py`) | **Implemented** | Stdlib Python only; **no HTTP upload endpoint** |
| Deterministic report engine (`gridpulse.report.v1`) JSON/CSV/HTML | **Implemented** | In-memory only; formula-safe CSV; CSP-hardened HTML |
| OpenAPI 3.1 spec (`docs/api/openapi.json`) | **Implemented** | Verified 1:1 with the 9 implemented Next.js API routes |
| `/reports` synthetic preview export UI | **Demonstration-only** | Clearly labeled `SYNTHETIC`; client-side in-memory download |
| In-memory operational repository (`lib/firebase/runtime-store.ts`) | **Demonstration-only** | Ephemeral test/local boundary; non-persistent |
| Persistent database, live Auth provider, durable blob storage | **Provider-dependent** | Deferred pending founder free-tier evaluation |
| Live SCADA / AMI / Modbus / meter telemetry ingestion | **Provider-dependent** | No live connectors configured |
| PDF report export | **Planned (unsupported)** | Explicitly declared in `unsupported_exports` |
| Field calibration & real-world predictive accuracy | **Field-validation-dependent** | Zero customer deployments to date |

---

## 4. Asset Intelligence Workflow (`/assets` & `/assets/[id]`)

- **Discovery (`/assets`):** Lists server-authorized tenant assets via `GET /api/assets` with cursor pagination (`limit` up to 50), client-side sorting/filtering, and explicit freshness descriptors (`NO_DATA`, `INSUFFICIENT_EVIDENCE`, `PENDING`, `FAILED`, `STALE`, `SUCCEEDED`).
- **Detail (`/assets/[id]`):** Displays validated asset ID, nameplate parameters, provenance slots (`ratedPowerKva`, `substationId`, `feederId`, `latestRunId`), evidence-separated engineering panels (`MEASURED`, `CALCULATED`, `MODELED`, `INFERRED`), and linked recommendations filtered via `GET /api/recommendations?assetId=...`.
- **Honesty invariant:** Unpopulated backend values always display `UNKNOWN`, `UNAVAILABLE`, or `—`. Never infer that an unmonitored asset is healthy.

---

## 5. Telemetry & Offline CSV Data Intake Guide

The offline Python adapter (`scientific/ingestion/csv_adapter.py`) normalizes CSV data into `RawTelemetryBatch(source_format="CSV")`:

- **Explicit mapping required (`CsvColumnMapping`):** `asset_id_column`, `timestamp_column`, `measurement_columns`, and `unit_map`. Headers and units are **never** guessed from names or magnitudes.
- **Case-sensitive canonical units (`ALLOWED_UNITS_BY_TYPE`):**
  - Voltage: `V`, `kV`
  - Current: `A`, `mA`, `kA`
  - Active Power: `W`, `kW`, `MW`
  - Reactive Power: `VAR`, `kVAR`, `MVAR`
  - Apparent Power: `VA`, `kVA`, `MVA`
  - Power Factor: `ratio`, `pu`, `percent`, `%`
  - Frequency: `Hz`
  - Ambient Temperature: `degC`, `C`, `°C`
- **Timestamps:** Strict UTC (`Z` or `+00:00`) by default. Naive or offset timestamps are rejected unless `source_utc_offset` (e.g., `"+05:30"`) is explicitly declared. Host local timezone is never consulted.
- **Resource & parsing limits (`CsvIngestionConfig`):**
  - `max_input_bytes`: `10 MiB` (encoded bytes, bounded incremental encoding)
  - `max_rows`: `50,000`
  - `max_field_bytes`: `4,096` bytes (fixed parser char ceiling `131,072`, never mutates global `csv.field_size_limit`)
  - Blank/duplicate headers rejected; unknown non-empty headers rejected when `strict_headers=True`.
- **Row-level error isolation:** `strict=False` preserves valid sibling rows while recording `ProcessingIssue` entries tagged with both logical `csv_row_number` (header = 1) and physical `csv_physical_line`.
- **No persistence or upload endpoint:** CSV ingestion produces an in-memory `CsvIngestionResult` with `raw_source_sha256`. It does **not** upload via HTTP or persist historical time-series.

---

## 6. Data-Quality Interpretation Guide

| Quality Flag | Meaning | Operational Interpretation |
|---|---|---|
| `GOOD` | Passed validation rules, unit checks, and timestamp checks. | Eligible for downstream calculations (still check calibration/completeness). |
| `SUSPECT` | Potential anomaly, gap, or boundary warning flagged upstream. | Limits escalation; often triggers `INCREASED_MONITORING` or verification. |
| `BAD` / invalid | Rejected numeric (`NaN`/`Inf`/bool/non-numeric), unit mismatch, or timestamp error. | Excluded from valid calculations; investigate via `DATA_QUALITY_INVESTIGATION`. |
| `MISSING` / empty | Cell omitted or observation absent in UTC window. | Reported explicitly; never silently interpolated into `MEASURED` values. |

---

## 7. Anomaly Investigation Guide (M1–M7)

| Detector ID | Family | Evidence | Key Caveat |
|---|---|---|---|
| `M1_EXCURSION` | Threshold Excursions | `CALCULATED` | `SKIPPED`/`PARTIAL` ≠ no excursion. |
| `M2_RATE_OF_CHANGE` | Rate of Change | `CALCULATED` | Requires consecutive unique UTC samples. |
| `M3_CONSISTENCY` | Cross-Channel Consistency | `CALCULATED` | Check CT/VT ratios & unmetered harmonics. |
| `M4_THERMAL_RESIDUAL` | Thermal Residual | `MODELED` | Requires verified thermal parameters; keeps `MEASURED` vs `MODELED` separate. |
| `M5_TELEMETRY_INTEGRITY` | Telemetry Integrity | `INFERRED` | Confirm records were actually ingested before treating 0 events as clean. |
| `M6_BASELINE_MAD` | Statistical Baseline (MAD) | `INFERRED` | Missing baseline = **unevaluated**, never a healthy baseline. |
| `M7_DRIFT` | Trend & Drift Screening | `INFERRED` | Duplicate UTC timestamps skip Theil–Sen/Mann–Kendall (`PARTIAL`, `drift_detected=False`). |

---

## 8. Operational Decision-Support Guide (`/alerts`)

- **Priority bands (`J1`):** `INFO`, `LOW`, `MEDIUM`, `HIGH`, `URGENT` (categorical only; never a `0–100` score).
- **Explicit policy (`J3`):** Missing `DecisionPolicyConfig` fails closed.
- **Action classes (`J4`):** `DATA_QUALITY_INVESTIGATION`, `MEASUREMENT_VERIFICATION`, `INCREASED_MONITORING`, `ENGINEERING_REVIEW`, `SITE_INSPECTION_RECOMMENDED`, `MAINTENANCE_REVIEW` (requires corroboration + `allow_maintenance_review=True` + context), `INSUFFICIENT_EVIDENCE`.
- **Workflow states:** `OPEN` → `ACKNOWLEDGED` → `UNDER_REVIEW` → `ACTION_PLANNED` → `RESOLVED` / `DISMISSED`. Scientific fields remain immutable; `ACTION_PLANNED`, `RESOLVED`, and `DISMISSED` require a documented note (min 5 characters).

---

## 9. Evidence Classification Guide

- **`MEASURED`** — Direct sensor reading with recorded unit and UTC timestamp.
- **`CALCULATED`** — Deterministic math from validated inputs and nameplate ratings.
- **`MODELED`** — Output of explicit thermal/physics differential equations.
- **`INFERRED`** — Statistical/rule-based screening outputs (M1–M7).
- **`UNKNOWN`** — Missing input, unverified parameter, or unevaluated check.

Conservative aggregation never upgrades evidence (e.g., combining `MEASURED` and `MODELED` cannot be labeled `MEASURED`).

---

## 10. Report Generation & Export Guide (`/reports`)

- **Schema:** `gridpulse.report.v1` (`scientific/reports/` + `lib/reports/export.ts`).
- **Formats:**
  - **JSON:** Strict RFC 8259 (`allow_nan=False`, tagged `{"$number": ...}` when needed, sorted keys).
  - **CSV:** RFC 4180 with formula-injection neutralization (`sanitize_csv_cell` / `sanitizeCsvCell`).
  - **HTML:** Self-contained semantic HTML5 with CSP (`default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';`) and full HTML escaping.
  - **PDF:** Explicitly **NOT supported** (deferred).
- **Storage status:** Strictly `IN_MEMORY_GENERATED`. `audit_artifact_ref` stays `null` until persistent storage with SHA-256 read-back verification is integrated.

---

## 11. Known Limitations & Unsupported Capabilities

- No live database, auth provider, or durable blob storage configured.
- No HTTP file-upload endpoint for CSV telemetry.
- No live SCADA/AMI/Modbus/CMMS connectors or alerting notifications.
- No PDF export renderer.
- External LLM explanation endpoints are locked off (`allowExternal: false`).
- `app/login/page.tsx` displays local-unconfigured instructions; authenticated pages fail closed until a real session provider is configured.
- `fastapi` / `uvicorn` are optional and absent from the default environment.

---

## 12. Synthetic-Data & Demonstration-Data Policy

- Every synthetic dataset, scenario, preview report, and fixture **must** carry an explicit `SYNTHETIC` label (`isSynthetic: true` / `SyntheticBadge`).
- Synthetic verification proves determinism, contract validation, safety gates, and formula-injection/XSS defenses — it **never** proves real-world accuracy, equipment calibration, failure prediction, or utility cost savings.
- Zero fabricated customer names, transformer fleets, or field incidents are allowed anywhere in code, UI, or documentation.

---

## 13. Future Field-Pilot Readiness Checklist

- [ ] Founder selects and funds/approves database, authentication, and durable storage providers.
- [ ] Live authentication replaces local unconfigured mode; RBAC & tenant isolation verified end-to-end.
- [ ] Authenticated Playwright browser tests executed across all interactive routes (`DataTable`, `FormField`, `AlertsView`, `ReportsView`).
- [ ] Real utility transformer nameplate specs & factory-test thermal parameters collected (`ASSET_VERIFIED` / `FACTORY_TEST`).
- [ ] Meter/CT/VT calibration records and UTC clock synchronization audited before first ingestion.
- [ ] Explicit customer-approved `DecisionPolicyConfig` signed off by a qualified distribution engineer.
- [ ] Shadow-mode field pilot completed with human-reviewed evaluation against actual inspection outcomes.
- [ ] Legal/operational disclaimer confirming advisory-only scope reviewed prior to external pilot use.
