# GridPulse — Stage 7C: Deterministic Synthetic Scenario Suite & Scientific Performance Profiling

> **MANDATORY NOTICE: SYNTHETIC VALIDATION IS NOT FIELD VALIDATION.**
> All telemetry, asset specifications, thermal fixtures, anomaly baselines, decision policies, and benchmark measurements in Stage 7C are strictly **synthetic**. Nothing in this document claims real-world transformer fault prediction accuracy, verified asset health scores, reduced outages or maintenance costs, customer ROI, field-tested performance, or production capacity.

---

## 1. Synthetic Scenario Architecture (`scientific/scenarios/`)

Zero external dependencies; pure Python standard library.

- `scientific/scenarios/contracts.py` — immutable contracts: `ScenarioCategory`, `BehaviorClassification` (`DETERMINISTIC` vs `CONFIG_CONDITIONAL`), `ScenarioExpectation`, `ScenarioCheckResult`, `SyntheticScenario`, `ScenarioRunOutcome` (`schema_version = "gridpulse.scenario.v1"`, `is_synthetic = True` enforced).
- `scientific/scenarios/generators.py` — pure deterministic generators using explicit UTC timestamps (`DEFAULT_START_TS = 2026-07-01T00:00:00Z`, `DEFAULT_EXECUTION_TS = 2026-07-15T00:00:00Z`), explicit SI units, explicit sensor IDs, and explicit `random.Random(seed)` only when jitter is requested. Never consults wall-clock time or global random state.
  - Synthetic thermal fixtures created via `make_synthetic_thermal_config()` set `reference_document="SYNTHETIC_STAGE7C_FIXTURE_NOT_REAL_FAT"` so they are never disguised as real factory test data.
- `scientific/scenarios/catalog.py` — **41** registered scenarios across all **7** required categories with unique stable IDs.
- `scientific/scenarios/runner.py` — machine-checkable evaluator and CLI (`evaluate_scenario`, `run_scenarios`, `format_summary_text`, `outcomes_to_json`). Returns exit code `0` iff all expectations pass; returns non-zero (`1` on failed check / exception, `2` on unknown scenario ID). Never writes files unless `--output` is explicitly specified.

### Scenario Execution Commands
```powershell
python -m scientific.scenarios.runner
python -m scientific.scenarios.runner --scenario SC-NORM-01
python -m scientific.scenarios.runner --json
python -m scientific.scenarios.runner --json --output C:\path\to\scenarios.json
```

---

## 2. Scenario Catalogue & Strengthened Assertions (Stage 7C.8)

| Category | Count | IDs | Coverage & Domain Assertions |
| :--- | :---: | :--- | :--- |
| `NORMAL_OPERATION` | 4 | `SC-NORM-01` – `04` | Stable balanced load, seeded diurnal variation, mild asymmetric load, 900s interval (all with CSV round-trip checks; `SC-NORM-01`/`04` withhold modeled top-oil after flatline tags `SUSPECT`). |
| `LOADING_AND_OVERLOAD` | 5 | `SC-LOAD-01` – `05` | Ramp below 1.0 pu; `SC-LOAD-02`/`04` initialize thermal state (`oil` + `hs` at `t0`) and assert `loading == COMPLETED`, `has_critical_issues == False`, `min_overload_cycles >= 1`, `min_non_quarantined_thermal >= 1`; `SC-LOAD-05` asserts `loading == FAILED_CLOSED` and all `loading_ratio_pu` missing/uncomputed. |
| `PHASE_IMBALANCE` | 4 | `SC-IMB-01` – `04` | `SC-IMB-01` asserts `cmur_valid_count == 10` and `max <= 0.0%`; `SC-IMB-02` asserts `cmur_valid_count == 10`, strictly increasing, and `WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT`; `SC-IMB-03` asserts `cmur_valid_count == 12`, `min >= 20.0%`, and `WARN_CURRENT_UNBALANCE_EXCEEDS_LIMIT`; `SC-IMB-04` asserts `cmur_valid_count == 0`, `ERR_INCOMPLETE_THREE_PHASE_TELEMETRY`, and `loading == FAILED_CLOSED`. |
| `THERMAL_BEHAVIOR` | 6 | `SC-THM-01` – `06` | Modeled progression, elevated measured oil, measured/modeled disagreement (M4), `SC-THM-04` asserts `thermal_available == False`, `thermal == SKIPPED_MISSING_CONFIG`, `INFO_STAGE_SKIPPED`, missing asset spec, out-of-range `999 C` ambient (`ERR_SANITY_LIMIT_EXCEEDED`). |
| `TELEMETRY_INTEGRITY` | 8 | `SC-INT-01` – `08` | Missing 30-min gap, duplicate conflicting timestamps (`WARN_DUPLICATE_CONFLICTING`), `SC-INT-03` asserts `WARN_FLATLINE_DETECTED` + `SUSPECT`, `SC-INT-04` asserts `WARN_TIMESTAMP_OUT_OF_ORDER` + chronologically sorted output, `BAD`/`SUSPECT` flags, invalid numeric string, asset mismatch fail-closed (`ERR_ASSET_ID_MISMATCH`), `SC-INT-08` asserts all `sensor_id` outputs remain `None`. |
| `ANOMALY_DETECTION` | 7 | `SC-ANOM-01` – `07` | M1 (`M1_EXCURSION`), M2 (`M2_RATE_OF_CHANGE`), M3 (`M3_CONSISTENCY`), M4 (`M4_THERMAL_RESIDUAL`), M5 integrity-only (`anomaly_detected=False`), M6 (`M6_BASELINE_MAD`), M7 (`M7_DRIFT`). |
| `DECISION_SUPPORT` | 7 | `SC-DEC-01` – `07` | `INSUFFICIENT_EVIDENCE`, `DATA_QUALITY_INVESTIGATION`, `MEASUREMENT_VERIFICATION`, `INCREASED_MONITORING`, `ENGINEERING_REVIEW`, `SC-DEC-06` and `SC-DEC-07` both initialize `hot_spot_temp_by_ts={t0: 60.0}` and assert `has_critical_issues == False`, `min_non_quarantined_thermal >= 1`, `M1_EXCURSION == EVALUATED`, `M4_THERMAL_RESIDUAL == EVALUATED`, `MEASURED` & `MODELED`, `DETERMINISTIC` & `HYBRID_PHYSICS_STATISTICAL`, `ENGINEERING_REVIEW` present, `SITE_INSPECTION_RECOMMENDED` & `MAINTENANCE_REVIEW` absent, and `requires_human_review == True`. |

