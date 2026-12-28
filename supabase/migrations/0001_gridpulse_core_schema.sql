-- ==============================================================================
-- GridPulse — Stage 9 Core PostgreSQL Schema (Supabase PostgreSQL)
-- File: supabase/migrations/0001_gridpulse_core_schema.sql
--
-- STATUS:
--   Statically authored and NOT yet applied to a live Supabase project.
--   Do NOT run destructive DDL without Founder approval and backup verification.
--
-- IDEMPOTENCY:
--   Uses CREATE TABLE IF NOT EXISTS, CREATE INDEX IF NOT EXISTS, and guarded
--   DO blocks so repeated runs in a clean or already-migrated schema are safe.
--
-- FREE-TIER (500 MB) STORAGE & RETENTION EVALUATION:
--   - Supabase Free plan limits PostgreSQL database size to 500 MB per project
--     and does NOT provide automatic backups or PITR.
--   - telemetry_readings is the dominant growth table. Exact row capacity depends
--     on TOAST compression, index bloat, dead tuples, and measurement payloads
--     and must be measured on real ingested data (do NOT assume fixed row counts).
--   - Recommended operational policy: keep high-frequency raw files in Supabase
--     Storage (1 GB private bucket), retain compact aggregated/validated readings
--     in telemetry_readings, monitor pg_database_size(current_database()), and
--     archive older partitions/batches offline before approaching 70% of 500 MB.
-- ==============================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ------------------------------------------------------------------------------
-- 1. Organizations & Memberships (Multi-Tenant Root)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.organizations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
  name text NOT NULL CHECK (length(trim(name)) > 0),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'archived')),
  is_synthetic boolean NOT NULL DEFAULT false,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.organization_members (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations(id) ON DELETE RESTRICT,
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  role text NOT NULL CHECK (
    role IN ('PLATFORM_ADMIN', 'TENANT_ADMIN', 'ENGINEER', 'READ_ONLY')
  ),
  site_role text NOT NULL CHECK (
    site_role IN ('platform_admin', 'site_admin', 'viewer')
  ),
  active boolean NOT NULL DEFAULT true,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_org_members_user
  ON public.organization_members (user_id)
  WHERE active = true;

-- ------------------------------------------------------------------------------
-- 2. Sites & Site-Scoped Memberships
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.sites (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES public.organizations(id) ON DELETE RESTRICT,
  code text NOT NULL CHECK (code ~ '^[A-Za-z0-9._-]{1,64}$'),
  name text NOT NULL CHECK (length(trim(name)) > 0),
  region text,
  nominal_frequency_hz double precision CHECK (nominal_frequency_hz IN (50.0, 60.0)),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive', 'archived')),
  is_synthetic boolean NOT NULL DEFAULT false,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, code),
  UNIQUE (id, organization_id)
);

CREATE TABLE IF NOT EXISTS public.site_memberships (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  site_role text NOT NULL CHECK (site_role IN ('platform_admin', 'site_admin', 'viewer')),
  active boolean NOT NULL DEFAULT true,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (site_id, user_id),
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_site_memberships_user
  ON public.site_memberships (user_id, site_id)
  WHERE active = true;

-- ------------------------------------------------------------------------------
-- 3. Transformers & Asset Configurations
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.transformers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  asset_code text NOT NULL CHECK (asset_code ~ '^[A-Za-z0-9._-]{1,128}$'),
  display_name text NOT NULL CHECK (length(trim(display_name)) > 0),
  substation_id text,
  feeder_id text,
  rated_power_kva double precision CHECK (rated_power_kva IS NULL OR rated_power_kva > 0),
  primary_voltage_v double precision CHECK (primary_voltage_v IS NULL OR primary_voltage_v > 0),
  secondary_voltage_v double precision CHECK (secondary_voltage_v IS NULL OR secondary_voltage_v > 0),
  phases integer CHECK (phases IS NULL OR phases IN (1, 3)),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'decommissioned', 'archived')),
  is_synthetic boolean NOT NULL DEFAULT false,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, asset_code),
  UNIQUE (id, organization_id, site_id),
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS public.transformer_configs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid NOT NULL,
  config_version integer NOT NULL CHECK (config_version >= 1),
  config_digest text NOT NULL CHECK (config_digest ~ '^[a-f0-9]{64}$'),
  ct_ratio double precision CHECK (ct_ratio IS NULL OR ct_ratio > 0),
  pt_ratio double precision CHECK (pt_ratio IS NULL OR pt_ratio > 0),
  asset_spec jsonb NOT NULL,
  operational_limits jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_by uuid REFERENCES auth.users(id),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (transformer_id, config_version),
  FOREIGN KEY (transformer_id, organization_id, site_id)
    REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT
);

