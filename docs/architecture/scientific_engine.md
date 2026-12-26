# GridPulse Scientific Engine Architecture & Contracts

## Status: Phase 2 Complete — Steps 1–8 Implemented Locally (Stage 5.9 Hardened)

This document defines the architectural specifications, shared contracts, and operational invariants for the GridPulse Python Scientific Engine. Steps 1–8 (contracts, ingestion, validation, electrical calculations, loading analytics, thermal modeling, phase imbalance, deterministic pipeline orchestration, anomaly detection M1–M7, and deterministic decision support with `TransformerRuleAdapter`) are implemented locally. Live cloud auth/persistence/integrations remain unconfigured.

---

## 1. Scientific Engine Boundaries & Execution Topology

The GridPulse Scientific Engine is an isolated, deterministic numerical computing package residing in `scientific/`.

```
┌────────────────────────────────────────────────────────────────────────┐
│                        External Service Layer                          │
│     (Next.js App / Future FastAPI Adapter / Firestore / Supabase)      │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ Ingests Telemetry & Asset Spec
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                GridPulse Scientific Engine Boundary                     │
│  (Python 3.12, NumPy, Pandas, SciPy, scikit-learn | Pure Computation)  │
│                                                                        │
│   Shared Contracts Source of Truth: scientific/contracts/              │
│                                                                        │
│   Electrical Data                                                      │
│     ↓                                                                  │
│   Data Validation                                                      │
│     ↓                                                                  │
│   Electrical Calculations                                              │
│     ↓                                                                  │
│   Transformer Loading                                                  │
│     ↓                                                                  │
│   Thermal Analysis                                                     │
│     ↓                                                                  │
│   Phase Imbalance                                                      │
│     ↓                                                                  │
│   Anomaly Detection                                                    │
│     ↓                                                                  │
│   Decision Intelligence                                                │
│     ↓                                                                  │
│   Structured Scientific Results                                        │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ Emits ScientificPipelineResult (Immutable)
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                     Grounded AI Synthesis Layer                        │
│   (Groq / Gemini in services/ai/ | Natural Language Diagnostics Only)  │
└────────────────────────────────────────────────────────────────────────┘
```

### Strict Engine Invariants

1. **Zero External I/O**: The scientific engine performs no network calls, HTTP requests, database transactions, or cloud blob interactions.
2. **Zero LLM Dependency**: The engine does not call Groq, Gemini, or any LLM. All engineering derivations are deterministic mathematical and physical formulations.
3. **Module Boundaries**: Deterministic domain engines live in `ingestion/`, `validation/`, `features/`, `thermal/`, and `imbalance/`. Deterministic pipeline orchestration lives in `pipeline/`. Anomaly detection M1–M7 lives in `anomaly/`. Asset-agnostic decision support + `TransformerRuleAdapter` live in `decisions/` (categorical priority bands only per J1 — zero ML/LLMs inside `scientific/`). Optional HTTP bridge lives in `api/` (`fastapi`/`uvicorn` not installed).

---

## 2. Locked Scientific Pipeline Flow

The execution sequence within the scientific engine follows a strict linear physical dependency chain:

1. **Electrical Data**: Raw channel telemetry readings and sensor packets received by `ingestion/`.
2. **Data Validation**: Sanity checks, physical boundary rules, and rate-of-change validation performed by `validation/`.
3. **Electrical Calculations**: Deterministic RMS values, power quantities, and fundamental feature derivations in `features/`.
4. **Transformer Loading**: Per-phase and three-phase apparent power loading ratios against rated nameplate capacity in `features/`.
5. **Thermal Analysis**: Ambient temperature coupling, top-oil rise, and winding hot-spot differential tracking in `thermal/`.
6. **Phase Imbalance**: Symmetrical component transformation, negative-sequence/zero-sequence ratios (VUF, PVUR, CUF), and neutral current estimation in `imbalance/`.
7. **Anomaly Detection**: Statistical deviation tracking, baseline distribution profiling, and multivariate outlier detection in `anomaly/`.
8. **Decision Intelligence (Stage 5)**: Asset-agnostic deterministic recommendation core + `TransformerRuleAdapter` using categorical priority bands (`INFO`, `LOW`, `MEDIUM`, `HIGH`, `URGENT`), explicit `DecisionPolicyConfig`, evidence/quality gates, and human-review requirements in `decisions/` (no `0–100` Health Index, failure probabilities, or RUL per Decision J1).
9. **Structured Scientific Results**: Comprehensive immutable container (`ScientificRunResult`) encapsulating all outputs, issues, and provenance.

