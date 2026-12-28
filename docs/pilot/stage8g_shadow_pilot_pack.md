# GridPulse — Stage 8G: Shadow-Mode Field Pilot Preparation Pack

> **GATE B — FIELD VALIDATION BLOCKED:** No real utility/facility customer, calibrated telemetry feed, or field pilot agreement exists yet. This pack prepares all 15 provider-independent operational artifacts so shadow-mode validation can start cleanly once Gate A (providers) and Gate B (customer + legitimate data) are approved. **Do NOT claim field validation until real evidence is collected.**

## Non-Negotiable Shadow-Mode Rules
- Read-only telemetry only — **zero** electrical control, switching, or protection commands.
- Does **not** replace existing SCADA, relay protection, or safety monitoring.
- **No** unvalidated `0–100` health scores, RUL estimates, or failure probabilities.
- All outputs retain `MEASURED` / `CALCULATED` / `MODELED` / `INFERRED` / `UNKNOWN`.
- Qualified human engineering review is mandatory before any operational action.

## 1. Pilot Readiness Checklist
- [ ] Stage 8D providers configured, tested, and backed up with verified restore drill.
- [ ] Signed shadow-mode pilot agreement & privacy/NDA terms.
- [ ] Named customer engineering reviewer + GridPulse technical owner.
- [ ] Confirmed read-only telemetry export path & UTC clock audit.
- [ ] Explicit customer-approved `DecisionPolicyConfig` (`is_synthetic_preset = False`).

## 2. Customer Onboarding Guide
Provision tenant → assign `TENANT_ADMIN` / `ENGINEER` / `READ_ONLY` roles → register transformers → onboard telemetry source & CSV mapping → run data-quality acceptance → freeze baseline window → commence read-only shadow review.

## 3. Asset Registration Template
`tenant_id | asset_id | display_name | substation_id | feeder_id | rated_power_kva | rated_voltage_v | cooling_class | thermal_params_source (FACTORY_TEST/ASSET_VERIFIED/UNKNOWN) | commissioning_date_utc`

## 4. Telemetry Source Assessment
Document meter/logger vendor, sampling interval (`s`), CT/VT ratios, clock-sync method (NTP/GPS UTC), missing-data rate, sensor calibration expiry dates, and known harmonic/noise conditions.

## 5. Data-Quality Acceptance Checklist
- Explicit units verified (case-sensitive SI).
- Timestamps strictly UTC (or documented `source_utc_offset`).
- `< 5%` unexplained missingness or duplicate conflicts in evaluation window (or documented as `PARTIAL`).
- Zero unresolved asset-ID mismatches or negative/impossible physical spikes.

## 6. Engineering Parameter Documentation
Record nameplate `S_rated`, rated voltages/currents, impedance, winding/oil thermal time constants, top-oil rise, hot-spot rise, and exact provenance document reference. Missing values stay `UNKNOWN`.

## 7. Measurement & Unit Mapping Guide
Map each customer column explicitly to GridPulse canonical tags (`CHANNEL_TAG_ALIASES`) and case-sensitive units (`V`/`kV`, `A`/`mA`/`kA`, `W`/`kW`/`MW`, `VAR`/`kVAR`/`MVAR`, `VA`/`kVA`/`MVA`, `ratio`/`pu`/`percent`/`%`, `Hz`, `degC`/`C`/`°C`). Never rely on header auto-guessing.

## 8. Baseline Methodology (`M6_BASELINE_MAD`)
Freeze a representative, fault-free historical window (`baseline_window_start` to `baseline_window_end`, strict UTC) capturing expected seasonal/load regimes. Record median, MAD, `sample_count`, and `source_class`. Missing baselines remain unevaluated.

## 9. Shadow-Mode Evaluation Protocol
Run deterministic pipeline periodically in read-only mode alongside normal operations. Log `run_id`, `telemetry_digest`, `config_digest`, M1–M7 detector statuses, and recommendations without altering field workflows.

## 10. Human Engineering Review Procedure
For each `MEDIUM`/`HIGH`/`URGENT` recommendation: verify raw measurements, check switching/load logs, compare `MEASURED` vs `MODELED` thermal curves, document alternative explanations, and record workflow transition (`ACKNOWLEDGED` → `UNDER_REVIEW` → `ACTION_PLANNED`/`RESOLVED`/`DISMISSED`) with mandatory rationale.

## 11. Findings & Discrepancy Register Template
`date_utc | asset_id | run_id | event_or_rec_id | gridpulse_output | engineer_assessment | match_or_discrepancy | root_cause_notes | action_taken`