-- ------------------------------------------------------------------------------
-- 4. Ingestion API Keys (SHA-256 HASH ONLY — NEVER STORE PLAINTEXT KEYS)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ingestion_api_keys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  key_prefix text NOT NULL CHECK (length(key_prefix) BETWEEN 6 AND 16),
  key_hash_sha256 text NOT NULL UNIQUE CHECK (key_hash_sha256 ~ '^[a-f0-9]{64}$'),
  label text NOT NULL CHECK (length(trim(label)) > 0),
  scopes text[] NOT NULL DEFAULT ARRAY['telemetry:ingest']::text[],
  expires_at_utc timestamptz,
  revoked_at_utc timestamptz,
  last_used_at_utc timestamptz,
  created_by uuid REFERENCES auth.users(id),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_ingestion_keys_active
  ON public.ingestion_api_keys (site_id)
  WHERE revoked_at_utc IS NULL;

-- ------------------------------------------------------------------------------
-- 5. Raw Files & Evidence Metadata (Private Supabase Storage Buckets)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.raw_files (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid,
  bucket_name text NOT NULL CHECK (length(trim(bucket_name)) > 0),
  object_path text NOT NULL CHECK (object_path !~ '\.\.' AND length(trim(object_path)) > 0),
  content_type text NOT NULL,
  byte_length bigint NOT NULL CHECK (byte_length > 0 AND byte_length <= 52428800),
  sha256_hex text NOT NULL CHECK (sha256_hex ~ '^[a-f0-9]{64}$'),
  read_back_verified boolean NOT NULL DEFAULT false,
  evidence text NOT NULL DEFAULT 'UNKNOWN' CHECK (
    evidence IN ('MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN')
  ),
  is_synthetic boolean NOT NULL DEFAULT false,
  uploaded_by uuid REFERENCES auth.users(id),
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (bucket_name, object_path),
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT
);

-- ------------------------------------------------------------------------------
-- 6. Telemetry Time-Series Readings (SI Units, UTC, Evidence & Lineage)
--    Partitioning note: Start as standard indexed heap table during small pilot
--    validation; evaluate monthly range partitioning on recorded_at_utc when
--    database size exceeds ~150 MB (30% of Free 500 MB cap) to allow fast
--    archive-and-drop retention without VACUUM FULL stalls.
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.telemetry_readings (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid NOT NULL,
  recorded_at_utc timestamptz NOT NULL,
  ingested_at_utc timestamptz NOT NULL DEFAULT now(),
  idempotency_key text,
  channel_name text NOT NULL CHECK (length(trim(channel_name)) > 0),
  numeric_value double precision NOT NULL,
  unit text NOT NULL CHECK (length(trim(unit)) > 0),
  evidence text NOT NULL CHECK (
    evidence IN ('MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN')
  ),
  quality_flag text NOT NULL DEFAULT 'GOOD' CHECK (
    quality_flag IN ('GOOD', 'SUSPECT', 'BAD', 'MISSING', 'UNKNOWN')
  ),
  sensor_id text,
  source_measurement_ref text,
  raw_file_id uuid REFERENCES public.raw_files(id) ON DELETE SET NULL,
  raw_source_sha256 text CHECK (raw_source_sha256 IS NULL OR raw_source_sha256 ~ '^[a-f0-9]{64}$'),
  is_synthetic boolean NOT NULL DEFAULT false,
  FOREIGN KEY (transformer_id, organization_id, site_id)
    REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_telemetry_transformer_time
  ON public.telemetry_readings (transformer_id, recorded_at_utc DESC);

CREATE INDEX IF NOT EXISTS idx_telemetry_org_site_time
  ON public.telemetry_readings (organization_id, site_id, recorded_at_utc DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_telemetry_site_idempotency_channel
  ON public.telemetry_readings (site_id, idempotency_key, channel_name, recorded_at_utc)
  WHERE idempotency_key IS NOT NULL;

-- ------------------------------------------------------------------------------
-- 7. Scientific Anomaly Findings
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.anomaly_findings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid NOT NULL,
  run_id text NOT NULL,
  config_digest text CHECK (config_digest IS NULL OR config_digest ~ '^[a-f0-9]{64}$'),
  detector_id text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('INFO', 'WARNING', 'CRITICAL')),
  quality text NOT NULL,
  evidence text NOT NULL CHECK (
    evidence IN ('MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN')
  ),
  event_start_utc timestamptz NOT NULL,
  event_end_utc timestamptz,
  source_measurement_refs text[] NOT NULL DEFAULT ARRAY[]::text[],
  summary_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  is_synthetic boolean NOT NULL DEFAULT false,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (transformer_id, organization_id, site_id)
    REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_anomaly_org_transformer_time
  ON public.anomaly_findings (organization_id, transformer_id, event_start_utc DESC);

-- ------------------------------------------------------------------------------
-- 8. Decision Assessments (Human-in-the-Loop Operational Support)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.decision_assessments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid NOT NULL,
  recommendation_key text NOT NULL,
  run_id text NOT NULL,
  policy_id text NOT NULL,
  policy_digest text NOT NULL,
  rule_id text NOT NULL,
  rule_version text NOT NULL,
  action_type text NOT NULL,
  priority text NOT NULL CHECK (priority IN ('INFO', 'LOW', 'MEDIUM', 'HIGH', 'URGENT')),
  title text NOT NULL,
  explanation text NOT NULL,
  evidence text NOT NULL CHECK (
    evidence IN ('MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN')
  ),
  quality text NOT NULL,
  requires_human_review boolean NOT NULL DEFAULT true CHECK (requires_human_review = true),
  workflow_state text NOT NULL DEFAULT 'NEW' CHECK (
    workflow_state IN ('NEW', 'ACKNOWLEDGED', 'IN_REVIEW', 'PLANNED', 'RESOLVED', 'DISMISSED')
  ),
  workflow_version integer NOT NULL DEFAULT 1 CHECK (workflow_version >= 1),
  assignee_user_id uuid REFERENCES auth.users(id),
  source_event_ids text[] NOT NULL DEFAULT ARRAY[]::text[],
  source_measurement_refs text[] NOT NULL DEFAULT ARRAY[]::text[],
  limitations text[] NOT NULL DEFAULT ARRAY[]::text[],
  is_synthetic boolean NOT NULL DEFAULT false,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  updated_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, recommendation_key),
  FOREIGN KEY (transformer_id, organization_id, site_id)
    REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT
);