---

## 3. Shared Scientific Contracts Source of Truth

To prevent competing or divergent definitions, **`scientific/contracts/` is the single source of truth** for all shared data types across the engine.

Module-specific packages (`ingestion/`, `validation/`, `features/`, `thermal/`, `imbalance/`, `anomaly/`, `decisions/`) import and reference these shared contracts without defining competing structures.

### Key Shared Types

| Class / Enum             | Module                             | Role & Invariants                                                                              |
| :----------------------- | :--------------------------------- | :--------------------------------------------------------------------------------------------- |
| `EvidenceClassification` | `scientific.contracts.enums`       | Locked 5-level evidence tag (`MEASURED`, `CALCULATED`, `MODELED`, `INFERRED`, `UNKNOWN`).      |
| `MeasurementQuality`     | `scientific.contracts.enums`       | Telemetry status (`GOOD`, `SUSPECT`, `BAD`, `MISSING`, `OUT_OF_RANGE`, `CALIBRATION_EXPIRED`). |
| `Measurement[T]`         | `scientific.contracts.measurement` | Generic container binding a physical value to unit, evidence, quality, and UTC timestamp.      |
| `UnitMetadata`           | `scientific.contracts.measurement` | Dimensional metadata and canonical unit mapping.                                               |
| `TransformerAssetSpec`   | `scientific.contracts.asset`       | Static transformer nameplate ratings and design parameters.                                    |
| `StandardReference`      | `scientific.contracts.standards`   | Formal standard citation with identifier, edition/year, purpose, and context.                  |
| `EngineeringAssumption`  | `scientific.contracts.provenance`  | Explicit assumption tracking with parameter, value, rationale, and sensitivity impact.         |
| `ProvenanceMetadata`     | `scientific.contracts.provenance`  | Execution metadata, input SHA-256 digest, standards list, and evidence tally.                  |
| `ProcessingIssue`        | `scientific.contracts.issues`      | Structured diagnostics for non-crashing execution.                                             |
| `ScientificRunResult`    | `scientific.contracts.results`     | Top-level immutable container for full pipeline execution.                                     |

---

## 4. Core Measurement Representation

Every physical observation in GridPulse is represented as an instance of `Measurement[T]`:

```python
@dataclass(frozen=True)
class Measurement(Generic[T]):
    value: Optional[T]
    unit: str
    evidence: EvidenceClassification
    quality: MeasurementQuality
    timestamp: datetime
    sensor_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
```

### Invariants:

- `timestamp` must be timezone-aware and set strictly to UTC (`timezone.utc`).
- If `quality == MeasurementQuality.MISSING`, then `value` must be `None`, and `evidence` must be `EvidenceClassification.UNKNOWN`.
- Missing telemetry must never be silently fabricated or substituted with zeros or averages.

---

## 5. Asset Identification Requirements

Every telemetry packet and scientific execution must bind to a unique, immutable distribution transformer specification (`TransformerAssetSpec`):

- **Unique Identifier**: `asset_id` (e.g., `TX-SUB04-DT012`).
- **Nameplate Electrical Ratings**: `rated_power_kva`, `primary_voltage_v`, `secondary_voltage_v`, `rated_frequency_hz` (50.0 or 60.0), `phases` (1 or 3).
- **Physical Design Specifications**: `cooling_type` (`ONAN`, `ONAF`, etc.), `winding_material` (`COPPER`, `ALUMINUM`), `insulation_class` (`CLASS_A_105`, etc.), `vector_group` (e.g., `Dyn11`).
- **Losses & Impedance**: `impedance_percent` (%Z), `no_load_loss_kw`, `full_load_loss_kw`.
- **Operational Boundaries**: `operational_limits` (`OperationalLimits`) specifying continuous overload limit, emergency limit, and maximum allowable hot-spot and top-oil temperatures.

