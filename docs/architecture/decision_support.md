# GridPulse Stage 5 — Operational Decision Support Architecture & Design Lock

## Implementation Status (Stage 5.9)

- **Implemented & locally tested:** Scientific engine Steps 1–7 (`contracts/`, `ingestion/`, `validation/`, `features/`, `thermal/`, `imbalance/`, `pipeline/`, `anomaly/` M1–M7), **plus** Step 8 decision contracts, asset-agnostic `DecisionSupportEngine`, `TransformerRuleAdapter` (distinct detector-family corroboration & explicit quality-gate exclusion tracking), opt-in `ScientificPipelineResult.decision_assessment`, compact serialization, SHA-256 pagination, `ScientificServiceHandler`, RBAC/tenant isolation, HMAC session guard, controlled workflow engine, bounded Groq/Gemini explanation fallback, and operational UI pages.
- **Not yet configured for production:** Live Firebase Auth (`firebase-admin` SDK absent; `liveAuthReady=false` — note `gridpulse-dev` project ID itself is allowed when real credentials are supplied), persistent Firestore repository, live Supabase Storage credentials/verification, `fastapi`/`uvicorn` runtime serving, Vitest/Playwright suites, distributed rate limiting, external AMI/SCADA/CMMS connectors, and field validation.

## Three-Layer Separation

- **Layer 1 — Deterministic Scientific Engine & Decision Intelligence (`scientific/`):** Pure Python, zero I/O, zero LLMs, zero wall-clock fallbacks. Produces immutable, evidence-linked `ScientificPipelineResult`, `AnomalyAssessmentResult`, and opt-in `DecisionAssessmentResult`.
- **Layer 2 — Operational Backend, Security, Persistence & Workflow (`lib/`, `services/`, `app/api/`, `scientific/api/`):** Server-side Firebase Auth verification, RBAC, tenant isolation, Firestore operational records and human-reviewed recommendation lifecycle, Supabase Storage scientific/audit artifacts, FastAPI/HTTP bridge, bounded grounded AI explanation layer, and external integration adapters.
- **Layer 3 — Customer-Facing UI & Reporting (`app/`, `components/`):** Desktop-first responsive industrial intelligence interface backed solely by authorized server APIs, with explicit empty, stale, failed, insufficient-evidence, and `SYNTHETIC`-labelled demo states.

## Locked Founder Decisions (J1–J6)

| ID | Decision |
|---|---|
| **J1** | **Categorical priority bands only:** `INFO`, `LOW`, `MEDIUM`, `HIGH`, `URGENT`. No `0–100` Health Index, fabricated risk scores, failure probabilities, or remaining useful life. |
| **J2** | **Pipeline integration & backward compatibility:** Add optional trailing `decision_assessment` to `ScientificPipelineResult` while preserving `AssetDecisionResult`, `DecisionIntelligenceInput`, and `DecisionRuleCriteria` untouched. |
| **J3** | **Explicit policy required:** Caller must supply `DecisionPolicyConfig`. Missing policy fails closed; no hidden default policy or silent production thresholds. Any demo preset must be explicit and labelled as an unverified engineering assumption. |
| **J4** | **Recommendation safety:** Telemetry-only findings support `DATA_QUALITY_INVESTIGATION`, `MEASUREMENT_VERIFICATION`, `INCREASED_MONITORING`, `ENGINEERING_REVIEW`, `SITE_INSPECTION_RECOMMENDED`, and `INSUFFICIENT_EVIDENCE`. `MAINTENANCE_REVIEW` requires corroborated findings plus explicit customer policy/context. Never auto-prescribe repair, replacement, shutdown, or switching from an anomaly alone. |
| **J5** | **Asset-agnostic core + adapter:** Generic deterministic decision core separated from `TransformerRuleAdapter`. No transformer-specific thermal/loading assumptions inside the generic engine. |
| **J6** | **Historical baseline stack (reconciled in Stage 8A):** Next.js, React, TypeScript, App Router, Tailwind CSS, shadcn/ui, Python scientific engine, FastAPI bridge when required, Git/GitHub. **Important provider policy update (Stages 6–8):** Database, authentication, persistent file storage, hosting, and AI inference provider selections (previously drafted as Firebase/Firestore/Supabase/Groq/Gemini) are **paused and deferred** pending independent founder free-tier evaluation. All operational code must depend on provider-neutral contracts (`lib/ports/contracts.ts`). |

## Approved Action Classes & Evidence Gates

1. `DATA_QUALITY_INVESTIGATION` — M5 integrity issues, expired calibration, missing/bad/out-of-range telemetry, sidecar mismatches.
2. `MEASUREMENT_VERIFICATION` — M3 cross-channel consistency deviations (noting unmetered harmonics).
3. `INCREASED_MONITORING` — Isolated/brief excursions, `SUSPECT`-only evidence, or emerging drift below review escalation thresholds.
4. `ENGINEERING_REVIEW` — Persistent/recurring excursions, thermal model residuals (`MEASURED` vs `MODELED`), sustained drift, or imbalance/derating findings.
5. `SITE_INSPECTION_RECOMMENDED` — Corroborated multi-signal physical observations under explicit customer policy.
6. `MAINTENANCE_REVIEW` — Corroborated findings **and** explicit policy authorization **and** explicit operational context (`allow_maintenance_review=True` plus qualifying customer context).
7. `INSUFFICIENT_EVIDENCE` — Missing required inputs, skipped/failed upstream stages, or unassessed conditions (never silently reported as healthy).

All recommendations preserve `MEASURED` / `CALCULATED` / `MODELED` / `INFERRED` / `UNKNOWN` distinctions via conservative aggregation (never upgrading evidence or quality), carry `requires_human_review=True`, and record rule ID/version, policy ID/digest, run ID, source `event_id`/measurement references, and explicit limitations.

## Operational Lifecycle, Security & Storage Boundaries

- **Workflow lifecycle states:** `OPEN`, `ACKNOWLEDGED`, `UNDER_REVIEW`, `ACTION_PLANNED`, `RESOLVED`, `DISMISSED` (separate from recommendation priority).
  - Recommendations never auto-close.
  - Dismissal requires a documented reason; resolution requires an authorized human actor and documented resolution notes.
  - Workflow transitions never mutate scientific or decision records; full append-only transition audit trail is preserved.
- **Authorization roles:** `PLATFORM_ADMIN`, `TENANT_ADMIN`, `ENGINEER`, `READ_ONLY`. Never trust client-supplied user IDs, roles, or tenant IDs.
- **Tenant isolation:** Every operational record, workflow mutation, and artifact reference is strictly scoped to a server-verified `tenant_id`.
- **Artifact storage:** `audit_artifact_ref` remains `None`/`null` until an external store verifies upload and SHA-256 integrity.

## Limitations & Synthetic-Data Policy

- Synthetic tests and benchmarks verify determinism, contract enforcement, and safety invariants; they **do not** establish field validation, real-world calibration, predictive accuracy, or customer savings.
- All synthetic/demo fixtures must be explicitly labelled `SYNTHETIC` and isolated from customer tenant data.
- `M7` `evaluated_samples` limitation (documented in `scientific_engine.md` Section 16): when duplicate UTC timestamps skip Theil–Sen/Mann–Kendall without Page–Hinkley enabled, `evaluated_samples` reflects inspected `GOOD` samples prior to rejection (outcome remains safe: `PARTIAL`, `drift_detected=False`).
