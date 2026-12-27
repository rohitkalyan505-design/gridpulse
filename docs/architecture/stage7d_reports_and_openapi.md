# GridPulse — Stage 7D: Deterministic Reports, Exports & OpenAPI

> **Notice:** Report generation and exports are **provider-independent and in-memory only**. No database persistence, Firebase Auth, Firestore, Supabase storage, or PDF rendering is configured or claimed.

## 1. Python Reporting Module (`scientific/reports/`)
- **`contracts.py`** (`gridpulse.report.v1`):
  - Report types: `TRANSFORMER_OPERATIONAL_ASSESSMENT`, `TELEMETRY_DATA_QUALITY`, `ANOMALY_ASSESSMENT`, `OPERATIONAL_DECISION_SUPPORT`, `SCIENTIFIC_PIPELINE_EXECUTION`.
  - Storage status: strictly `IN_MEMORY_GENERATED` (no fabricated DB IDs or durable artifact URLs).
  - Completeness status: `COMPLETE`, `PARTIAL_UPSTREAM`, `INCOMPLETE_LIMIT_EXCEEDED`.
  - Configurable safety ceilings: `ReportExportLimits` (`max_json_bytes=50 MiB`, `max_csv_rows=100,000`, `max_html_bytes=10 MiB`, `max_html_records_preview=500`, `max_critical_events_inline=10,000`, `max_critical_issues_inline=10,000`). Critical issues and critical anomaly events are **never** silently truncated; exceeding a ceiling raises `ReportLimitExceededError`.
  - Strict UTC `generation_timestamp` (no wall-clock fallback), preserved evidence classifications (`MEASURED`, `CALCULATED`, `MODELED`, `INFERRED`, `UNKNOWN`), `requires_human_review=True`, `unsupported_exports=("PDF",)`.
- **`engine.py`**: Pure deterministic `generate_report()` transforming `ScientificPipelineResult` with zero LLM, network, DB, or filesystem I/O. Every anomaly event and recommendation emits a `ReportSourceRef` pointing to its real upstream ID and digests.
- **`exporters.py`**:
  - **JSON (`export_report_json`)**: Strict RFC 8259 (`sort_keys=True`, `allow_nan=False`), tagged `{"$number": ...}` for non-finite floats via `_to_json_compatible()`.
  - **CSV (`export_report_csv`)**: Sections `records`, `anomalies`, `recommendations`, `issues`; RFC 4180 quoting; explicit unit/quality/evidence columns; `sanitize_csv_cell()` neutralizes leading `=`, `+`, `-`, `@`, `\t`, `\r` (and space-prefixed triggers) while preserving finite numeric negatives.
  - **HTML (`export_report_html`)**: Self-contained semantic HTML5 with `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';`, full `html.escape(..., quote=True)` escaping, accessibility landmarks/captions/scopes, zero external assets/CDNs.
  - **PDF**: Explicitly **NOT implemented** (deferred future work).

## 2. OpenAPI 3.1 Specification (`docs/api/openapi.json`)
Documents all 9 implemented Next.js App Router API routes (11 HTTP operations):
- `GET /api/health` (public)
- `GET /api/status` (`PLATFORM_ADMIN`, `tenant:manage`, 120 pre-auth / 30 account req/min)
- `GET /api/auth/session` (60 req/min/client)
- `POST /api/auth/session` (CSRF, always `503 AUTH_NOT_CONFIGURED`)
- `DELETE /api/auth/session` (CSRF, clears cookie)
- `GET /api/assets` (`asset:read`, tenant-scoped, cursor pagination)
- `GET /api/assets/{id}` (`asset:read`, uniform 404 anti-enumeration)
- `GET /api/recommendations` (`recommendation:read`, filters + cursor pagination)
- `GET /api/recommendations/{id}` (`recommendation:read`, transition history)
- `POST /api/recommendations/{id}/explain` (CSRF, `ai:explain`, hardcoded `allowExternal=false`)
- `POST /api/recommendations/{id}/transition` (CSRF, idempotency, malformed JSON `400`)

Automated parity verification in `scientific/tests/test_reports.py::test_openapi_spec_matches_actual_nextjs_api_routes` asserts exact path and HTTP method equality between `app/api/**/route.ts` and `docs/api/openapi.json`. The optional Python FastAPI bridge (`scientific/api/service.py`) is documented separately under `x-python-scientific-bridge` because `fastapi`/`uvicorn` are not installed in the default runtime.

## 3. Frontend Integration (`components/domain/reports-view.tsx` + `lib/reports/export.ts`)
- Remains strictly behind `getServerPageSession()` on `/reports`.
- Displays a deterministic **SYNTHETIC PREVIEW** fixture clearly labeled in-memory only, with real working client-side **JSON**, formula-safe **CSV**, and XSS-escaped CSP-hardened **HTML** downloads.
- Explicitly discloses missing persistent audit storage and that PDF export is unavailable.