---

## 6. Timestamp Requirements and Conventions

- **Timezone**: Strictly ISO 8601 UTC. Naive datetimes without timezone information are rejected immediately at validation boundary.
- **Cadence**: Ingestion and validation record `nominal_interval_seconds` (e.g., 60, 300, 900 seconds).
- **Monotonicity**: Interval sequences must be strictly monotonically increasing. Backward timestamp jumps or duplicate timestamps are flagged as invalid data.
- **Explicit Gaps**: If an expected interval is missing, an explicit missing interval record is created with `quality=MISSING` rather than silently interpolating.

---

## 7. Measurement Units & Unit Metadata

`CANONICAL_UNITS` (`scientific/contracts/measurement.py`) defines dimensional metadata, canonical units, and recognized engineering aliases. `UNIT_NORMALIZATION_TO_CANONICAL` (`scientific/validation/rules.py`) defines exact case-sensitive SI conversion factors for validation and power calculations (so milli-prefix `m` and mega-prefix `M` are never conflated):

| Dimension              | Canonical Unit | Registered Aliases / Alternate Units |
| :--------------------- | :------------- | :----------------------------------- |
| Voltage                | `V`            | `kV`                                 |
| Current                | `A`            | `mA`, `kA`                           |
| Active Power           | `kW`           | `W`, `MW`                            |
| Reactive Power         | `kVAR`         | `VAR`, `MVAR`                        |
| Apparent Power         | `kVA`          | `VA`, `MVA`                          |
| Frequency              | `Hz`           | —                                    |
| Temperature (absolute) | `degC`         | `C`, `°C`                            |
| Temperature Difference | `K`            | — (distinct from absolute `degC`)    |
| Dimensionless          | `ratio`, `pu`, `percent` | `%` (alias of `percent`)  |
| Time                   | `hours`, `seconds` | `h` (alias of `hours`)          |
| Angle                  | `degrees`      | `deg`, `degree`, `°`                 |

_Notes_:
- Empty or whitespace-only unit strings are rejected at the `Measurement` contract boundary and during ingestion/loading normalization; units are never guessed from magnitude.
- `hours` and `seconds` are both self-canonical in `CANONICAL_UNITS`, with `h` mapped to `hours`.
- In validation (`UNIT_NORMALIZATION_TO_CANONICAL`), `POWER_FACTOR` inputs in `pu`, `percent`, and `%` normalize to `ratio`.
- Thermal outputs standardize to `degC` (absolute temperatures), `K` (temperature rises/gradients), `hours` (durations/equivalent aging), `percent` (loss-of-life percentage), and `ratio` (dimensionless aging factors `F_AA` and `V`).

---

## 8. Measurement Quality & Status Representation

Telemetry points carry explicit `MeasurementQuality` tags:

1. `GOOD`: Physical measurement verified within normal operational and physical bounds.
2. `SUSPECT`: Physically plausible, but exhibiting abnormal gradients, improbable power factors, or sudden spikes.
3. `BAD`: Physically impossible reading (e.g., negative frequency, negative voltage magnitude, ambient temperature > 80°C).
4. `MISSING`: Data packet dropped, communication timeout, or unmetered channel. Value is `None`.
5. `OUT_OF_RANGE`: Sensor transducer saturation or hardware clipping limits exceeded.
6. `CALIBRATION_EXPIRED`: Sensor calibration period has lapsed.

---

## 9. Evidence Classification System

The 5 locked evidence classifications represent the degree of physical certainty:

1. **`MEASURED`**: Direct physical observation from hardware CT, PT, or calibrated sensor.
2. **`CALCULATED`**: Exact mathematical derivation derived directly from `MEASURED` data using closed-form electrical formulas.
3. **`MODELED`**: Output of deterministic physical differential or empirical models (e.g., IEEE C57.91 thermal models) requiring design parameters.
4. **`INFERRED`**: Statistical distribution correlation, unsupervised clustering, or ML anomaly score based on historical data.
5. **`UNKNOWN`**: Unmetered, indeterminate, corrupted, or physically unobservable parameter.