## 12. Customer Feedback Procedure
Structured bi-weekly review capturing clarity of evidence labels, alert noise/false positives, missing context, export utility, and usability across desktop/tablet screens.

## 13. Pilot Reporting Template
Summarize period covered (UTC), asset count, telemetry completeness (`GOOD`/`SUSPECT`/`BAD`/`MISSING`), deterministic runs completed, M1–M7 evaluation status breakdown, recommendation counts by priority band (`INFO`–`URGENT`), verified discrepancies, known limitations, and explicit synthetic-vs-real disclosure.

## 14. Security & Privacy Checklist
Tenant isolation verified, MFA/session revocation active, least-privilege RBAC assigned, private immutable artifact storage with SHA-256 verification, zero PII/secrets in logs, data deletion/export agreement confirmed.

## 15. Pilot Exit Criteria
- Agreed evaluation duration completed with documented real telemetry.
- Independent engineer sign-off on discrepancy register and limitations.
- Verified repeatability of deterministic digests (`run_id` / `config_digest`).
- Clear decision recorded: **Extend Shadow Pilot**, **Remediate**, or **Close**.

## 16. Per-Item Governance & Sign-Off Register (All Pending — Do Not Invent Values)

| # | Pilot Pack Item | Responsible Owner / Role | Customer Data Ownership | Authorization Status | Data Retention Expectation | Required Evidence | Completion Status |
|---:|---|---|---|---|---|---|---|
| 1 | Pilot Readiness Checklist | `[PENDING — assign]` | Customer-owned | `PENDING` | Per pilot agreement (`[PENDING]`) | Signed readiness checklist + DR drill record | `PENDING` |
| 2 | Customer Onboarding Guide | `[PENDING — TENANT_ADMIN]` | Customer-owned | `PENDING` | Per pilot agreement (`[PENDING]`) | Tenant & RBAC provisioning log | `PENDING` |
| 3 | Asset Registration Template | `[PENDING — Customer Engineer]` | Customer-owned | `PENDING` | Life of asset + `[PENDING]` yrs | Completed nameplate sheet w/ source refs | `PENDING` |
| 4 | Telemetry Source Assessment | `[PENDING — Metering / OT Lead]` | Customer-owned | `PENDING` | `[PENDING — e.g. 12–36 mo]` | Meter/CT/VT + UTC clock audit note | `PENDING` |
| 5 | Data-Quality Acceptance Checklist | `[PENDING — GridPulse / Eng]` | Customer-owned | `PENDING` | `[PENDING — 36+ mo summary]` | Validation issue summary + SHA-256 hash | `PENDING` |
| 6 | Engineering Parameter Doc | `[PENDING — Customer Engineer]` | Customer-owned | `PENDING` | Life of asset + `[PENDING]` yrs | FAT / verified parameter references | `PENDING` |
| 7 | Measurement & Unit Mapping Guide | `[PENDING — Integration Lead]` | Customer-owned | `PENDING` | Match raw telemetry retention | Approved `CsvColumnMapping` JSON | `PENDING` |
| 8 | Baseline Methodology (`M6`) | `[PENDING — Engineering Lead]` | Customer-owned | `PENDING` | Match model lineage retention | Frozen UTC `AnomalyBaselineSpec` | `PENDING` |
| 9 | Shadow-Mode Evaluation Protocol | `[PENDING — Pilot Manager]` | Customer-owned | `PENDING` | `[PENDING — 36+ mo]` | Signed evaluation schedule & rules | `PENDING` |
| 10 | Human Engineering Review Procedure | `[PENDING — ENGINEER Role]` | Customer-owned | `PENDING` | Append-only (`[PENDING]`) | Transition audit records w/ rationales | `PENDING` |
| 11 | Findings & Discrepancy Register | `[PENDING — Joint Review]` | Customer-owned | `PENDING` | `[PENDING — 36+ mo]` | Completed discrepancy log table | `PENDING` |
| 12 | Customer Feedback Procedure | `[PENDING — Pilot Manager]` | Joint / Customer-owned | `PENDING` | `[PENDING]` | Bi-weekly review notes | `PENDING` |
| 13 | Pilot Reporting Template | `[PENDING — GridPulse Eng]` | Customer-owned | `PENDING` | `[PENDING — 36+ mo]` | Generated `gridpulse.report.v1` exports | `PENDING` |
| 14 | Security & Privacy Checklist | `[PENDING — Security Owner]` | Customer-owned | `PENDING` | `[PENDING]` | Signed NDA/privacy & access-control check | `PENDING` |
| 15 | Pilot Exit Criteria | `[PENDING — Founder + Customer]` | Customer-owned | `PENDING` | Permanent decision record | Signed Go / Remediate / Close memo | `PENDING` |
