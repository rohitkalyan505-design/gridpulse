/**
 * GridPulse — Bounded Provider-Neutral Rate Limiter (Stage 6.1 / H-01 / TP-01–TP-04 Hardened)
 *
 * Security Guarantees:
 * - Single-process, non-distributed limiter (production multi-instance deployments
 *   MUST supply a distributed adapter implementing RateLimiter in Stage 7).
 * - NEVER evicts unexpired active or blocked buckets when at capacity:
 *   expired buckets are pruned first; if no safe capacity remains, new unknown keys
 *   fail closed with allowed=false, overflowed=true (protecting existing victim buckets).
 * - Forwarded IP headers (X-Forwarded-For, X-Real-IP, Forwarded) are NEVER trusted
 *   by default. They are consulted ONLY when BOTH:
 *     1. GRIDPULSE_TRUST_PROXY_HEADERS === 'true', AND
 *     2. GRIDPULSE_TRUST_PROXY_HOPS is explicitly set to a canonical decimal integer
 *        in 1..10 (no silent default to 1, no leading zeros, no decimals, no whitespace).
 *   Otherwise returns the safe shared fallback bucket ('untrusted-proxy:shared').
 *   WARNING (SEC-02 / H8-01 OPEN): That fallback prevents header-spoofing bypasses,
 *   but is NOT per-user protection — all unauthenticated callers share one pre-auth
 *   bucket (residual shared-bucket DoS risk until Gate A distributed RateLimitStore
 *   and verified proxy hop configuration are deployed).
 * - IP validation uses Node's built-in net.isIP() (no character-only regex).
 * - Valid IPv6 addresses are canonicalized via Node's standard URL parser (RFC 5952
 *   lowercase compressed form; equivalent IPv4-mapped IPv6 forms normalize identically).
 *   No IPv6 /64 prefix grouping is applied — individual-address identity is preserved.
 */

import crypto from 'node:crypto';
import { isIP } from 'node:net';
import { emitStructuredLog } from '@/lib/observability/logger';

export const MAX_TRUSTED_PROXY_HOPS = 10;
export const UNTRUSTED_PROXY_FALLBACK_KEY = 'untrusted-proxy:shared';

export interface RateLimitResult {
  allowed: boolean;
  remaining: number;
  limit: number;
  resetAtMs: number;
  retryAfterSeconds: number;
  overflowed?: boolean;
}

export interface RateLimiter {
  readonly scope: 'single_process_non_distributed' | 'distributed';
  check(key: string, nowMs?: number): RateLimitResult;
}

export interface InMemoryRateLimiterOptions {
  maxRequests: number;
  windowMs: number;
  maxEntries?: number;
  clock?: () => number;
}

interface WindowBucket {
  timestamps: number[];
  lastSeenMs: number;
}

const DEFAULT_MAX_ENTRIES = 10_000;
// TP-04: Canonical positive decimal integer 1..10 (no leading zero, sign, decimal, space, or exponent).
const CANONICAL_HOPS_RE = /^(?:[1-9]|10)$/;

function hashRateLimitKey(rawKey: string): string {
  const safe = typeof rawKey === 'string' && rawKey.length > 0 ? rawKey : 'anonymous';
  return crypto.createHash('sha256').update(safe).digest('hex').slice(0, 32);
}

/**
 * Validates and canonicalizes an IPv4 or IPv6 address using Node's standard library.
 * Returns null for any invalid, empty, whitespace-padded, or malformed input.
 */
export function canonicalizeIpAddress(raw: string): string | null {
  if (typeof raw !== 'string' || raw.length === 0) return null;
  if (raw !== raw.trim()) return null;

  const family = isIP(raw);
  if (family === 4) {
    return raw;
  }
  if (family === 6) {
    try {
      const hostname = new URL(`http://[${raw}]/`).hostname;
      if (hostname.startsWith('[') && hostname.endsWith(']')) {
        return hostname.slice(1, -1).toLowerCase();
      }
      return null;
    } catch {
      return null;
    }
  }
  return null;
}

/**
 * Parses explicit trusted proxy hop count (1..10).
 * Never defaults silently to 1 when omitted or invalid.
 */
function resolveTrustedProxyHops(explicit?: number): number | null {
  if (explicit !== undefined) {
    if (
      typeof explicit !== 'number' ||
      !Number.isInteger(explicit) ||
      explicit < 1 ||
      explicit > MAX_TRUSTED_PROXY_HOPS
    ) {
      return null;
    }
    return explicit;
  }

  const rawEnv = process.env.GRIDPULSE_TRUST_PROXY_HOPS;
  if (typeof rawEnv !== 'string' || !CANONICAL_HOPS_RE.test(rawEnv)) {
    return null;
  }
  return Number(rawEnv);
}

export class InMemoryRateLimiter implements RateLimiter {
  readonly scope = 'single_process_non_distributed' as const;

  private readonly buckets = new Map<string, WindowBucket>();
  private readonly maxRequests: number;
  private readonly windowMs: number;
  private readonly maxEntries: number;
  private readonly clock: () => number;

  constructor(options: InMemoryRateLimiterOptions) {
    if (!Number.isInteger(options.maxRequests) || options.maxRequests < 1) {
      throw new Error('maxRequests must be an integer >= 1.');
    }
    if (!Number.isFinite(options.windowMs) || options.windowMs <= 0) {
      throw new Error('windowMs must be a positive finite number.');
    }
    const maxEntries = options.maxEntries ?? DEFAULT_MAX_ENTRIES;
    if (!Number.isInteger(maxEntries) || maxEntries < 1) {
      throw new Error('maxEntries must be an integer >= 1.');
    }
    this.maxRequests = options.maxRequests;
    this.windowMs = options.windowMs;
    this.maxEntries = maxEntries;
    this.clock = options.clock ?? (() => Date.now());
  }