-- ------------------------------------------------------------------------------
-- 9. Alerts & Notification Deliveries
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.alerts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid NOT NULL,
  decision_assessment_id uuid REFERENCES public.decision_assessments(id) ON DELETE SET NULL,
  dedupe_key text NOT NULL,
  priority text NOT NULL CHECK (priority IN ('INFO', 'LOW', 'MEDIUM', 'HIGH', 'URGENT')),
  status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'SUPPRESSED')),
  title text NOT NULL,
  summary text NOT NULL,
  evidence text NOT NULL CHECK (
    evidence IN ('MEASURED', 'CALCULATED', 'MODELED', 'INFERRED', 'UNKNOWN')
  ),
  is_synthetic boolean NOT NULL DEFAULT false,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  resolved_at_utc timestamptz,
  UNIQUE (organization_id, dedupe_key),
  FOREIGN KEY (transformer_id, organization_id, site_id)
    REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS public.notification_deliveries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  alert_id uuid REFERENCES public.alerts(id) ON DELETE SET NULL,
  channel text NOT NULL CHECK (channel IN ('telegram', 'resend_email')),
  dedupe_key text NOT NULL,
  recipient_ref text NOT NULL,
  delivered boolean NOT NULL DEFAULT false,
  provider_message_id text,
  http_status integer,
  error_code text,
  attempted_at_utc timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, channel, dedupe_key),
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT
);

-- ------------------------------------------------------------------------------
-- 10. Engineering Reports
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.reports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  transformer_id uuid,
  run_id text,
  report_type text NOT NULL,
  schema_version text NOT NULL,
  storage_file_id uuid REFERENCES public.raw_files(id) ON DELETE SET NULL,
  sha256_hex text CHECK (sha256_hex IS NULL OR sha256_hex ~ '^[a-f0-9]{64}$'),
  generated_at_utc timestamptz NOT NULL DEFAULT now(),
  is_synthetic boolean NOT NULL DEFAULT false,
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT
);

-- ------------------------------------------------------------------------------
-- 11. Append-Only Audit Logs
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.audit_logs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  organization_id uuid NOT NULL REFERENCES public.organizations(id) ON DELETE RESTRICT,
  site_id uuid,
  actor_user_id uuid,
  actor_role text NOT NULL,
  action text NOT NULL CHECK (length(trim(action)) > 0),
  target_type text NOT NULL,
  target_id text NOT NULL,
  request_id text,
  details jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at_utc timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_org_time
  ON public.audit_logs (organization_id, created_at_utc DESC);
