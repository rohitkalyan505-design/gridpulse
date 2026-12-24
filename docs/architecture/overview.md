# GridPulse Architecture Overview

## Status Demarcation

- **CURRENT (Phase 1 & Phase 2 Steps 1–6)**: Development Foundation and Deterministic Scientific Engine Modules (hardened through Stage 3.6):
  - Next.js 16 App Router, TypeScript, Tailwind CSS, shadcn/ui, Prettier, ESLint, Python 3.12 scientific virtual environment (`.venv`), repository scaffolding, and security baseline templates.
  - Shared Scientific Contracts (`scientific/contracts/`), Raw Telemetry Ingestion Parser (`scientific/ingestion/`), Data Validation Engine (`scientific/validation/`), Deterministic Electrical Calculations (`scientific/features/calculations.py`, `engine.py`), Transformer Loading & Overload Analytics (`scientific/features/loading.py`), IEEE/IEC Thermal & Aging Engine (`scientific/thermal/`), and Phase Imbalance / Symmetrical Components / Derating Engine (`scientific/imbalance/`).
- **PLANNED (Phase 2 Steps 7–8 & Pipeline Orchestration)**: Statistical anomaly detection (`scientific/anomaly/` currently contracts only), decision intelligence (`scientific/decisions/` currently contracts only), and end-to-end Steps 1–6 pipeline orchestration.
- **PLANNED (Phase 3)**: Core Services & Infrastructure (Firebase Auth, Firestore asset graph, Supabase Storage client, Groq/Gemini synthesis, FastAPI service bridge, and application security hardening).
- **FUTURE (Phase 4+)**: Customer Intelligence Interfaces (executive dashboards, high-resolution load profiles, automated utility reporting, enterprise DISCOM integrations, and field validation).

## Component Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    Presentation Layer                        │
│   Next.js 16 (React 19, TypeScript, Tailwind CSS, shadcn)    │
│   [CURRENT: Scaffolding | PLANNED: UI / Dashboard]           │
└──────────────┬───────────────────────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────┐ ┌─────────────▼───────────────┐
│     Authentication & Data    │ │      File Storage ONLY      │
│   Firebase Auth & Firestore  │ │      Supabase Storage       │
│         [PLANNED]            │ │          [PLANNED]          │
└──────────────┬───────────────┘ └─────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────────────────────▼───────────────┐
│               Service Orchestration Layer                    │
│   Next.js Server Actions & API Route Handlers                │
│         [PLANNED]                                            │
└──────────────┬───────────────────────────────┬───────────────┘
               │                               │
┌──────────────▼───────────────┐ ┌─────────────▼───────────────┐
│     Grounded AI Inference    │ │   Python Scientific Engine  │
│         Groq & Gemini        │ │   NumPy, Pandas, SciPy,     │
│   (Synthesis & Explanation)  │ │   scikit-learn (FastAPI)    │
│         [PLANNED]            │ │   [CURRENT: Env | PLANNED]  │
└──────────────────────────────┘ └─────────────────────────────┘
```

## System Responsibilities

1. **Frontend / UI**: Presentation, visualization (Recharts), tabular data interaction (TanStack Table), and user role enforcement. No heavy numerical or electrical engineering calculations are performed on the client.
2. **Persistence**: Firebase Firestore stores asset definitions, operational logs, and alarm states. Supabase Storage stores high-density interval telemetry files, raw CSV/JSON dumps, and generated PDF reports.
3. **Scientific Engine**: Executes pure mathematical, physical, and statistical computations. Fully decoupled from web framework concerns.
4. **AI Inference**: Provides human-readable diagnostic interpretation and executive briefings grounded strictly in validated scientific outputs.
