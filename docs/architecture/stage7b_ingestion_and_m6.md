# GridPulse Stage 7B — Strict CSV Telemetry Ingestion & M6 Bridge Parity

> **Honest Scope Notice:** CSV compatibility is an offline, dependency-free **ingestion capability only**. It does **not** establish connectivity to any live meter, SCADA, AMI, or utility system, and does **not** replace Stage 7 infrastructure/provider selection.

---

## 1. CSV Telemetry Ingestion Adapter (`scientific/ingestion/csv_adapter.py`)

Uses Python 3.12 standard library only (`csv`, `io`, `datetime`, `hashlib`, `math`, `re`).

### Public API (exported via `scientific.ingestion`)
- `CsvColumnMapping` — explicit caller-supplied column names (`asset_id_column`, `timestamp_column`, `measurement_columns`, `unit_map`, optional `sensor_id_columns`, `status_flag_columns`, `default_sensor_ids`, `source_utc_offset`).
- `CsvIngestionConfig` — explicit limits & strictness (`nominal_interval_seconds`, `strict=False`, `strict_headers=True`, `max_input_bytes=10 MiB`, `max_rows=50,000`, `max_field_bytes=4,096`, `expected_asset_id`, `delimiter=","`, `encoding="utf-8"`).
- `CsvIngestionResult` — `batch` (`RawTelemetryBatch(source_format="CSV")`), structured `issues`, `raw_source_sha256`, `rows_processed`, `rows_accepted`, `rows_rejected`, `unmapped_headers`.
- `parse_csv_telemetry(raw_csv, mapping, config) -> CsvIngestionResult`.

### Exact Policy
- **Column & Unit Mapping:** Never inferred from arbitrary headers or magnitudes. Every `measurement_columns` tag is validated against `CHANNEL_TAG_ALIASES`, and every `unit_map` entry is validated case-sensitively against `ALLOWED_UNITS_BY_TYPE` (e.g., `V`/`kV`, `A`/`mA`/`kA`, `W`/`kW`/`MW`, `VAR`/`kVAR`/`MVAR`, `VA`/`kVA`/`MVA`, `ratio`/`pu`/`percent`/`%`, `Hz`, `degC`/`C`/`°C`).
- **Timestamps:** Strict UTC (`Z` / `+00:00`) by default. Naive or non-UTC timestamps are rejected unless `source_utc_offset` (e.g. `"+05:30"`) is explicitly declared by the caller — host local timezone is **never** consulted. Mismatched offsets are rejected.
- **Numerics:** Empty cells map to `None` (missing observation). Boolean strings (`true`/`false`), `NaN`, `Inf`, `-Inf`, overflowing floats (e.g., `1e500`), and non-numeric strings are rejected (`ERR_INVALID_NUMERIC`).
- **Encoding & Input Byte Limits:**
  - `max_input_bytes` (default `10 * 1024 * 1024` **bytes**) is strictly enforced on encoded byte size (never character length alone).
  - For `bytes` input, `len(raw_bytes) > max_input_bytes` is checked before decoding; invalid bytes fail with `ERR_CSV_ENCODING`.
  - For `str` input, `_encode_str_bounded_strict()` encodes incrementally in bounded chunks (`<= 16,384` chars per chunk) with `errors="strict"`, aborting with `ERR_CSV_BYTE_LIMIT_EXCEEDED` before allocating an unbounded encoded buffer, and converting lone surrogates / `UnicodeEncodeError` cleanly into `ERR_CSV_ENCODING` (never leaking raw `UnicodeEncodeError`).
  - For UTF-8 encodings (`codecs.lookup(encoding).name == "utf-8"`), at most **one** leading UTF-8 BOM (`\ufeff`) is stripped after strict decode while `raw_source_sha256` continues to hash the original raw bytes.
- **CSV Field-Size Limits & Concurrency Safety:**
  - `max_field_bytes` (default `4,096` **bytes**) is measured in strictly encoded **bytes** per field.
  - Python's process-wide `csv.field_size_limit()` is measured in **Unicode characters** (default `131,072` chars) and is **never mutated** by `csv_adapter` (zero race conditions under concurrent calls).
  - `SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT = 131_072` characters is explicitly enforced: constructing `CsvIngestionConfig` with `max_field_bytes > 131_072` raises `ValueError`, and `parse_csv_telemetry()` also raises `ValueError` if an external caller lowered the active `csv.field_size_limit()` below `config.max_field_bytes`.
  - Header or data fields rejected by `csv.reader` with `"field larger than field limit"` are deterministically classified as `ERR_CSV_FIELD_TOO_LARGE` (not `ERR_MALFORMED_CSV`).
- **Error Isolation & Record Numbering:**
  - `strict=False` preserves valid sibling rows and records structured `ProcessingIssue` diagnostics; `strict=True` raises `TelemetryValidationError` on the first violation.
  - `metadata["csv_row_number"]` is the backward-compatible 1-indexed **logical CSV record number** (header record = `1`, first data record = `2`).
  - `metadata["csv_physical_line"]` records the 1-indexed physical starting line in the decoded CSV text (`reader.line_num + 1` before reading the record). Diagnostic messages include both record number and physical line span (e.g., `record 4 (line 5)` or `lines 2-3`).
