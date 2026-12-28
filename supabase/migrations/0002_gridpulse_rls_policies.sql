-- ==============================================================================
-- GridPulse — Stage 9 PostgreSQL Row-Level Security (RLS) Policies
-- File: supabase/migrations/0002_gridpulse_rls_policies.sql
--
-- STATUS:
--   Statically authored and NOT yet verified against a live Supabase instance.
--   Run pgTAP / multi-tenant live tests in a staging Supabase project before
--   admitting any real customer data.
--
-- SECURITY MODEL:
--   - ENABLE + FORCE ROW LEVEL SECURITY on EVERY tenant-owned table.
--   - Helper functions inspect auth.uid() against organization_members and
--     site_memberships (never trusting client-editable JWT user_metadata!).
--   - viewer / READ_ONLY actors can SELECT within their authorized scope only.
--   - ingestion_api_keys is strictly service-role-only (zero access for anon or
--     authenticated client JWTs).
--   - audit_logs is append-only (no UPDATE or DELETE policies for clients).
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- 1. Security-Definer Helper Functions (Pinned search_path)
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.gp_is_platform_admin()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM public.organization_members m
    WHERE m.user_id = auth.uid()
      AND m.active = true
      AND (m.role = 'PLATFORM_ADMIN' OR m.site_role = 'platform_admin')
  );
$$;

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
        AND (m.role = ANY (allowed_roles) OR m.site_role = ANY (allowed_roles))
    );
$$;

CREATE OR REPLACE FUNCTION public.gp_has_site_access(
  target_org_id uuid,
  target_site_id uuid,
  allowed_site_roles text[]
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
      FROM public.organization_members om
      WHERE om.organization_id = target_org_id
        AND om.user_id = auth.uid()
        AND om.active = true
        AND om.role IN ('TENANT_ADMIN')
    )
    OR EXISTS (
      SELECT 1
      FROM public.site_memberships sm
      WHERE sm.organization_id = target_org_id
        AND sm.site_id = target_site_id
        AND sm.user_id = auth.uid()
        AND sm.active = true
        AND sm.site_role = ANY (allowed_site_roles)
    );
$$;