### Integrity Rule:

Evidence levels are strictly immutable and can never be artificially upgraded. An `INFERRED` value can never be presented as `CALCULATED` or `MEASURED`.

---

## 10. Missing-Data & Invalid-Data Behavior

### Missing Data:

- Represented explicitly: `value = None`, `quality = MeasurementQuality.MISSING`, `evidence = EvidenceClassification.UNKNOWN`.
- Never forward-filled, back-filled, or zero-filled silently.
- If an unmetered input (such as ambient temperature) is required by a physical model, an explicit `EngineeringAssumption` must be registered, and the output evidence downgraded appropriately to `MODELED`.

### Invalid Data:

- Telemetry marked `BAD` or `OUT_OF_RANGE` is quarantined from deterministic calculations.
- If insufficient valid telemetry exists to evaluate a formula, the output remains `None` with `evidence=UNKNOWN`, and a `ProcessingIssue` is logged.

---

## 11. Error-Handling Principles & Exceptions

The engine provides dual execution modes:

- **Strict Mode**: Raises typed domain exceptions (`TelemetryValidationError`, `PhysicalBoundaryError`, `ContractViolationError`) immediately upon failure.
- **Fault-Tolerant Mode**: Captures issues into `ProcessingIssue` records (`CRITICAL`, `WARNING`, `INFO`) while computing all physically observable metrics.

---

## 12. Provenance, Traceability & Standards Representation

Every `ScientificRunResult` embeds a `ProvenanceMetadata` object:

- `pipeline_version`: Version string of the scientific engine.
- `execution_timestamp`: Exact UTC execution time.
- `telemetry_digest`: SHA-256 cryptographic digest of raw telemetry data, guaranteeing mathematical reproducibility.
- `standards_referenced`: List of `StandardReference` instances.
- `assumptions_applied`: List of `EngineeringAssumption` instances.
- `evidence_tally`: Dictionary tallying metrics across the 5 evidence levels.

### Standards Representation Rule:

Citing an engineering standard (e.g., `IEEE C57.91-2011`, `IEC 60076-7:2018`) documents the design context, edition, and target methodology. It does **not** claim that a calculation is validated merely because the standard is cited. Actual implementation and numerical validation occur in subsequent steps.

---

## 13. Separation of Concerns

```
┌─────────────────────────────────────────────────────────────┐
│ Tier 1: Deterministic Physics (Closed-Form IEEE / IEC)      │
│ (features/, thermal/, imbalance/ | Pure Mathematics)        │
└──────────────────────────────┬──────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────┐
│ Tier 2: Statistical Analytics & Machine Learning            │
│ (anomaly/ | Distribution Baselines, Outlier Scores)         │
└──────────────────────────────┬──────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────┐
│ Tier 3: Grounded Generative AI Explanation                  │
│ (services/ai/ | Natural Language Synthesis ONLY)            │
└─────────────────────────────────────────────────────────────┘
```

- Large Language Models (LLMs) are **never** permitted inside `scientific/`.
- AI models only consume the structured `ScientificRunResult` and translate validated metrics into natural language briefings.

---

## 14. Module Responsibilities

| Directory                | Core Responsibility                                                         | Primary Output Contract                                |
| :----------------------- | :-------------------------------------------------------------------------- | :----------------------------------------------------- |
| `scientific/ingestion/`  | Raw telemetry parsing, interval alignment, schema normalization.            | `RawTelemetryBatch`                                    |
| `scientific/validation/` | Physical boundary filtering, sanity checking, quality tagging.              | `ValidatedTelemetryBatch`                              |
| `scientific/features/`   | Deterministic electrical derivations and transformer loading ratios.        | `ElectricalFeaturesResult`, `TransformerLoadingResult` |
| `scientific/thermal/`    | IEEE/IEC thermal differential modeling, hot-spot and loss-of-life analysis. | `ThermalStateResult`                                   |
| `scientific/imbalance/`  | Symmetrical component unbalance (VUF, PVUR, CUF) and neutral current.       | `PhaseImbalanceResult`                                 |
| `scientific/anomaly/`    | Statistical baseline learning, time-series drift, and outlier detection.    | `AnomalyAssessmentResult`                              |
| `scientific/decisions/`  | Asset-agnostic decision core + `TransformerRuleAdapter` (categorical bands, J1–J5). | `DecisionAssessmentResult` (legacy `AssetDecisionResult` preserved) |
| `scientific/tests/`      | Unit tests, physical conservation law tests, and contract verification.     | Automated Test Suite                                   |
| `scientific/contracts/`  | **Single source of truth** for all shared data types and schemas.           | Shared Contracts Library                               |