- **Headers:**
  - Empty or whitespace-only header cells (including trailing blank headers) are always rejected with `ERR_EMPTY_CSV_HEADER` regardless of `strict_headers`.
  - Duplicate headers fail with `ERR_DUPLICATE_CSV_HEADERS`.
  - Unknown **non-empty** headers fail with `ERR_UNMAPPED_CSV_HEADERS` when `strict_headers=True` (default), or are recorded in `unmapped_headers` and ignored when `strict_headers=False`.
- **Asset Identity:** Enforces a single consistent `asset_id` per batch (`ERR_ASSET_ID_MISMATCH` on mixed-asset rows). `_is_valid_asset_id()` rejects empty/whitespace-only values, leading/trailing whitespace, NUL, CR/LF, all Unicode control characters (`Cc`), and Unicode line/paragraph separators (`Zl`, `Zp`) with `ERR_INVALID_ASSET_ID`.

### Provenance & Digest Semantics
- `CsvIngestionResult.raw_source_sha256` captures exact byte-for-byte identity of the raw CSV input.
- Inside `run_scientific_pipeline()`, `_compute_canonical_digest()` hashes the entire `RawTelemetryBatch` including `source_format` (`"CSV"` vs `"JSON"`) and record metadata (`csv_row_number`, `source_sha256`).
- Therefore, equivalent normalized CSV and JSON records produce **identical calculated electrical values**, while **intentionally preserving distinct `telemetry_digest` and `run_id` values** so source-format provenance is never hidden. Existing historical digest algorithms and run IDs are untouched.

---

## 2. M6 Baseline Service Bridge Parity (`scientific/api/service.py`)

`ScientificServiceHandler` now supports full **M1–M7** configuration parity via `anomaly_mode="configured_detectors"`:
- `enable_m6_baseline`: strict JSON boolean.
- `m6_config`: `BaselineDetectorConfig` (`feature_thresholds_mad_z`, `min_baseline_samples`, `min_consecutive_samples`, optional `mad_floor_by_feature`).
- `anomaly_baseline_spec`: top-level `AnomalyBaselineSpec` with `FeatureBaselineStats` map (`feature_name`, `unit`, `median`, `mad`, `sample_count`, `evidence` ≠ `UNKNOWN`, optional `iqr`/`min_value`/`max_value`, strict UTC windows, `source_class`).

### Valid Request Example
```json
{
  "execution_timestamp": "2026-07-01T12:00:00Z",
  "telemetry": { "asset_id": "TX-1", "nominal_interval_seconds": 300.0, "records": [] },
  "enable_anomaly_detection": true,
  "anomaly_mode": "configured_detectors",
  "anomaly_config": {
    "enable_m6_baseline": true,
    "m6_config": {
      "feature_thresholds_mad_z": { "v_a_rms": 3.5 },
      "min_baseline_samples": 10
    }
  },
  "anomaly_baseline_spec": {
    "baseline_id": "base-01",
    "asset_id": "TX-1",
    "baseline_window_start": "2026-06-01T00:00:00Z",
    "baseline_window_end": "2026-06-30T23:55:00Z",
    "source_class": "ASSET_VERIFIED",
    "is_verified": true,
    "feature_stats": {
      "v_a_rms": {
        "feature_name": "v_a_rms",
        "unit": "V",
        "median": 220.0,
        "mad": 1.0,
        "sample_count": 100,
        "evidence": "INFERRED"
      }
    }
  }
}
```

### Contradictory / Invalid Requests (all return `400 VALIDATION_ERROR`)
- `enable_m6_baseline=true` without `m6_config` or without `anomaly_baseline_spec`.
- `anomaly_baseline_spec` or `m6_config` supplied when `enable_m6_baseline=false`, `enable_anomaly_detection=false`, or `anomaly_mode="m5_integrity_only"`.
- Empty `feature_stats`, mismatched `asset_id` vs `asset_spec`/`telemetry`, boolean numeric values, `NaN`/`Infinity`, `evidence="UNKNOWN"`, or unknown fields.
- `anomaly_baseline_spec.model_metadata` that is `null`, non-object, contains non-finite floats (`NaN`, `Infinity`, `-Infinity`) at any nesting depth, unsupported types (e.g., `object`, `datetime`, `tuple`), non-string dictionary keys, empty/untrimmed top-level keys, excessive nesting (`> 64`), or circular references.
  - Note: Validation runs recursively in `scientific/api/service.py` (`_parse_strict_model_metadata()`) **before** constructing `AnomalyBaselineSpec` and **without** calling `_to_json_compatible()`, preserving historical tagged-number serialization (`{"$number": "NaN"}`) for scientific result serialization.

---

## 3. Limitations & Explicitly Unsupported Behavior
- No HTTP file-upload endpoint (deferred to Stage 7 storage/auth selection).
- No automatic local timezone conversion, header guessing, or unit inference.
- No live SCADA, AMI, Modbus, or utility protocol connectivity.
- `csv_adapter` enforces a fixed `SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT = 131,072` chars per field without mutating global `csv.field_size_limit()`.
- Oversized `str` inputs aborted early by bounded incremental encoding report `raw_source_sha256` as the empty-byte SHA-256 rather than hashing the full unbounded string.
- Strict recursive rejection of non-finite floats in `model_metadata` is enforced at the `ScientificServiceHandler` boundary; direct Python construction of `AnomalyBaselineSpec` retains existing `_to_json_compatible()` contract behavior.
- `OverloadCycle.sensor_id`, thermal equation changes, and `fastapi`/`uvicorn` runtime installation remain unchanged/deferred.
