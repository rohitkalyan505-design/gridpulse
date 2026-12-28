-- ==============================================================================
-- GridPulse — Stage 9 Forward-Only Security Hardening Migration
-- File: supabase/migrations/0003_stage9_security_hardening.sql
--
-- STATUS:
--   Statically authored; NOT applied to any live Supabase database.
--   Requires Founder review and staging verification before production use.
--
-- REMEDIATES:
--   S9-RLS-01 (HIGH):   Eliminates TENANT_ADMIN -> PLATFORM_ADMIN escalation
--                       via dedicated service-role-only public.platform_admins.
--   S9-RLS-02 (MEDIUM): Column-level immutability triggers, tenant-key mutation
--                       locks, and explicit DELETE revocations.
--   S9-RLS-03 (MEDIUM): Server-derived audit_logs.actor_role, site_id ownership
--                       FK, and explicit append-only trigger + REVOKE.
--   S9-RLS-04 (MEDIUM): Composite tenant foreign keys on nullable references.
--   S9-RLS-05 (MEDIUM): Guarded storage.objects private-bucket RLS policies.
--   S9-RLS-06 (LOW):    role <-> site_role consistency CHECK constraint.
--   S9-RLS-07 (LOW):    Restrict org_members SELECT from site_admin.
--   S9-ING-01 (HIGH):   Adds public.ingestion_idempotency_keys (atomic dedupe).
--   S9-AUTH-01 (MED):   Adds public.revoked_sessions (durable jti revocation).
--
-- TRUSTED SERVICE-ROLE OPERATIONS (Documented Explicitly):
--   Service role bypasses RLS by design in Supabase. ONLY trusted server-side
--   backend processes may hold SUPABASE_SERVICE_ROLE_KEY for:
--     1. Provisioning / revoking rows in public.platform_admins.
--     2. Looking up hashed keys in public.ingestion_api_keys.
--     3. Writing atomic records in public.ingestion_idempotency_keys.
--     4. Recording / checking revoked JWT IDs in public.revoked_sessions.
--     5. Writing server-verified scientific outputs, alerts, and reports.
--     6. Issuing signed Storage URLs ONLY after server-side RBAC/tenant checks.
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- 1. S9-RLS-01: Dedicated Platform Admin Trust Anchor (Service-Role Only)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.platform_admins (
  user_id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  active boolean NOT NULL DEFAULT true,
  granted_by text NOT NULL CHECK (length(trim(granted_by)) > 0),
  notes text,
  granted_at_utc timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.platform_admins ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.platform_admins FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS platform_admins_deny_clients ON public.platform_admins;
CREATE POLICY platform_admins_deny_clients ON public.platform_admins
  FOR ALL TO anon, authenticated
  USING (false)
  WITH CHECK (false);

REVOKE ALL ON TABLE public.platform_admins FROM anon, authenticated;

-- Replace gp_is_platform_admin(): reads ONLY public.platform_admins (never
-- tenant-writable public.organization_members or JWT user_metadata!).
CREATE OR REPLACE FUNCTION public.gp_is_platform_admin()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM public.platform_admins pa
    WHERE pa.user_id = auth.uid()
      AND pa.active = true
  );
$$;

-- Replace gp_has_org_access(): NEVER treat site_role='platform_admin' inside
-- tenant-scoped organization_members as platform privilege.
CREATE OR REPLACE FUNCTION public.gp_has_org_access(
  target_org_id uuid,
  allowed_roles text[]
)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT
    public.gp_is_platform_admin()
    OR EXISTS (
      SELECT 1
      FROM public.organization_members m
      WHERE m.organization_id = target_org_id
        AND m.user_id = auth.uid()
        AND m.active = true
        AND m.role <> 'PLATFORM_ADMIN'
        AND m.site_role <> 'platform_admin'
        AND (m.role = ANY (allowed_roles) OR m.site_role = ANY (allowed_roles))
    );
$$;