REVOKE ALL ON FUNCTION public.gp_is_platform_admin() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.gp_has_org_access(uuid, text[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.gp_has_site_access(uuid, uuid, text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.gp_is_platform_admin() TO authenticated;
GRANT EXECUTE ON FUNCTION public.gp_has_org_access(uuid, text[]) TO authenticated;
GRANT EXECUTE ON FUNCTION public.gp_has_site_access(uuid, uuid, text[]) TO authenticated;

-- ------------------------------------------------------------------------------
-- 2. Enable & Force RLS on ALL Stage 9 Tables
-- ------------------------------------------------------------------------------
ALTER TABLE public.organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.organizations FORCE ROW LEVEL SECURITY;

ALTER TABLE public.organization_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.organization_members FORCE ROW LEVEL SECURITY;

ALTER TABLE public.sites ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sites FORCE ROW LEVEL SECURITY;

ALTER TABLE public.site_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.site_memberships FORCE ROW LEVEL SECURITY;

ALTER TABLE public.transformers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transformers FORCE ROW LEVEL SECURITY;

ALTER TABLE public.transformer_configs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transformer_configs FORCE ROW LEVEL SECURITY;

ALTER TABLE public.ingestion_api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ingestion_api_keys FORCE ROW LEVEL SECURITY;

ALTER TABLE public.raw_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.raw_files FORCE ROW LEVEL SECURITY;

ALTER TABLE public.telemetry_readings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.telemetry_readings FORCE ROW LEVEL SECURITY;

ALTER TABLE public.anomaly_findings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.anomaly_findings FORCE ROW LEVEL SECURITY;

ALTER TABLE public.decision_assessments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.decision_assessments FORCE ROW LEVEL SECURITY;

ALTER TABLE public.alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.alerts FORCE ROW LEVEL SECURITY;

ALTER TABLE public.notification_deliveries ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.notification_deliveries FORCE ROW LEVEL SECURITY;

ALTER TABLE public.reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.reports FORCE ROW LEVEL SECURITY;

ALTER TABLE public.audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audit_logs FORCE ROW LEVEL SECURITY;

-- ------------------------------------------------------------------------------
-- 3. Organizations & Memberships
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS org_select_member ON public.organizations;
CREATE POLICY org_select_member ON public.organizations
  FOR SELECT TO authenticated
  USING (
    public.gp_has_org_access(
      id,
      ARRAY['TENANT_ADMIN', 'ENGINEER', 'READ_ONLY', 'site_admin', 'viewer']
    )
  );

DROP POLICY IF EXISTS org_manage_platform_admin ON public.organizations;
CREATE POLICY org_manage_platform_admin ON public.organizations
  FOR ALL TO authenticated
  USING (public.gp_is_platform_admin())
  WITH CHECK (public.gp_is_platform_admin());

DROP POLICY IF EXISTS org_members_select_self_or_admin ON public.organization_members;
CREATE POLICY org_members_select_self_or_admin ON public.organization_members
  FOR SELECT TO authenticated
  USING (
    user_id = auth.uid()
    OR public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN', 'site_admin'])
  );

DROP POLICY IF EXISTS org_members_write_admin ON public.organization_members;
CREATE POLICY org_members_write_admin ON public.organization_members
  FOR ALL TO authenticated
  USING (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']))
  WITH CHECK (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']));

-- ------------------------------------------------------------------------------
-- 4. Sites & Site Memberships
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS sites_select_scoped ON public.sites;
CREATE POLICY sites_select_scoped ON public.sites
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS sites_write_admin ON public.sites;
CREATE POLICY sites_write_admin ON public.sites
  FOR ALL TO authenticated
  USING (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']))
  WITH CHECK (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']));

DROP POLICY IF EXISTS site_memberships_select_self_or_admin ON public.site_memberships;
CREATE POLICY site_memberships_select_self_or_admin ON public.site_memberships
  FOR SELECT TO authenticated
  USING (
    user_id = auth.uid()
    OR public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

DROP POLICY IF EXISTS site_memberships_write_admin ON public.site_memberships;
CREATE POLICY site_memberships_write_admin ON public.site_memberships
  FOR ALL TO authenticated
  USING (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']))
  WITH CHECK (public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN']));

-- ------------------------------------------------------------------------------
-- 5. Transformers & Configs (Viewer Read-Only; Site/Tenant Admin Write)
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS transformers_select_scoped ON public.transformers;
CREATE POLICY transformers_select_scoped ON public.transformers
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS transformers_write_admin ON public.transformers;
CREATE POLICY transformers_write_admin ON public.transformers
  FOR ALL TO authenticated
  USING (public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin']))
  WITH CHECK (public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin']));

DROP POLICY IF EXISTS transformer_configs_select_scoped ON public.transformer_configs;
CREATE POLICY transformer_configs_select_scoped ON public.transformer_configs
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS transformer_configs_write_admin ON public.transformer_configs;
CREATE POLICY transformer_configs_write_admin ON public.transformer_configs
  FOR INSERT TO authenticated
  WITH CHECK (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

-- ------------------------------------------------------------------------------
-- 6. Ingestion API Keys — Strictly Service Role Only (Deny All Client JWTs)
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS ingestion_keys_deny_clients ON public.ingestion_api_keys;
CREATE POLICY ingestion_keys_deny_clients ON public.ingestion_api_keys
  FOR ALL TO anon, authenticated
  USING (false)
  WITH CHECK (false);

-- ------------------------------------------------------------------------------
-- 7. Raw Files, Telemetry, Anomalies, Decisions, Alerts, Reports
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS raw_files_select_scoped ON public.raw_files;
CREATE POLICY raw_files_select_scoped ON public.raw_files
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS raw_files_insert_admin ON public.raw_files;
CREATE POLICY raw_files_insert_admin ON public.raw_files
  FOR INSERT TO authenticated
  WITH CHECK (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

DROP POLICY IF EXISTS telemetry_select_scoped ON public.telemetry_readings;
CREATE POLICY telemetry_select_scoped ON public.telemetry_readings
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS telemetry_insert_site_admin ON public.telemetry_readings;
CREATE POLICY telemetry_insert_site_admin ON public.telemetry_readings
  FOR INSERT TO authenticated
  WITH CHECK (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

DROP POLICY IF EXISTS anomalies_select_scoped ON public.anomaly_findings;
CREATE POLICY anomalies_select_scoped ON public.anomaly_findings
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS decisions_select_scoped ON public.decision_assessments;
CREATE POLICY decisions_select_scoped ON public.decision_assessments
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS decisions_update_workflow_admin ON public.decision_assessments;
CREATE POLICY decisions_update_workflow_admin ON public.decision_assessments
  FOR UPDATE TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  )
  WITH CHECK (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

DROP POLICY IF EXISTS alerts_select_scoped ON public.alerts;
CREATE POLICY alerts_select_scoped ON public.alerts
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

DROP POLICY IF EXISTS alerts_update_admin ON public.alerts;
CREATE POLICY alerts_update_admin ON public.alerts
  FOR UPDATE TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  )
  WITH CHECK (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

DROP POLICY IF EXISTS notifications_select_admin ON public.notification_deliveries;
CREATE POLICY notifications_select_admin ON public.notification_deliveries
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin'])
  );

DROP POLICY IF EXISTS reports_select_scoped ON public.reports;
CREATE POLICY reports_select_scoped ON public.reports
  FOR SELECT TO authenticated
  USING (
    public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
  );

-- ------------------------------------------------------------------------------
-- 8. Audit Logs — Strictly Append-Only (No UPDATE / DELETE for Clients)
-- ------------------------------------------------------------------------------
DROP POLICY IF EXISTS audit_logs_select_scoped ON public.audit_logs;
CREATE POLICY audit_logs_select_scoped ON public.audit_logs
  FOR SELECT TO authenticated
  USING (
    public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN', 'ENGINEER', 'READ_ONLY', 'site_admin', 'viewer'])
    AND (
      site_id IS NULL
      OR public.gp_has_site_access(organization_id, site_id, ARRAY['platform_admin', 'site_admin', 'viewer'])
    )
  );

DROP POLICY IF EXISTS audit_logs_insert_scoped ON public.audit_logs;
CREATE POLICY audit_logs_insert_scoped ON public.audit_logs
  FOR INSERT TO authenticated
  WITH CHECK (
    actor_user_id = auth.uid()
    AND public.gp_has_org_access(organization_id, ARRAY['TENANT_ADMIN', 'ENGINEER', 'site_admin'])
  );

-- Explicitly no UPDATE/DELETE policies on public.audit_logs for anon/authenticated.
