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
    | 'ai_explanation';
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
  groqConfigured: boolean;
  geminiConfigured: boolean;
  scientificServiceConfigured: boolean;
}): IntegrationDescriptor[] {
  return [
    {
      id: 'scientific_python_bridge',
      name: 'Python Scientific Engine Bridge (Steps 1–8)',
      category: 'scientific_engine',
      status: env.scientificServiceConfigured
        ? 'UNCONFIGURED_CREDENTIALS_REQUIRED'
        : 'INTERFACE_ONLY_NOT_CONNECTED',
      requiresCredentials: true,
      liveVerified: false,
      notes:
        'ScientificServiceHandler implemented & tested locally in Python. Optional FastAPI server requires fastapi/uvicorn installation and SCIENTIFIC_SERVICE_API_KEY.',
    },
    {
      id: 'supabase_storage_artifacts',
      name: 'Supabase Storage (Audit & Scientific Artifacts ONLY)',
      category: 'artifact_storage',
      status: 'UNCONFIGURED_CREDENTIALS_REQUIRED',
      requiresCredentials: true,
      liveVerified: false,
      notes: env.supabaseStorageConfigured
        ? 'Env values detected; live upload verification not yet executed.'
        : 'Server adapter implemented; requires real SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, and SUPABASE_STORAGE_BUCKET.',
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
