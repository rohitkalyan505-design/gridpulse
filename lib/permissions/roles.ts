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
  authSource: 'firebase_id_token' | 'hmac_session_cookie';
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