REVOKE ALL ON FUNCTION public.gp_is_platform_admin() FROM PUBLIC, anon;
REVOKE ALL ON FUNCTION public.gp_has_org_access(uuid, text[]) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.gp_is_platform_admin() TO authenticated;
GRANT EXECUTE ON FUNCTION public.gp_has_org_access(uuid, text[]) TO authenticated;

-- ------------------------------------------------------------------------------
-- 2. S9-RLS-06: Enforce role <-> site_role Pairing Consistency
-- ------------------------------------------------------------------------------
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'chk_org_members_role_pair'
  ) THEN
    ALTER TABLE public.organization_members
      ADD CONSTRAINT chk_org_members_role_pair CHECK (
        (role = 'PLATFORM_ADMIN' AND site_role = 'platform_admin')
        OR (role = 'TENANT_ADMIN' AND site_role = 'site_admin')
        OR (role = 'ENGINEER' AND site_role = 'site_admin')
        OR (role = 'READ_ONLY' AND site_role = 'viewer')
      );
  END IF;
END $$;

-- ------------------------------------------------------------------------------
-- 3. S9-RLS-01 & S9-RLS-07: Lock Down organization_members & site_memberships
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS org_members_select_self_or_admin ON public.organization_members;
CREATE POLICY org_members_select_self_or_admin ON public.organization_members
  FOR SELECT TO authenticated
  USING (
    user_id = auth.uid()
    OR public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

DROP POLICY IF EXISTS org_members_write_admin ON public.organization_members;
DROP POLICY IF EXISTS org_members_insert_tenant_admin ON public.organization_members;
CREATE POLICY org_members_insert_tenant_admin ON public.organization_members
  FOR INSERT TO authenticated
  WITH CHECK (
    role IN ('TENANT_ADMIN', 'ENGINEER', 'READ_ONLY')
    AND site_role IN ('site_admin', 'viewer')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

DROP POLICY IF EXISTS org_members_update_tenant_admin ON public.organization_members;
CREATE POLICY org_members_update_tenant_admin ON public.organization_members
  FOR UPDATE TO authenticated
  USING (
    role IN ('TENANT_ADMIN', 'ENGINEER', 'READ_ONLY')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  )
  WITH CHECK (
    role IN ('TENANT_ADMIN', 'ENGINEER', 'READ_ONLY')
    AND site_role IN ('site_admin', 'viewer')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

DROP POLICY IF EXISTS org_members_delete_tenant_admin ON public.organization_members;
CREATE POLICY org_members_delete_tenant_admin ON public.organization_members
  FOR DELETE TO authenticated
  USING (
    role IN ('TENANT_ADMIN', 'ENGINEER', 'READ_ONLY')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

DROP POLICY IF EXISTS site_memberships_write_admin ON public.site_memberships;
DROP POLICY IF EXISTS site_memberships_insert_admin ON public.site_memberships;
CREATE POLICY site_memberships_insert_admin ON public.site_memberships
  FOR INSERT TO authenticated
  WITH CHECK (
    site_role IN ('site_admin', 'viewer')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

DROP POLICY IF EXISTS site_memberships_update_admin ON public.site_memberships;
CREATE POLICY site_memberships_update_admin ON public.site_memberships
  FOR UPDATE TO authenticated
  USING (
    site_role IN ('site_admin', 'viewer')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  )
  WITH CHECK (
    site_role IN ('site_admin', 'viewer')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

DROP POLICY IF EXISTS site_memberships_delete_admin ON public.site_memberships;
CREATE POLICY site_memberships_delete_admin ON public.site_memberships
  FOR DELETE TO authenticated
  USING (
    site_role IN ('site_admin', 'viewer')
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN'])
  );

-- ------------------------------------------------------------------------------
-- 4. S9-RLS-02: Prevent Tenant-Key Reassignment & Scientific Field Mutation
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.gp_prevent_org_id_change()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF NEW.organization_id IS DISTINCT FROM OLD.organization_id THEN
    RAISE EXCEPTION 'organization_id is immutable on %', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.gp_prevent_org_site_change()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF NEW.organization_id IS DISTINCT FROM OLD.organization_id THEN
    RAISE EXCEPTION 'organization_id is immutable on %', TG_TABLE_NAME;
  END IF;
  IF NEW.site_id IS DISTINCT FROM OLD.site_id THEN
    RAISE EXCEPTION 'site_id is immutable on %', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.gp_protect_decision_scientific_fields()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF auth.uid() IS NOT NULL AND NOT public.gp_is_platform_admin() THEN
    IF NEW.transformer_id IS DISTINCT FROM OLD.transformer_id
      OR NEW.recommendation_key IS DISTINCT FROM OLD.recommendation_key
      OR NEW.run_id IS DISTINCT FROM OLD.run_id
      OR NEW.policy_id IS DISTINCT FROM OLD.policy_id
      OR NEW.policy_digest IS DISTINCT FROM OLD.policy_digest
      OR NEW.rule_id IS DISTINCT FROM OLD.rule_id
      OR NEW.rule_version IS DISTINCT FROM OLD.rule_version
      OR NEW.action_type IS DISTINCT FROM OLD.action_type
      OR NEW.priority IS DISTINCT FROM OLD.priority
      OR NEW.title IS DISTINCT FROM OLD.title
      OR NEW.explanation IS DISTINCT FROM OLD.explanation
      OR NEW.evidence IS DISTINCT FROM OLD.evidence
      OR NEW.quality IS DISTINCT FROM OLD.quality
      OR NEW.requires_human_review IS DISTINCT FROM OLD.requires_human_review
      OR NEW.source_event_ids IS DISTINCT FROM OLD.source_event_ids
      OR NEW.source_measurement_refs IS DISTINCT FROM OLD.source_measurement_refs
      OR NEW.limitations IS DISTINCT FROM OLD.limitations
      OR NEW.is_synthetic IS DISTINCT FROM OLD.is_synthetic
      OR NEW.created_at_utc IS DISTINCT FROM OLD.created_at_utc
    THEN
      RAISE EXCEPTION 'Scientific and provenance fields on decision_assessments are immutable.';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.gp_protect_alert_scientific_fields()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF auth.uid() IS NOT NULL AND NOT public.gp_is_platform_admin() THEN
    IF NEW.transformer_id IS DISTINCT FROM OLD.transformer_id
      OR NEW.decision_assessment_id IS DISTINCT FROM OLD.decision_assessment_id
      OR NEW.dedupe_key IS DISTINCT FROM OLD.dedupe_key
      OR NEW.priority IS DISTINCT FROM OLD.priority
      OR NEW.title IS DISTINCT FROM OLD.title
      OR NEW.summary IS DISTINCT FROM OLD.summary
      OR NEW.evidence IS DISTINCT FROM OLD.evidence
      OR NEW.is_synthetic IS DISTINCT FROM OLD.is_synthetic
      OR NEW.created_at_utc IS DISTINCT FROM OLD.created_at_utc
    THEN
      RAISE EXCEPTION 'Scientific and severity fields on alerts are immutable.';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_org_members_immutable_org ON public.organization_members;
CREATE TRIGGER trg_org_members_immutable_org
  BEFORE UPDATE ON public.organization_members
  FOR EACH ROW EXECUTE FUNCTION public.gp_prevent_org_id_change();

DROP TRIGGER IF EXISTS trg_sites_immutable_org ON public.sites;
CREATE TRIGGER trg_sites_immutable_org
  BEFORE UPDATE ON public.sites
  FOR EACH ROW EXECUTE FUNCTION public.gp_prevent_org_id_change();

DROP TRIGGER IF EXISTS trg_site_memberships_immutable_scope ON public.site_memberships;
CREATE TRIGGER trg_site_memberships_immutable_scope
  BEFORE UPDATE ON public.site_memberships
  FOR EACH ROW EXECUTE FUNCTION public.gp_prevent_org_site_change();

DROP TRIGGER IF EXISTS trg_transformers_immutable_scope ON public.transformers;
CREATE TRIGGER trg_transformers_immutable_scope
  BEFORE UPDATE ON public.transformers
  FOR EACH ROW EXECUTE FUNCTION public.gp_prevent_org_site_change();

DROP TRIGGER IF EXISTS trg_decisions_immutable_scope ON public.decision_assessments;
CREATE TRIGGER trg_decisions_immutable_scope
  BEFORE UPDATE ON public.decision_assessments
  FOR EACH ROW EXECUTE FUNCTION public.gp_prevent_org_site_change();

DROP TRIGGER IF EXISTS trg_decisions_protect_sci ON public.decision_assessments;
CREATE TRIGGER trg_decisions_protect_sci
  BEFORE UPDATE ON public.decision_assessments
  FOR EACH ROW EXECUTE FUNCTION public.gp_protect_decision_scientific_fields();

DROP TRIGGER IF EXISTS trg_alerts_immutable_scope ON public.alerts;
CREATE TRIGGER trg_alerts_immutable_scope
  BEFORE UPDATE ON public.alerts
  FOR EACH ROW EXECUTE FUNCTION public.gp_prevent_org_site_change();

DROP TRIGGER IF EXISTS trg_alerts_protect_sci ON public.alerts;
CREATE TRIGGER trg_alerts_protect_sci
  BEFORE UPDATE ON public.alerts
  FOR EACH ROW EXECUTE FUNCTION public.gp_protect_alert_scientific_fields();

-- Replace FOR ALL policies on sites & transformers to disallow client DELETE
DROP POLICY IF EXISTS sites_write_admin ON public.sites;
DROP POLICY IF EXISTS sites_insert_admin ON public.sites;
CREATE POLICY sites_insert_admin ON public.sites
  FOR INSERT TO authenticated
  WITH CHECK (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']));
DROP POLICY IF EXISTS sites_update_admin ON public.sites;
CREATE POLICY sites_update_admin ON public.sites
  FOR UPDATE TO authenticated
  USING (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']))
  WITH CHECK (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']));

DROP POLICY IF EXISTS transformers_write_admin ON public.transformers;
DROP POLICY IF EXISTS transformers_insert_admin ON public.transformers;
CREATE POLICY transformers_insert_admin ON public.transformers
  FOR INSERT TO authenticated
  WITH CHECK (public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin']));
DROP POLICY IF EXISTS transformers_update_admin ON public.transformers;
CREATE POLICY transformers_update_admin ON public.transformers
  FOR UPDATE TO authenticated
  USING (public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin']))
  WITH CHECK (public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin']));

-- Explicit privilege revocations for hard DELETE on historical/core tables
REVOKE DELETE ON TABLE
  public.organizations,
  public.sites,
  public.transformers,
  public.transformer_configs,
  public.raw_files,
  public.telemetry_readings,
  public.anomaly_findings,
  public.decision_assessments,
  public.alerts,
  public.notification_deliveries,
  public.reports,
  public.audit_logs
FROM anon, authenticated;

-- ------------------------------------------------------------------------------
-- 5. S9-RLS-03: Server-Derived audit_logs Integrity & Strict Append-Only Lock
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.gp_enforce_audit_log_actor()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  resolved_role text;
BEGIN
  IF auth.uid() IS NOT NULL THEN
    NEW.actor_user_id := auth.uid();
    IF public.gp_is_platform_admin() THEN
      resolved_role := 'PLATFORM_ADMIN';
    ELSE
      SELECT m.role INTO resolved_role
      FROM public.organization_members m
      WHERE m.organization_id = NEW.organization_id
        AND m.user_id = auth.uid()
        AND m.active = true
      LIMIT 1;
      IF resolved_role IS NULL THEN
        RAISE EXCEPTION 'Actor has no active membership in target organization.';
      END IF;
    END IF;
    NEW.actor_role := resolved_role;
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.gp_deny_audit_mutation()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'audit_logs is strictly append-only; % is prohibited.', TG_OP;
END;
$$;

DROP TRIGGER IF EXISTS trg_audit_logs_enforce_actor ON public.audit_logs;
CREATE TRIGGER trg_audit_logs_enforce_actor
  BEFORE INSERT ON public.audit_logs
  FOR EACH ROW EXECUTE FUNCTION public.gp_enforce_audit_log_actor();

DROP TRIGGER IF EXISTS trg_audit_logs_append_only ON public.audit_logs;
CREATE TRIGGER trg_audit_logs_append_only
  BEFORE UPDATE OR DELETE ON public.audit_logs
  FOR EACH ROW EXECUTE FUNCTION public.gp_deny_audit_mutation();

REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_logs FROM anon, authenticated;

DROP POLICY IF EXISTS audit_logs_insert_scoped ON public.audit_logs;
CREATE POLICY audit_logs_insert_scoped ON public.audit_logs
  FOR INSERT TO authenticated
  WITH CHECK (
    actor_user_id = auth.uid()
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN', 'ENGINEER', 'site_admin'])
    AND (
      site_id IS NULL
      OR public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
    )
  );

-- ------------------------------------------------------------------------------
-- 6. S9-RLS-04: Composite Tenant-Scoped Foreign Keys on Nullable References
-- ------------------------------------------------------------------------------
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_raw_files_tenant_scope') THEN
    ALTER TABLE public.raw_files
      ADD CONSTRAINT uq_raw_files_tenant_scope UNIQUE (id, organization_id, site_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_decisions_tenant_scope') THEN
    ALTER TABLE public.decision_assessments
      ADD CONSTRAINT uq_decisions_tenant_scope UNIQUE (id, organization_id, site_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_raw_files_transformer_scoped') THEN
    ALTER TABLE public.raw_files
      ADD CONSTRAINT fk_raw_files_transformer_scoped
      FOREIGN KEY (transformer_id, organization_id, site_id)
      REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_telemetry_raw_file_scoped') THEN
    ALTER TABLE public.telemetry_readings
      ADD CONSTRAINT fk_telemetry_raw_file_scoped
      FOREIGN KEY (raw_file_id, organization_id, site_id)
      REFERENCES public.raw_files(id, organization_id, site_id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_alerts_decision_scoped') THEN
    ALTER TABLE public.alerts
      ADD CONSTRAINT fk_alerts_decision_scoped
      FOREIGN KEY (decision_assessment_id, organization_id, site_id)
      REFERENCES public.decision_assessments(id, organization_id, site_id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_reports_transformer_scoped') THEN
    ALTER TABLE public.reports
      ADD CONSTRAINT fk_reports_transformer_scoped
      FOREIGN KEY (transformer_id, organization_id, site_id)
      REFERENCES public.transformers(id, organization_id, site_id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_reports_storage_file_scoped') THEN
    ALTER TABLE public.reports
      ADD CONSTRAINT fk_reports_storage_file_scoped
      FOREIGN KEY (storage_file_id, organization_id, site_id)
      REFERENCES public.raw_files(id, organization_id, site_id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_audit_logs_site_scoped') THEN
    ALTER TABLE public.audit_logs
      ADD CONSTRAINT fk_audit_logs_site_scoped
      FOREIGN KEY (site_id, organization_id)
      REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT;
  END IF;
END $$;

-- ------------------------------------------------------------------------------
-- 7. S9-RLS-05: Guarded Supabase storage.objects Private-Bucket RLS Policies
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.gp_storage_path_has_access(
  object_name text,
  allowed_site_roles text[]
)
RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  parts text[];
  org_text text;
  site_text text;
  uuid_re constant text := '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$';
BEGIN
  IF object_name IS NULL OR object_name ~ '\.\.' OR object_name ~ '//' THEN
    RETURN false;
  END IF;
  parts := string_to_array(object_name, '/');
  -- Strictly require org/<org_uuid>/site/<site_uuid>/<category>/<filename...>
  IF array_length(parts, 1) < 6 OR parts[1] <> 'org' OR parts[3] <> 'site' THEN
    RETURN false;
  END IF;
  org_text := parts[2];
  site_text := parts[4];
  IF org_text !~ uuid_re OR site_text !~ uuid_re THEN
    RETURN false;
  END IF;
  RETURN public.gp_has_site_access(org_text::uuid, site_text::uuid, allowed_site_roles);
END;
$$;

REVOKE ALL ON FUNCTION public.gp_storage_path_has_access(text, text[]) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.gp_storage_path_has_access(text, text[]) TO authenticated;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM information_schema.tables
    WHERE table_schema = 'storage' AND table_name = 'objects'
  ) THEN
    DROP POLICY IF EXISTS gp_storage_select_scoped ON storage.objects;
    CREATE POLICY gp_storage_select_scoped ON storage.objects
      FOR SELECT TO authenticated
      USING (
        public.gp_storage_path_has_access(name, ARRAY['platform_admin', 'site_admin', 'viewer'])
      );

    DROP POLICY IF EXISTS gp_storage_insert_scoped ON storage.objects;
    CREATE POLICY gp_storage_insert_scoped ON storage.objects
      FOR INSERT TO authenticated
      WITH CHECK (
        public.gp_storage_path_has_access(name, ARRAY['platform_admin', 'site_admin'])
      );

    -- Deny direct client UPDATE/DELETE on immutable evidence/audit objects.
    DROP POLICY IF EXISTS gp_storage_deny_update ON storage.objects;
    CREATE POLICY gp_storage_deny_update ON storage.objects
      FOR UPDATE TO anon, authenticated
      USING (false)
      WITH CHECK (false);

    DROP POLICY IF EXISTS gp_storage_deny_delete ON storage.objects;
    CREATE POLICY gp_storage_deny_delete ON storage.objects
      FOR DELETE TO anon, authenticated
      USING (false);
  END IF;
END $$;

-- ------------------------------------------------------------------------------
-- 8. S9-ING-01: Persistent Atomic Idempotency Table (Service-Role Only)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ingestion_idempotency_keys (
  organization_id uuid NOT NULL,
  site_id uuid NOT NULL,
  idempotency_key text NOT NULL CHECK (
    length(idempotency_key) BETWEEN 1 AND 128
    AND idempotency_key ~ '^[A-Za-z0-9._:-]+$'
  ),
  payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[a-f0-9]{64}$'),
  response_payload jsonb NOT NULL,
  created_at_utc timestamptz NOT NULL DEFAULT now(),
  expires_at_utc timestamptz NOT NULL,
  PRIMARY KEY (site_id, idempotency_key),
  FOREIGN KEY (site_id, organization_id)
    REFERENCES public.sites(id, organization_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_ingestion_idempotency_expires
  ON public.ingestion_idempotency_keys (expires_at_utc);

ALTER TABLE public.ingestion_idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ingestion_idempotency_keys FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS ingestion_idempotency_deny_clients ON public.ingestion_idempotency_keys;
CREATE POLICY ingestion_idempotency_deny_clients ON public.ingestion_idempotency_keys
  FOR ALL TO anon, authenticated
  USING (false)
  WITH CHECK (false);

REVOKE ALL ON TABLE public.ingestion_idempotency_keys FROM anon, authenticated;

-- ------------------------------------------------------------------------------
-- 9. S9-AUTH-01: Durable Session Revocation Table (Service-Role Only)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.revoked_sessions (
  jti text PRIMARY KEY CHECK (length(trim(jti)) BETWEEN 8 AND 128),
  user_id uuid,
  reason text,
  revoked_at_utc timestamptz NOT NULL DEFAULT now(),
  expires_at_utc timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_revoked_sessions_expires
  ON public.revoked_sessions (expires_at_utc);

ALTER TABLE public.revoked_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.revoked_sessions FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS revoked_sessions_deny_clients ON public.revoked_sessions;
CREATE POLICY revoked_sessions_deny_clients ON public.revoked_sessions
  FOR ALL TO anon, authenticated
  USING (false)
  WITH CHECK (false);

REVOKE ALL ON TABLE public.revoked_sessions FROM anon, authenticated;

-- ------------------------------------------------------------------------------
-- 10. S9-NOTIF-01: Deny Client Mutations on notification_deliveries
-- ------------------------------------------------------------------------------
REVOKE INSERT, UPDATE, DELETE ON TABLE public.notification_deliveries FROM anon, authenticated;
