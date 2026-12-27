# GridPulse Architecture Overview

## Status Demarcation (Post-Stage 6.6)

| Layer / Capability | Status | Live Verified | Field Validated |
|---|---|---|---|
| **Layer 1: Scientific Engine (Steps 1–6)** | Implemented & locally tested (`scientific/`) | N/A (pure Python) | **No** (synthetic only) |
| **Layer 1: Anomaly Detection (M1–M7)** | Implemented & locally tested (`scientific/anomaly/`) | N/A (pure Python) | **No** (synthetic only) |
| **Layer 1: Decision Support (Step 8, J1–J5)** | Implemented & locally tested (`scientific/decisions/`) | N/A (pure Python) | **No** (synthetic only) |
| **Summary-Only & Compact Serialization + RSS Helper** | Implemented & locally tested (`contracts.py`, `benchmarks/`) | N/A (pure Python) | **No** |
| **Python Service Bridge (`ScientificServiceHandler`)** | Implemented & locally tested (`m5_integrity_only` + `configured_detectors`) | **No** (`fastapi`/`uvicorn` optional/absent) | **No** |
| **Web Security Foundation (Headers, CSRF, Health Split, Pagination, Bounded Limiter)** | Implemented & locally tested (`next.config.ts`, `lib/api/`, `app/api/`) | **No** | **No** |
| **Provider-Neutral Operational Workflows** | Implemented & locally tested (`lib/workflows/`, `services/alerts/workflow.ts`) | **No** (no persistent DB) | **No** |
| **Customer-Facing UI Shell & Views** | Implemented locally (`/`, `/dashboard`, `/assets`, `/assets/[id]`, `/alerts`, `/analytics`, `/reports`, `/settings`, `/admin`, `/login`) | **No** (requires auth/persistence) | **No** |
| **CI Pipeline (`.github/workflows/ci.yml`)** | Configured (Python + TS + ESLint + Node tests + Next build) | **No** (unpushed local file) | **No** |
| **Database, Auth Provider, File Storage, Ingestion Infra, Deployment** | **Deferred to Stage 7** (pending founder provider selection) | **No** | **No** |

## Three-Tier Separation

```
Layer 1: Deterministic Physics & Decision Core (scientific/)
   └─ Steps 1–6 (IEC/IEEE equations) -> M1–M7 Anomaly Screening -> Step 8 Decision Rules (J1–J5)
Layer 2: Provider-Independent Operational Backend (lib/, services/, app/api/, scientific/api/)
   └─ Security Headers, CSRF, RBAC, Tenant Scoping, Pagination, Bounded Rate Limiter,
      Workflow State Machines, Locked Deterministic AI Explanations, Bridge Client
Layer 3: Customer-Facing UI (app/, components/)
   └─ Responsive App Router pages with explicit MEASURED / CALCULATED / MODELED / INFERRED / UNKNOWN
      labels, honest empty/unavailable states, and zero fabricated telemetry
```

See [stage6_readiness.md](file:///c:/Users/vishn/Desktop/Resume-building/gridpulse/docs/architecture/stage6_readiness.md) for full API contracts, benchmarks, deferred items, and Stage 7 integration points.
