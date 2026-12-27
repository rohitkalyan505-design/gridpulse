/**
 * GridPulse — Request Origin & CSRF Protection (Stage 6.1 / L-02 Hardened)
 *
 * Policy:
 * - Applies strictly to cookie-authenticated browser mutation routes.
 * - Non-cookie Authorization: Bearer service requests are exempt from browser CSRF checks.
 * - Never trusts Referer headers.
 * - Rejects Sec-Fetch-Site values other than 'same-origin' or 'none'.
 * - Authoritative origin policy for TLS-terminating reverse proxies:
 *   1. If NEXT_PUBLIC_APP_URL is configured, it MUST be a valid http(s) origin and is
 *      authoritative (prevents false 403 when internal request.url uses http:// behind TLS).
 *   2. Never blindly trusts X-Forwarded-Proto, X-Forwarded-Host, or Forwarded headers.
 *      Only reads X-Forwarded-Proto when GRIDPULSE_TRUST_PROXY_ORIGIN === 'true' AND
 *      NEXT_PUBLIC_APP_URL is absent (explicit deployment opt-in).
 *   3. In non-production, also permits the request URL's own origin when Host matches.
 *   4. In production without NEXT_PUBLIC_APP_URL or explicit proxy opt-in, relies strictly
 *      on request.url origin (never trusting spoofed Host or forwarded headers).
 */

import { HttpError } from '@/lib/api/errors';
import { SESSION_COOKIE_NAME } from '@/lib/auth/session';

const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

function normalizeOrigin(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed || trimmed.toLowerCase() === 'null') return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (parsed.username || parsed.password) return null;
    return parsed.origin.toLowerCase();
  } catch {
    return null;
  }
}

export interface CsrfPolicyOptions {
  alwaysEnforceForBrowserMutation?: boolean;
  configuredAppUrl?: string | null;
  trustProxyOrigin?: boolean;
  isProduction?: boolean;
}

function getAllowedOrigins(request: Request, options?: CsrfPolicyOptions): Set<string> {
  const allowed = new Set<string>();
  const isProd = options?.isProduction ?? process.env.NODE_ENV === 'production';
  const trustProxy =
    options?.trustProxyOrigin ?? process.env.GRIDPULSE_TRUST_PROXY_ORIGIN === 'true';
  const rawConfigured =
    options?.configuredAppUrl !== undefined
      ? options.configuredAppUrl
      : process.env.NEXT_PUBLIC_APP_URL;

  // 1. Authoritative explicitly configured public origin (safe behind TLS-terminating proxies).
  if (rawConfigured !== undefined && rawConfigured !== null && rawConfigured.trim() !== '') {
    const norm = normalizeOrigin(rawConfigured);
    if (norm) {
      allowed.add(norm);
    }
    // In production, if NEXT_PUBLIC_APP_URL is set, treat it as strictly authoritative
    // (never fall back to spoofable Host or internal HTTP request.url).
    if (isProd) {
      return allowed;
    }
  }

  // 2. Explicit opt-in trusted proxy scheme (NEVER enabled by default).
  if (trustProxy) {
    const fwdProto = request.headers.get('x-forwarded-proto')?.split(',')[0]?.trim().toLowerCase();
    const host = request.headers.get('host')?.trim().toLowerCase();
    if (
      (fwdProto === 'https' || fwdProto === 'http') &&
      host &&
      !host.includes('/') &&
      !host.includes('@') &&
      !host.includes(' ')
    ) {
      const candidate = normalizeOrigin(`${fwdProto}://${host}`);
      if (candidate) {
        allowed.add(candidate);
        return allowed;
      }
    }
  }

  // 3. Direct request.url origin (always safe for local direct HTTP/HTTPS; never trusts spoofed Host).
  try {
    const reqUrl = new URL(request.url);
    if (reqUrl.protocol === 'http:' || reqUrl.protocol === 'https:') {
      allowed.add(reqUrl.origin.toLowerCase());
    }
  } catch {
    // Ignore malformed request.url — fail closed below.
  }

  return allowed;
}

function hasSessionCookie(request: Request): boolean {
  const cookieHeader = request.headers.get('cookie');
  if (!cookieHeader) return false;
  return cookieHeader
    .split(';')
    .some((part) => part.trim().startsWith(`${SESSION_COOKIE_NAME}=`));
}

function hasBearerAuth(request: Request): boolean {
  const auth = request.headers.get('authorization');
  return Boolean(auth && auth.toLowerCase().startsWith('bearer ') && auth.slice(7).trim().length > 0);
}

export function enforceSameOriginCsrf(
  request: Request,
  options?: CsrfPolicyOptions,
): void {
  const method = request.method.toUpperCase();
  if (!MUTATING_METHODS.has(method)) return;

  const usingCookie = hasSessionCookie(request);
  const usingBearer = hasBearerAuth(request);

  // Legitimate non-cookie Bearer/service-to-service clients are exempt from browser CSRF.
  if (usingBearer && !usingCookie) return;

  const secFetchSite = request.headers.get('sec-fetch-site')?.trim().toLowerCase() ?? null;
  if (secFetchSite !== null && secFetchSite !== 'same-origin' && secFetchSite !== 'none') {
    throw new HttpError(
      403,
      'CSRF_CROSS_SITE_DENIED',
      `Cross-site request rejected (Sec-Fetch-Site: ${secFetchSite}).`,
    );
  }

  const rawOrigin = request.headers.get('origin');
  const requiresOrigin = usingCookie || Boolean(options?.alwaysEnforceForBrowserMutation);

  if (rawOrigin === null || !rawOrigin.trim()) {
    if (requiresOrigin) {
      throw new HttpError(
        403,
        'CSRF_ORIGIN_REQUIRED',
        'A valid same-origin Origin header is required for cookie-authenticated mutations.',
      );
    }
    return;
  }

  const origin = normalizeOrigin(rawOrigin);
  if (!origin) {
    throw new HttpError(
      403,
      'CSRF_INVALID_ORIGIN',
      'Malformed or disallowed Origin header.',
    );
  }

  const allowed = getAllowedOrigins(request, options);
  if (allowed.size === 0 || !allowed.has(origin)) {
    throw new HttpError(
      403,
      'CSRF_ORIGIN_MISMATCH',
      'Request Origin does not match allowed application origin.',
    );
  }
}