---

## 3. Performance Profiling Methodology (`gridpulse.benchmark.v2`)

[profiler.py](file:///C:/Users/vishn/Desktop/Resume-building/gridpulse/scientific/benchmarks/profiler.py) reuses `make_synthetic_batch()` and `read_process_rss()`.

### Memory Measurement Semantics (Stage 7C.8 / `B-01` Fixed)
- **Per-size subprocess isolation (default):** Each input size runs sequentially in a **fresh child Python process** (`--worker-size N`). Worker crash, timeout, non-zero exit code, or malformed JSON raises `RuntimeError` explicitly — never substituting `0` or prior values.
- **`rss_before_working_set_mib` / `rss_after_working_set_mib`:** Single current OS `WorkingSetSize` snapshots immediately before and after **one untraced** `run_scientific_pipeline(batch, cfg)` run (`tracemalloc` is **NOT** active).
- **`rss_worker_process_peak_working_set_mib`:** OS `PeakWorkingSetSize` high-water mark for **that isolated worker process**. It includes Python interpreter baseline, imports, fixture setup, ingestion, pipeline, and any earlier passes executed inside that worker — it is **NOT** an isolated single pipeline-call peak.
  - When `--in-process` is used (`isolate_processes=False`), `rss_worker_process_peak_working_set_mib` is intentionally `None` to prevent reporting a cumulative multi-size parent-process high-water mark.
- **`tracemalloc_peak_mib`:** Measured in a **separate** `tracemalloc.start()/stop()` pass after the untraced RSS snapshots. Tracks Python-traced allocations **only** — NOT total process RSS.
- **`worker_total_wall_ms`:** Recorded under `worker_orchestration`, strictly separated from `timings_ms.pipeline_end_to_end`.

### Reproduction Command
```powershell
python -m scientific.benchmarks.profiler --sizes 100 500 1000 2880 5000 --warmups 1 --repeats 3 --worker-timeout-seconds 360 --output C:\path\to\profile_v2.json
```

---

## 4. Stage 7C.8 Isolated Sequential Results (Synthetic)

**Environment & Protocol:**
- Schema: `gridpulse.benchmark.v2` (`isolated_worker_processes = true`)
- Git commit: `6a8ec0c931a1d5885b3fd1b157b451bd02e810d1`
- Python: `3.12.10` | OS: `Windows-11-10.0.26300-SP0`
- CPU: `Intel64 Family 6 Model 154 Stepping 3, GenuineIntel (12 logical CPUs)`
- Protocol: `warmups=1, repeats=3` for **all five sizes** (`100, 500, 1000, 2880, 5000`), run sequentially with **no simultaneous benchmark jobs** on the host.
- *Note:* Earlier Stage 7C and Stage 7C.7 runs are superseded by this isolated `v2` dataset (Stage 7C pre-`A7C-01` included `tracemalloc` overhead in RSS and cumulative multi-size `PeakWorkingSetSize`; Stage 7C.7 ran two jobs concurrently and `n=5000` had `repeats=1`).

### Timings (ms, median of 3 repeats)

| Metric | `n=100` | `n=500` | `n=1000` | `n=2880` | `n=5000` |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `json_ingest` *(13 ch)* | 6.41 | 38.76 | 53.79 | 180.47 | 284.57 |
| `csv_ingest` *(12 ch)* | 8.38 | 29.04 | 44.78 | 148.22 | 316.70 |
| `validation` | 23.97 | 185.20 | 328.30 | 864.68 | 1609.49 |
| `electrical_features` | 5.96 | 43.75 | 81.39 | 218.72 | 274.37 |
| `loading` | 1.95 | 14.85 | 34.68 | 70.40 | 133.64 |
| `phase_imbalance` | 10.85 | 100.10 | 143.32 | 488.66 | 1013.85 |
| `thermal_step_loop` | 7.71 | 51.02 | 80.50 | 234.52 | 455.53 |
| `anomaly_m1_m7` | 8.66 | 48.84 | 153.33 | 271.64 | 460.45 |
| `decision_support` | 1.39 | 2.79 | 3.57 | 6.42 | 13.85 |
| **`pipeline_end_to_end` (med)** | **80.92** | **570.74** | **1320.78** | **3555.74** | **6027.73** |
| `pipeline_end_to_end` (min / max) | 78.95 / 81.40 | 475.62 / 779.27 | 1264.31 / 1433.36 | 2954.14 / 3894.88 | 5719.66 / 6230.14 |
| `pipeline_end_to_end` (ms/record) | 0.809 | 1.141 | 1.321 | 1.235 | 1.206 |
| **`serialize_full` (med)** | **76.51** | **422.42** | **920.02** | **3308.73** | **4861.41** |
| `serialize_compact` (med) | 13.01 | 53.22 | 74.11 | 308.26 | 443.65 |
| `serialize_summary` (med) | 4.15 | 19.26 | 19.00 | 63.77 | 129.92 |
| `gzip_full` / `compact` / `summary` | 37.07 / 4.65 / 1.34 | 107.10 / 26.52 / 1.07 | 205.29 / 27.23 / 0.69 | 1036.13 / 113.72 / 0.88 | 1690.82 / 164.32 / 0.78 |
| `worker_total_wall_ms` *(separate)* | 3,293.77 | 15,611.15 | 30,326.58 | 85,217.39 | 142,921.06 |

### Memory (Isolated Worker Process) & Payload Sizes

| Metric | `n=100` | `n=500` | `n=1000` | `n=2880` | `n=5000` |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `rss_before_working_set_mib` *(current)* | 35.60 | 52.50 | 66.39 | 120.36 | 174.18 |
| `rss_after_working_set_mib` *(current)* | 37.34 | 60.94 | 88.42 | 189.12 | 306.17 |
| `rss_worker_process_peak_working_set_mib` *(worker OS peak)* | 38.20 | 62.54 | 94.16 | 201.92 | 329.17 |
| `tracemalloc_peak_mib` *(Python-only, separate pass)* | 4.029 | 18.225 | 37.920 | 100.962 | 179.337 |
| `full_json_bytes` (`gzip`) | 2,813,778 (`98,527`) | 14,299,377 (`430,170`) | 28,567,076 (`845,540`) | 82,599,034 (`2,387,288`) | 143,258,511 (`4,137,360`) |
| `compact_json_bytes` (`gzip`) | 295,157 (`22,059`) | 1,298,093 (`71,807`) | 2,550,989 (`135,478`) | 7,264,131 (`366,509`) | 12,587,946 (`634,407`) |
| `summary_json_bytes` (`gzip`) | 46,957 (`5,813`) | 44,337 (`5,231`) | 44,332 (`5,300`) | 44,412 (`5,263`) | 44,412 (`5,332`) |

### Verified Ratios (`n=5000`)
- Compact vs Full: **`11.38×` smaller** (`143,258,511 / 12,587,946`), **`10.96×` faster** (`4861.41 / 443.65 ms`).
- Summary vs Full: **`3,225.67×` smaller** (`143,258,511 / 44,412`), **`37.42×` faster** (`4861.41 / 129.92 ms`).
- *Critical-event pagination note:* `critical_anomaly_events == 0` in `make_synthetic_batch()`; a separate 200-event synthetic CRITICAL probe partitioned into 8 pages (`page_size=25`), recovering all 200 events in `4.228 ms`.

---

## 5. Known Limitations
- Synthetic validation is **NOT** field validation.
- Single-asset profiling only; no fleet concurrency, network, or database latency is represented.
- `rss_worker_process_peak_working_set_mib` covers the entire isolated worker process (baseline + setup + earlier phases inside that worker), not an isolated single pipeline call.
- `rss_before`/`rss_after`/`rss_worker_peak` and `tracemalloc_peak_mib` are single snapshots per worker, not repeated distributions.
- `json_ingest` parses 13 channels/record vs `csv_ingest` 12 channels/record (`top_oil_temp` is supplied via thermal sidecar rather than `CHANNEL_TAG_ALIASES`).
- `benchmark_pipeline.py` (Stage 6.2) remains untouched alongside `profiler.py` (`gridpulse.benchmark.v2`).