---

## 15. Deterministic Pipeline Stage Statuses & Digest Contract (`scientific/pipeline/`)

### Stage-Status Semantics (`ScientificPipelineResult.stage_status`)

| Status | Meaning |
| :----- | :------ |
| `COMPLETED` | All applicable records processed and computed with no `CRITICAL` stage issues. |
| `PARTIAL` | At least one usable result was computed, but one or more records were missing/uncomputed or encountered `CRITICAL` stage issues (including sidecar validation errors). |
| `FAILED_CLOSED` | Zero usable results were computed for the stage. |
| `PROVIDED_BATCH` | Ingestion was skipped because the caller supplied a pre-parsed `RawTelemetryBatch`. |
| `SKIPPED_MISSING_ASSET_SPEC` | Stage requires `TransformerAssetSpec` (loading, imbalance, thermal), which was not supplied. |
| `SKIPPED_MISSING_CONFIG` | Thermal stage skipped because explicit `ThermalPipelineConfig` (standards and insulation system) was not supplied. |
| `SKIPPED_EMPTY_BATCH` | Downstream stage skipped because validation produced zero records. |
| `SKIPPED_UPSTREAM_FAILED` | Downstream stage skipped because an earlier required stage failed closed. |

### Digest & Run-Identity Contract

- **`telemetry_digest`** (`ProvenanceMetadata.telemetry_digest`): SHA-256 hex digest of the **exact caller-supplied input representation** serialized canonically via `_to_json_compatible`. A raw dictionary payload and a semantically equivalent pre-parsed `RawTelemetryBatch` dataclass may therefore produce different `telemetry_digest` and `run_id` values.
- **`config_digest`** (`ScientificPipelineResult.config_digest`): SHA-256 hex digest over all result-affecting fields of `ScientificPipelineConfig` (excluding `execution_timestamp`), with unambiguous type-tagged mapping keys and strict-UTC datetime normalization. When `anomaly_config`, `anomaly_baseline_spec`, `decision_policy`, `decision_operational_context`, or `decision_tenant_id` is `None`, those keys are omitted so historical digests and `run_id` values remain byte-for-byte identical.
- **`run_id`** (`ScientificPipelineResult.run_id`): Deterministic `run-<sha256[:24]>` derived from `(telemetry_digest, config_digest, asset_id, pipeline_version, time_window_start, time_window_end)`. `execution_timestamp` is excluded so repeated executions with identical inputs and configuration yield identical `run_id` values.

---

## 16. Anomaly Detection Architecture & Compact Serialization (Stages 4.4–4.8)

### Detectors Implemented (`scientific/anomaly/detectors/`)

