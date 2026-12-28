/**
 * GridPulse — External Integration Boundaries & Health Registry (Stage 5.8)
 *
 * Explicitly distinguishes:
 * - Implemented local/internal capabilities.
 * - Adapter/interface boundaries requiring credentials or external hardware/APIs.
 * Never claims a live external integration exists when only an interface is present.
 */

export type IntegrationStatusKind =
  | 'IMPLEMENTED_LOCAL'
  | 'INTERFACE_ONLY_NOT_CONNECTED'
  | 'UNCONFIGURED_CREDENTIALS_REQUIRED';

export interface IntegrationDescriptor {
  id: string;
  name: string;
  category:
    | 'scientific_engine'
    | 'artifact_storage'
    | 'auth_and_persistence'
    | 'telemetry_source'
    | 'cmms_work_orders'
    | 'ami_amisp'
    | 'data_export'
    | 'ai_explanation'
    | 'notifications';
  status: IntegrationStatusKind;
  requiresCredentials: boolean;
  liveVerified: false;
  notes: string;
}

export interface TelemetrySourceAdapter {
  readonly sourceId: string;
  readonly isConfigured: boolean;
  fetchBatch(params: {
    tenantId: string;
    assetId: string;
    startUtc: string;
    endUtc: string;
    idempotencyKey: string;
  }): Promise<{ ok: false; reason: string } | { ok: true; rawPayload: Record<string, unknown> }>;
}

export interface CmmsWorkOrderAdapter {
  readonly systemName: string;
  readonly isConfigured: boolean;
  createDraftReviewRequest(params: {
    tenantId: string;
    recommendationId: string;
    assetId: string;
    title: string;
    summary: string;
    idempotencyKey: string;
  }): Promise<{ created: false; reason: string }>;
}

export function getIntegrationInventory(env: {
  firebaseAdminConfigured: boolean;
  supabaseStorageConfigured: boolean;
  supabaseAuthConfigured?: boolean;
  telegramConfigured?: boolean;
  resendConfigured?: boolean;
  groqConfigured: boolean;
  geminiConfigured: boolean;
  scientificServiceConfigured: boolean;
}): IntegrationDescriptor[] {
  return [
    {
      id: 'scientific_python_bridge',
      name: 'Python Scientific Engine Bridge (Steps 1–8, Hugging Face Docker Space Target)',
      category: 'scientific_engine',
      status: env.scientificServiceConfigured
        ? 'UNCONFIGURED_CREDENTIALS_REQUIRED'
        : 'INTERFACE_ONLY_NOT_CONNECTED',
      requiresCredentials: true,
      liveVerified: false,
      notes:
        'ScientificServiceHandler & LiveIngestHandler (/v1/ingest) implemented & tested locally in Python. HF Docker Space artifacts prepared under deploy/hf_space/; live deployment & 48h sleep behavior not yet cloud-verified.',
    },
    {
      id: 'supabase_auth_postgres_rls',
      name: 'Supabase Auth, PostgreSQL & RLS (Founder-Approved Core Stack)',
      category: 'auth_and_persistence',
      status: 'UNCONFIGURED_CREDENTIALS_REQUIRED',
      requiresCredentials: true,
      liveVerified: false,
      notes: env.supabaseAuthConfigured
        ? 'Supabase Auth env values detected; live project verification and migrations not yet executed.'
        : 'REST auth adapter (lib/supabase/auth.ts) and idempotent SQL/RLS migrations (supabase/migrations/) prepared locally; requires real Supabase project credentials.',
    },
    {
      id: 'supabase_storage_artifacts',
      name: 'Supabase Storage (Private Buckets — Raw Files & Evidence)',
      category: 'artifact_storage',
      status: 'UNCONFIGURED_CREDENTIALS_REQUIRED',
      requiresCredentials: true,
      liveVerified: false,
      notes: env.supabaseStorageConfigured
        ? 'Env values detected; live upload verification not yet executed.'
        : 'Hardened private-bucket adapter with org/site path scoping, 50 MB cap, signed URLs, and SHA-256 read-back verification implemented; requires real credentials.',
    },
    {
      id: 'telegram_bot_alerts',
      name: 'Telegram Bot API Alerts (HIGH / URGENT)',
      category: 'notifications',
      status: 'UNCONFIGURED_CREDENTIALS_REQUIRED',
      requiresCredentials: true,
      liveVerified: false,
      notes: env.telegramConfigured
        ? 'Telegram env values detected; live send not yet verified.'
        : 'Adapter implemented (services/alerts/telegram.ts) with chat allowlist, dedupe, and 429 handling; requires bot token and user /start opt-in.',
    },
    {
      id: 'resend_email_notifications',
      name: 'Resend Email Alerts & Owner Summaries',
      category: 'notifications',
      status: 'UNCONFIGURED_CREDENTIALS_REQUIRED',
      requiresCredentials: true,
      liveVerified: false,
      notes: env.resendConfigured
        ? 'Resend env values detected; live send not yet verified.'
        : 'Adapter implemented (services/alerts/resend.ts) with HTML escaping, dedupe, and 429 handling; Free cap 100/day, 3,000/month.',
    },
    {
      id: 'firebase_auth_firestore',
      name: 'Firebase Auth & Cloud Firestore',
      category: 'auth_and_persistence',
      status: 'UNCONFIGURED_CREDENTIALS_REQUIRED',
      requiresCredentials: true,
      liveVerified: false,
      notes: env.firebaseAdminConfigured
        ? 'Env values detected; firebase-admin SDK not yet installed.'
        : 'RBAC, tenant scoping, and repository interface implemented; live auth/DB requires firebase-admin SDK and service-account credentials.',
    },
    {
      id: 'meter_scada_telemetry',
      name: 'Meter / SCADA Telemetry Ingestion Adapter',
      category: 'telemetry_source',
      status: 'INTERFACE_ONLY_NOT_CONNECTED',
      requiresCredentials: true,
      liveVerified: false,
      notes: 'Interface boundary only; requires customer meter/head-end API specs and credentials.',
    },
    {
      id: 'ami_amisp_headend',
      name: 'AMI / AMISP Head-End Integration',
      category: 'ami_amisp',
      status: 'INTERFACE_ONLY_NOT_CONNECTED',
      requiresCredentials: true,
      liveVerified: false,
      notes: 'Interface boundary only; requires AMISP partner API and security onboarding.',
    },
    {
      id: 'cmms_work_orders',
      name: 'CMMS / Work-Order Platform Connector',
      category: 'cmms_work_orders',
      status: 'INTERFACE_ONLY_NOT_CONNECTED',
      requiresCredentials: true,
      liveVerified: false,
      notes: 'Draft review interface only; never creates live work orders automatically.',
    },
    {
      id: 'customer_data_export',
      name: 'Customer Data Export (JSON Compact / Paginated)',
      category: 'data_export',
      status: 'IMPLEMENTED_LOCAL',
      requiresCredentials: false,
      liveVerified: false,
      notes: 'Strict RFC 8259 JSON serialization and SHA-256 pagination implemented locally.',
    },
    {
      id: 'llm_explanation_layer',
      name: 'Bounded Grounded AI Explanation (Groq / Gemini)',
      category: 'ai_explanation',
      status:
        env.groqConfigured || env.geminiConfigured
          ? 'UNCONFIGURED_CREDENTIALS_REQUIRED'
          : 'IMPLEMENTED_LOCAL',
      requiresCredentials: true,
      liveVerified: false,
      notes:
        'Deterministic template fallback runs locally with zero LLM calls; live Groq/Gemini calls gated behind explicit API keys and safety checks.',
    },
  ];
}
