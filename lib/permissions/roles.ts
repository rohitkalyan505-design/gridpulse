/**
 * GridPulse — Explicit Role-Based Access Control (RBAC) & Tenant Isolation
 * Stage 5.5 Operational Backend Foundation
 *
 * Security Invariants:
 * - Client-supplied user IDs, roles, or tenant IDs are NEVER trusted.
 * - Cross-tenant access is denied by default for every non-PLATFORM_ADMIN role.
 */

export const USER_ROLES = [
  'PLATFORM_ADMIN',
  'TENANT_ADMIN',
  'ENGINEER',
  'READ_ONLY',
] as const;

export type UserRole = (typeof USER_ROLES)[number];

/**
 * Stage 9 site-scoped role vocabulary reconciled with existing RBAC roles.
 * Never silently replaces UserRole; both layers remain explicitly mapped.
 */
export const SITE_ROLES = ['platform_admin', 'site_admin', 'viewer'] as const;
export type SiteRole = (typeof SITE_ROLES)[number];

export function isSiteRole(value: unknown): value is SiteRole {
  return typeof value === 'string' && (SITE_ROLES as readonly string[]).includes(value);
}

/**
 * Maps internal RBAC UserRole to Stage 9 SQL/RLS site role label.
 */
export function toSiteRole(role: UserRole): SiteRole {
  if (role === 'PLATFORM_ADMIN') return 'platform_admin';
  if (role === 'TENANT_ADMIN' || role === 'ENGINEER') return 'site_admin';
  return 'viewer';
}

/**
 * Conservative mapping from external/Supabase app_metadata role claim to UserRole.
 * Ambiguous `site_admin` defaults to ENGINEER (least privilege) unless the
 * server-managed tenant role explicitly equals TENANT_ADMIN.
 */
export function fromSiteRole(
  siteRole: unknown,
  explicitTenantRole?: unknown,
): UserRole | null {
  if (isUserRole(explicitTenantRole)) {
    return explicitTenantRole;
  }
  if (!isSiteRole(siteRole)) {
    return null;
  }
  if (siteRole === 'platform_admin') return 'PLATFORM_ADMIN';
  if (siteRole === 'site_admin') return 'ENGINEER';
  return 'READ_ONLY';
}

export type Permission =
  | 'tenant:read'
  | 'tenant:manage'
  | 'asset:read'
  | 'asset:write'
  | 'pipeline:run'
  | 'recommendation:read'
  | 'recommendation:acknowledge'
  | 'recommendation:review'
  | 'recommendation:plan'
  | 'recommendation:resolve'
  | 'recommendation:dismiss'
  | 'recommendation:assign'
  | 'audit:read'
  | 'ai:explain';

const ROLE_PERMISSIONS: Record<UserRole, ReadonlySet<Permission>> = {
  PLATFORM_ADMIN: new Set<Permission>([
    'tenant:read',
    'tenant:manage',
    'asset:read',
    'asset:write',
    'pipeline:run',
    'recommendation:read',
    'recommendation:acknowledge',
    'recommendation:review',
    'recommendation:plan',
    'recommendation:resolve',
    'recommendation:dismiss',
    'recommendation:assign',
    'audit:read',
    'ai:explain',
  ]),
  TENANT_ADMIN: new Set<Permission>([
    'tenant:read',
    'tenant:manage',
    'asset:read',
    'asset:write',
    'pipeline:run',
    'recommendation:read',
    'recommendation:acknowledge',
    'recommendation:review',
    'recommendation:plan',
    'recommendation:resolve',
    'recommendation:dismiss',
    'recommendation:assign',
    'audit:read',
    'ai:explain',
  ]),
  ENGINEER: new Set<Permission>([
    'tenant:read',
    'asset:read',
    'pipeline:run',
    'recommendation:read',
    'recommendation:acknowledge',
    'recommendation:review',
    'recommendation:plan',
    'recommendation:resolve',
    'recommendation:dismiss',
    'audit:read',
    'ai:explain',
  ]),
  READ_ONLY: new Set<Permission>([
    'tenant:read',
    'asset:read',
    'recommendation:read',
    'audit:read',
  ]),
};

export interface VerifiedActor {
  uid: string;
  email: string | null;
  tenantId: string;
  role: UserRole;
  authSource: 'firebase_id_token' | 'hmac_session_cookie' | 'supabase_jwt';
  siteIds?: readonly string[];
}

export class AuthorizationError extends Error {
  readonly code: 'FORBIDDEN' | 'CROSS_TENANT_DENIED';
  readonly status = 403;

  constructor(code: 'FORBIDDEN' | 'CROSS_TENANT_DENIED', message: string) {
    super(message);
    this.name = 'AuthorizationError';
    this.code = code;
  }
}

export function isUserRole(value: unknown): value is UserRole {
  return typeof value === 'string' && (USER_ROLES as readonly string[]).includes(value);
}

export function hasPermission(role: UserRole, permission: Permission): boolean {
  return ROLE_PERMISSIONS[role].has(permission);
}

export function requirePermission(actor: VerifiedActor, permission: Permission): void {
  if (!hasPermission(actor.role, permission)) {
    throw new AuthorizationError(
      'FORBIDDEN',
      `Role '${actor.role}' is not authorized for permission '${permission}'.`,
    );
  }
}

export function requireTenantAccess(actor: VerifiedActor, targetTenantId: string): void {
  if (!targetTenantId || !targetTenantId.trim()) {
    throw new AuthorizationError('CROSS_TENANT_DENIED', 'Missing target tenant scope.');
  }
  if (actor.role === 'PLATFORM_ADMIN') {
    return;
  }
  if (actor.tenantId !== targetTenantId) {
    throw new AuthorizationError(
      'CROSS_TENANT_DENIED',
      'Cross-tenant access is strictly denied.',
    );
  }
}