| ID | Class | Method Type | Core Inputs & Behavior |
| :-- | :-- | :-- | :-- |
| `M1_EXCURSION` | `ExcursionPersistenceDetector` | `DETERMINISTIC` | Reuses Step 4 `OverloadCycle` (normal terminating samples excluded); checks configured voltage and imbalance (`VUF`/`PVUR`/`CUF`/`CMUR`) excursions. |
| `M2_RATE_OF_CHANGE` | `RateOfChangeDetector` | `DETERMINISTIC` | Step-jump and `|dX/dt|` checks across continuous strict-UTC intervals (`0 < dt <= max_gap`); optional spike-and-return tagging; zero interpolation. |
| `M3_CONSISTENCY` | `ElectricalConsistencyDetector` | `DETERMINISTIC` | Reuses `S_meas` vs `S_calc`, `PF_meas` vs `PF_calc`, and `WARN_ANOMALOUS_MEASURED_GRADIENT`; suppresses PF checks when `S <= max(1e-6 kVA, min_apparent_power_kva)`. |
| `M5_TELEMETRY_INTEGRITY` | `TelemetryIntegrityDetector` | `DETERMINISTIC` | Deduplicates upstream integrity issues; checks cadence/gaps using `nominal_interval_seconds * gap_multiplier` only when supplied; strictly emits `DATA_QUALITY_OBSERVATION`. |
| `M4_THERMAL_RESIDUAL` | `ThermalResidualDetector` | `HYBRID_PHYSICS_STATISTICAL` | Compares `MEASURED` oil/hot-spot temps against Stage 4.4 `ONE_STEP_AHEAD_PRIOR_STATE` modeled references on matching strict-UTC, non-quarantined steps. |
| `M6_BASELINE_MAD` | `RobustBaselineDetector` | `STATISTICAL` | Modified z-score `0.67448975 * (x - median) / MAD` (`unit="ratio"`, `score_method="MODIFIED_MAD_Z"`, `evidence=INFERRED`). `MAD == 0` without explicit floor reports `INSUFFICIENT_EVIDENCE`. |
| `M7_DRIFT` | `DriftDetector` | `STATISTICAL` | Bounded Theil–Sen slope + tie-adjusted Mann–Kendall (`<= max_pairwise_samples`, default `500`) and two-sided Page–Hinkley reset across continuity breaks (`evidence=INFERRED`). |

### Core Semantics & Safety Invariants

- **Single authoritative timestamp:** `ScientificPipelineConfig.execution_timestamp` (strict UTC). `AnomalyDetectionConfig` carries no separate `execution_timestamp`.
- **Full-result requirement:** `AnomalyDetectionInput` strictly requires a full `ScientificPipelineResult` and rejects `to_compact_dict()` or raw dictionaries.
- **Stable event identity:** `evt-{sha256[:24]}` over `(asset_id, detector_id, category, channel_name, start_time)`. Mutable `end_time`, `duration_seconds`, `sample_count`, and `peak_score` are excluded.
- **Anomaly flags & scores:** `anomaly_detected=True` only when at least one non-`DATA_QUALITY_OBSERVATION` event exists. Pure M5 events never set `anomaly_detected=True`. `drift_detected=True` only for `DRIFT_OBSERVATION` events. `anomaly_score`/`drift_score` are `None` (never `0.0`) when unavailable; `confidence` remains `None`.
- **Compact serialization & critical-event preservation (`scientific/anomaly/serialization.py`):** Uses schema `gridpulse.anomaly.compact.v1`, readable `{value, unit, quality, evidence}` objects, deterministic `paginate_critical_events()` (never silently drops or summarizes `CRITICAL` events), deterministic `WARNING`/`INFO` capping with exact omitted counts and grouped summaries, and `audit_artifact_ref=None` until real external storage persists an object.
- **Known limitations & non-goals:**
  - `PhysicalBoundaryRule` (Step 2 validation contract) is intentionally decoupled from `M2_RATE_OF_CHANGE` `RateLimitRule` (explicit caller-configured behavioral rate-of-change screening) so physical data-quality boundaries are never silently inherited as behavioral anomaly thresholds.
  - Teacher-forced one-step-ahead thermal modeled references may damp slow cumulative sensor-offset drift and are not independent model validation.
  - Harmonic distortion power is unmetered, so `S_meas != S_calc` does not unambiguously prove meter or transformer failure.
  - **M7 `evaluated_samples` accounting note:** In `DriftDetector.evaluate()`, `evaluated_samples` increments with `len(valid_pts)` after `min_drift_samples` and `min_elapsed_hours` checks pass. If duplicate UTC timestamps cause Theil–Sen/Mann–Kendall to be skipped (`WARN_DUPLICATE_DRIFT_TIMESTAMPS`) and no Page–Hinkley check is configured, `evaluated_samples` still reflects the `GOOD` samples inspected prior to the duplicate-timestamp rejection rather than `0` (evaluation status is properly `PARTIAL`, `drift_detected=False`, and the skip reason is explicit).
  - Machine learning detectors (M8), site-local timezone bucketing, DGA/chemical diagnostics, field calibration, customer deployment validation, and autonomous control remain deferred / out of scope.
