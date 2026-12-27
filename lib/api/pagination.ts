/**
 * GridPulse — Strict API Pagination & Offset Cursor Validation (Stage 6.1 / L-01 Hardened)
 *
 * IMPORTANT (M-04 Limitation):
 * - The v1 cursor is a canonical base64url-encoded offset ({"v":1,"o":<offset>}).
 * - It is NOT opaque and NOT tamper-proof.
 * - Concurrent insertions or deletions before `offset` can duplicate or skip items.
 * - Tenant isolation and authorization MUST always execute before pagination.
 * - Stage 7 database-backed repositories should adopt keyset pagination (sortKey, id)
 *   with optional HMAC integrity tags.
 */

import { ValidationError } from '@/lib/validation/schemas';

export const DEFAULT_PAGE_LIMIT = 50;
export const MAX_PAGE_LIMIT = 100;
export const MAX_PAGE_OFFSET = 1_000_000;

export interface PageRequest {
  limit: number;
  offset: number;
}

export interface PageMetadata {
  limit: number;
  offset: number;
  returned: number;
  total: number;
  hasMore: boolean;
  nextCursor: string | null;
}

const STRICT_INT_RE = /^[0-9]+$/;
// L-01: Strict unpadded base64url alphabet only (no '=', whitespace, newlines, or non-alphabet chars).
const STRICT_BASE64URL_RE = /^[A-Za-z0-9_-]+$/;

export function parsePageLimit(
  raw: unknown,
  options?: { defaultLimit?: number; maxLimit?: number },
): number {
  const defaultLimit = options?.defaultLimit ?? DEFAULT_PAGE_LIMIT;
  const maxLimit = options?.maxLimit ?? MAX_PAGE_LIMIT;

  if (raw === null || raw === undefined || raw === '') {
    return defaultLimit;
  }
  if (typeof raw === 'boolean') {
    throw new ValidationError('limit must be an integer, not a boolean.');
  }
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (trimmed.toLowerCase() === 'true' || trimmed.toLowerCase() === 'false') {
      throw new ValidationError('limit must be an integer, not a boolean string.');
    }
    if (!STRICT_INT_RE.test(trimmed)) {
      throw new ValidationError(`Invalid limit '${raw}': must be a positive integer.`);
    }
    const parsed = Number(trimmed);
    if (!Number.isSafeInteger(parsed) || parsed < 1 || parsed > maxLimit) {
      throw new ValidationError(`limit must be between 1 and ${maxLimit}.`);
    }
    return parsed;
  }
  if (typeof raw === 'number') {
    if (!Number.isSafeInteger(raw) || raw < 1 || raw > maxLimit) {
      throw new ValidationError(`limit must be an integer between 1 and ${maxLimit}.`);
    }
    return raw;
  }
  throw new ValidationError('limit must be an integer.');
}

export function encodePageCursor(offset: number): string {
  if (!Number.isSafeInteger(offset) || offset < 0 || offset > MAX_PAGE_OFFSET) {
    throw new Error(`Cursor offset must be an integer between 0 and ${MAX_PAGE_OFFSET}.`);
  }
  return Buffer.from(JSON.stringify({ v: 1, o: offset }), 'utf8').toString('base64url');
}

export function decodePageCursor(raw: unknown): number {
  if (raw === null || raw === undefined || raw === '') {
    return 0;
  }
  if (typeof raw !== 'string') {
    throw new ValidationError('cursor must be a valid base64url string.');
  }
  if (raw.length === 0 || raw.length > 128) {
    throw new ValidationError('cursor is malformed or exceeds maximum length.');
  }
  // Reject ANY whitespace, newline, '=' padding, or invalid alphabet character BEFORE decoding.
  if (!STRICT_BASE64URL_RE.test(raw)) {
    throw new ValidationError('cursor must use canonical unpadded base64url encoding.');
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(raw, 'base64url').toString('utf8'));
  } catch {
    throw new ValidationError('cursor could not be decoded.');
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new ValidationError('cursor payload is invalid.');
  }
  const obj = parsed as Record<string, unknown>;
  const keys = Object.keys(obj);
  if (
    keys.length !== 2 ||
    obj.v !== 1 ||
    typeof obj.o !== 'number' ||
    !Number.isSafeInteger(obj.o) ||
    obj.o < 0 ||
    obj.o > MAX_PAGE_OFFSET
  ) {
    throw new ValidationError('cursor payload is invalid or exceeds operational offset limit.');
  }
  // Enforce exact canonical round-trip encoding (rejects trailing non-zero padding bits or key reordering).
  if (encodePageCursor(obj.o) !== raw) {
    throw new ValidationError('cursor encoding is non-canonical.');
  }
  return obj.o;
}

export function parsePageRequest(
  searchParams: URLSearchParams,
  options?: { defaultLimit?: number; maxLimit?: number },
): PageRequest {
  const limit = parsePageLimit(searchParams.get('limit'), options);
  const offset = decodePageCursor(searchParams.get('cursor'));
  return { limit, offset };
}

export function paginateArray<T>(
  items: readonly T[],
  page: PageRequest,
): { items: T[]; pagination: PageMetadata } {
  const total = items.length;
  const sliced = items.slice(page.offset, page.offset + page.limit);
  const nextOffset = page.offset + sliced.length;
  const hasMore = nextOffset < total;
  return {
    items: [...sliced],
    pagination: {
      limit: page.limit,
      offset: page.offset,
      returned: sliced.length,
      total,
      hasMore,
      nextCursor: hasMore && nextOffset <= MAX_PAGE_OFFSET ? encodePageCursor(nextOffset) : null,
    },
  };
}
