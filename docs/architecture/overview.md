# GridPulse Architecture Overview

## Status Demarcation

- **CURRENT (Stage 5.9 — Local Foundation Implemented; Cloud Providers Unconfigured)**:
  - Layer 1 (`scientific/`): Steps 1–7 scientific & anomaly engines (M1–M7), deterministic pipeline orchestrator, compact JSON serialization with `CRITICAL`-event pagination, **plus** Step 8 asset-agnostic `DecisionSupportEngine`, `TransformerRuleAdapter`, explicit `DecisionPolicyConfig`, categorical priorities (**J1**), opt-in `ScientificPipelineResult.decision_assessment`, and SHA-256 recommendation pagination.
  - Layer 2 (`scientific/api/`, `lib/`, `services/`, `app/api/`): `ScientificServiceHandler` (optional FastAPI factory — `fastapi`/`uvicorn` not installed), immutable create-only + read-back-verified `AuditArtifactStore` adapters (local verified + Supabase REST adapter), RBAC, tenant isolation, HMAC session verification, fail-closed Firebase Admin boundary (`liveAuthReady=false`), non-persistent `InMemoryOperationalRepository`, controlled workflow lifecycle (`services/alerts/workflow.ts`), bounded Groq + Gemini grounded AI explanation layer with deterministic fallback, and integration boundary registry.
  - Layer 3 (`app/`, `components/`): Next.js 16 operational pages (`/`, `/dashboard`, `/assets`, `/alerts`, `/login`) with server-component auth guards, state-aware workflow controls, light/navy/purple industrial theme, and zero fabricated customer data.
- **UNCONFIGURED / FUTURE (Requires Credentials, Packages, or Field Data)**:
  - Live Firebase Authentication & Firestore persistence (`firebase`/`firebase-admin` SDKs and `.env.local` credentials absent), live Supabase Storage verification, live Groq/Gemini API verification, FastAPI runtime serving, Vitest/Playwright suites, distributed rate limiting, real AMI/SCADA/CMMS connectors, M8 ML detectors, and calibrated field validation.

## Component Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    Presentation Layer                        │
│   Next.js 16 (React 19, TypeScript, Tailwind CSS, shadcn)    │
│   [CURRENT: Operational Pages | PLANNED: Charts/E2E]           │
└──────────────┬───────────────────────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────┐ ┌─────────────▼───────────────┐
│     Authentication & Data    │ │      File Storage ONLY      │
│   Firebase Auth & Firestore  │ │      Supabase Storage       │
│ [BOUNDARY: Unconfigured]     │ │ [ADAPTER: Unconfigured]     │
└──────────────┬───────────────┘ └─────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────────────────────▼───────────────┐
│               Service Orchestration Layer                    │
│   Next.js Server Actions & API Route Handlers                │
│  [CURRENT: API Routes + Workflow | In-Memory Store]          │
└──────────────┬───────────────────────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────┐ ┌─────────────▼───────────────┐
│     Grounded AI Inference    │ │   Python Scientific Engine  │
│         Groq & Gemini        │ │   NumPy, Pandas, SciPy,     │
│   (Synthesis & Explanation)  │ │   scikit-learn (FastAPI)    │
│[CURRENT: Groq+Gemini+Fallback]│ │[CURRENT: Local | Bridge Opt.]│
└──────────────────────────────┘ └─────────────────────────────┘
```

## System Responsibilities

1. **Frontend / UI**: Presentation, visualization (Recharts), tabular data interaction (TanStack Table), and user role enforcement. No heavy numerical or electrical engineering calculations are performed on the client.
2. **Persistence**: Firebase Firestore stores asset definitions, operational logs, and alarm states. Supabase Storage stores high-density interval telemetry files, raw CSV/JSON dumps, and generated PDF reports.
3. **Scientific Engine**: Executes pure mathematical, physical, and statistical computations. Fully decoupled from web framework concerns.
4. **AI Inference**: Provides human-readable diagnostic interpretation and executive briefings grounded strictly in validated scientific outputs.
