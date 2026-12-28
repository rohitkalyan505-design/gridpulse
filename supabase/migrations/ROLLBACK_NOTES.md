# GridPulse — Supabase Migration Rollback & Recovery Notes (Stage 9)

> **Status:** Migrations `0001_gridpulse_core_schema.sql`, `0002_gridpulse_rls_policies.sql`, and `0003_stage9_security_hardening.sql` are **statically authored** and have **NOT** been applied to any live Supabase project.
>
> **Readiness Distinction:** Local development is `ACCEPTED`. Security remediation is `ACCEPTED WITH LIMITATIONS` pending live staging verification. **Vercel Hobby strictly forbids commercial deployments** (`S9-COM-01`) — commercial hosting requires Vercel Pro or a Founder-approved commercial alternative.

## Pre-Migration Safety (Mandatory)

1. Verify target project is **staging** first (never apply untested DDL directly to production).
2. Export a full logical backup via `pg_dump` (Supabase **Free** plan provides **no automatic backups and no PITR**).
3. Run all three SQL files in order:
   - `0001_gridpulse_core_schema.sql`
   - `0002_gridpulse_rls_policies.sql`
   - `0003_stage9_security_hardening.sql` *(mandatory security closure — fixes `S9-RLS-01` through `S9-RLS-07` and creates `platform_admins`, `ingestion_idempotency_keys`, and `revoked_sessions`)*
4. Verify RLS is active and forced on every table:
   ```sql
   SELECT tablename, rowsecurity, forcerowsecurity
   FROM pg_tables
   LEFT JOIN pg_class ON pg_class.relname = pg_tables.tablename
   WHERE schemaname = 'public';
   ```
5. Execute live cross-org, cross-site, viewer-read-only, privilege-escalation-denial, and client-API-key-denial tests before admitting any real utility data.
6. Confirm the `SECURITY DEFINER` migration owner role (`postgres` on Supabase) holds `BYPASSRLS` so `public.gp_is_platform_admin()` can read `public.platform_admins` with `FORCE ROW LEVEL SECURITY`.

## Non-Destructive Rollback Strategy

- **Prefer forward-fix migrations** over dropping tables once any customer or pilot data exists.
- If rolling back RLS policies during initial staging setup (zero data), drop policies safely and restrict schema access (`REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;`) — **never leave tenant tables exposed without RLS**.
- If completely tearing down a brand-new **empty staging** database only (requires explicit Founder approval), drop objects in reverse FK dependency order:
  1. Tables: `revoked_sessions`, `ingestion_idempotency_keys`, `platform_admins`, `audit_logs`, `reports`, `notification_deliveries`, `alerts`, `decision_assessments`, `anomaly_findings`, `telemetry_readings`, `raw_files`, `ingestion_api_keys`, `transformer_configs`, `transformers`, `site_memberships`, `sites`, `organization_members`, `organizations`
  2. Functions: `gp_storage_path_has_access`, `gp_deny_audit_mutation`, `gp_enforce_audit_log_actor`, `gp_protect_alert_scientific_fields`, `gp_protect_decision_scientific_fields`, `gp_prevent_org_site_change`, `gp_prevent_org_id_change`, `gp_has_site_access`, `gp_has_org_access`, `gp_is_platform_admin`
- Restore from verified `pg_dump` backup if rollback must preserve prior state.