  get size(): number {
    return this.buckets.size;
  }

  private pruneExpired(cutoffMs: number): number {
    let removed = 0;
    for (const [k, bucket] of this.buckets.entries()) {
      if (bucket.lastSeenMs <= cutoffMs) {
        this.buckets.delete(k);
        removed += 1;
        continue;
      }
      const active = bucket.timestamps.filter((t) => t > cutoffMs);
      if (active.length === 0) {
        this.buckets.delete(k);
        removed += 1;
      } else {
        bucket.timestamps = active;
      }
    }
    return removed;
  }

  check(key: string, nowMs?: number): RateLimitResult {
    const now = nowMs ?? this.clock();
    if (!Number.isFinite(now)) {
      throw new Error('Rate limiter timestamp must be finite.');
    }
    const cutoff = now - this.windowMs;
    const hashedKey = hashRateLimitKey(key);

    let entry = this.buckets.get(hashedKey);
    if (entry) {
      entry.timestamps = entry.timestamps.filter((t) => t > cutoff);
    } else {
      if (this.buckets.size >= this.maxEntries) {
        this.pruneExpired(cutoff);
      }
      // H-01: NEVER evict unexpired active/blocked buckets. Fail closed for new unknown keys.
      if (this.buckets.size >= this.maxEntries) {
        const retryAfterSeconds = Math.max(1, Math.ceil(this.windowMs / 1000));
        return {
          allowed: false,
          remaining: 0,
          limit: this.maxRequests,
          resetAtMs: now + this.windowMs,
          retryAfterSeconds,
          overflowed: true,
        };
      }
      entry = { timestamps: [], lastSeenMs: now };
    }

    entry.lastSeenMs = now;
    if (entry.timestamps.length >= this.maxRequests) {
      const oldest = entry.timestamps[0] ?? now;
      const resetAtMs = oldest + this.windowMs;
      const retryAfterSeconds = Math.max(1, Math.ceil((resetAtMs - now) / 1000));
      this.buckets.set(hashedKey, entry);
      return {
        allowed: false,
        remaining: 0,
        limit: this.maxRequests,
        resetAtMs,
        retryAfterSeconds,
      };
    }

    entry.timestamps.push(now);
    this.buckets.set(hashedKey, entry);
    const resetAtMs = (entry.timestamps[0] ?? now) + this.windowMs;
    return {
      allowed: true,
      remaining: Math.max(0, this.maxRequests - entry.timestamps.length),
      limit: this.maxRequests,
      resetAtMs,
      retryAfterSeconds: 0,
    };
  }
}

export interface ClientKeyOptions {
  trustProxyHeaders?: boolean;
  trustedProxyHops?: number;
  fallbackKey?: string;
}

/**
 * Extracts a rate-limit client key without trusting arbitrary forwarded headers.
 * - Default: returns 'untrusted-proxy:shared' (ignores X-Forwarded-For, X-Real-IP, Forwarded).
 * - Trusted proxy mode requires BOTH GRIDPULSE_TRUST_PROXY_HEADERS === 'true' AND an
 *   explicit canonical GRIDPULSE_TRUST_PROXY_HOPS integer in 1..10 (no silent default).
 * - Selects parts[parts.length - hops], validates with net.isIP(), and canonicalizes IPv6.
 */
export function extractClientKey(request: Request, options?: ClientKeyOptions): string {
  const trustProxy =
    options?.trustProxyHeaders ?? process.env.GRIDPULSE_TRUST_PROXY_HEADERS === 'true';
  const fallback = options?.fallbackKey ?? UNTRUSTED_PROXY_FALLBACK_KEY;

  if (!trustProxy) {
    return fallback;
  }

  const hops = resolveTrustedProxyHops(options?.trustedProxyHops);
  if (hops === null) {
    return fallback;
  }

  const xff = request.headers.get('x-forwarded-for');
  if (!xff) {
    return fallback;
  }
  const parts = xff
    .split(',')
    .map((p) => p.trim())
    .filter((p) => p.length > 0);
  if (parts.length < hops) {
    return fallback;
  }
  const candidate = parts[parts.length - hops];
  if (!candidate) {
    return fallback;
  }
  const normalized = canonicalizeIpAddress(candidate);
  if (!normalized) {
    return fallback;
  }
  return `ip:${normalized}`;
}

export function rateLimitedResponse(
  result: RateLimitResult,
  message: string,
  context?: { requestId?: string; route?: string },
): Response {
  const errorCode = result.overflowed ? 'RATE_LIMIT_CAPACITY' : 'RATE_LIMITED';
  const headers: Record<string, string> = {
    'Retry-After': String(result.retryAfterSeconds),
    'Cache-Control': 'no-store',
  };
  if (context?.requestId) {
    headers['x-request-id'] = context.requestId;
    emitStructuredLog('warn', 'api.rate_limited', {
      requestId: context.requestId,
      route: context.route,
      status: 429,
      errorCode,
      metadata: { retryAfterSeconds: result.retryAfterSeconds, overflowed: Boolean(result.overflowed) },
    });
  }
  return Response.json(
    {
      ok: false,
      error_code: errorCode,
      message,
    },
    {
      status: 429,
      headers,
    },
  );
}
