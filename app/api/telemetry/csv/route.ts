/**
 * GridPulse — Provider-Independent HTTP CSV Ingestion Contract Endpoint (Stage 8E / 8I / 8K)
 *
 * Supported Transports:
 * 1. **Preferred — Raw `Content-Type: text/csv`** (max 10 MiB raw UTF-8 bytes, zero JSON
 *    escaping expansion) with explicit headers:
 *      - `x-gridpulse-asset-id`
 *      - `x-gridpulse-interval-seconds`
 *      - `x-gridpulse-mapping` (JSON object matching CsvColumnMapping)
 *      - optional `x-gridpulse-strict` (`true`/`false`, default `false`)
 *      - optional `x-gridpulse-strict-headers` (`true`/`false`, default `true`)
 * 2. **Backward-compatible — `Content-Type: application/json`** (max 12 MiB JSON envelope,
 *    10 MiB raw CSV bytes; note that quote/newline/control-heavy CSVs expand under JSON
 *    escaping and should migrate to `text/csv` transport).
 *
 * Security & Honesty Rules:
 * - Enforces CSRF, pre-auth + per-account rate limiting, server-verified auth,
 *   RBAC (`pipeline:run`), tenant isolation, strict UTF-8, streaming byte limits,
 *   explicit column mapping, and measurement-specific case-sensitive unit validation.
 * - NEVER duplicates Python's scientific CSV parser (`scientific/ingestion/csv_adapter.py`).
 * - Delegates actual parsing to Python POST /v1/ingestion/csv when configured;
 *   otherwise fails closed with HTTP 503 SCIENTIFIC_BRIDGE_NOT_CONFIGURED.
 * - Persistence status is explicitly reported as NONE_DEVELOPMENT_ONLY until Stage 8D.
 */

import crypto from 'node:crypto';
import { NextResponse } from 'next/server';
import {
  DEFAULT_CSV_ENVELOPE_MAX_BYTES,
  DEFAULT_CSV_RAW_MAX_BYTES,
  readBoundedJsonBody,
  readBoundedTextBody,
} from '@/lib/api/body-limit';
import { enforceSameOriginCsrf } from '@/lib/api/csrf';
import { HttpError, toSafeErrorPayload } from '@/lib/api/errors';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { verifyRequestActor } from '@/lib/auth/session';
import { emitStructuredLog, extractOrCreateRequestId } from '@/lib/observability/logger';
import { requirePermission, requireTenantAccess } from '@/lib/permissions/roles';
import { ALLOWED_UNITS_BY_CHANNEL_TAG } from '@/lib/product/catalog';
import { validateAssetId, ValidationError } from '@/lib/validation/schemas';
import { getScientificBridgeStatus } from '@/services/analytics/pipeline-client';

const preAuthLimiter = new InMemoryRateLimiter({ maxRequests: 60, windowMs: 60_000 });
const uploadLimiter = new InMemoryRateLimiter({ maxRequests: 30, windowMs: 60_000 });

const OFFSET_RE = /^(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;

export const DEFAULT_CSV_BRIDGE_TIMEOUT_MS = 15_000;

export interface ValidatedCsvUploadRequest {
  transport: 'text/csv' | 'application/json';
  assetId: string;
  nominalIntervalSeconds: number;
  csvContent: string;
  rawSourceSha256: string;
  byteLength: number;
  mapping: {
    asset_id_column: string;
    timestamp_column: string;
    measurement_columns: Record<string, string>;
    unit_map: Record<string, string>;
    source_utc_offset?: string;
  };
  strict: boolean;
  strictHeaders: boolean;
}

function validateMappingObject(rawMapping: unknown): ValidatedCsvUploadRequest['mapping'] {
  if (!rawMapping || typeof rawMapping !== 'object' || Array.isArray(rawMapping)) {
    throw new ValidationError('Explicit mapping object is required (no header guessing).');
  }
  const m = rawMapping as Record<string, unknown>;
  if (typeof m.asset_id_column !== 'string' || !m.asset_id_column.trim()) {
    throw new ValidationError('mapping.asset_id_column must be a non-empty string.');
  }
  if (typeof m.timestamp_column !== 'string' || !m.timestamp_column.trim()) {
    throw new ValidationError('mapping.timestamp_column must be a non-empty string.');
  }
  if (
    !m.measurement_columns ||
    typeof m.measurement_columns !== 'object' ||
    Array.isArray(m.measurement_columns) ||
    Object.keys(m.measurement_columns).length === 0
  ) {
    throw new ValidationError('mapping.measurement_columns must be a non-empty object.');
  }
  if (!m.unit_map || typeof m.unit_map !== 'object' || Array.isArray(m.unit_map)) {
    throw new ValidationError(
      'mapping.unit_map must be an object keyed by CSV column name with explicit case-sensitive units.',
    );
  }

  const rawMeasurementCols = m.measurement_columns as Record<string, unknown>;
  const rawUnitMap = m.unit_map as Record<string, unknown>;
  const reserved = new Set([m.asset_id_column, m.timestamp_column]);
  const seenTags = new Set<string>();

  const measurementColumns: Record<string, string> = {};
  const unitMap: Record<string, string> = {};

  for (const col of Object.keys(rawMeasurementCols)) {
    if (!col.trim()) {
      throw new ValidationError('Every mapping.measurement_columns key must be a non-empty column name.');
    }
    if (reserved.has(col)) {
      throw new ValidationError(
        `Column '${col}' cannot be mapped as both identifier and measurement.`,
      );
    }
    const rawTag = rawMeasurementCols[col];
    if (typeof rawTag !== 'string' || !rawTag.trim()) {
      throw new ValidationError(`mapping.measurement_columns['${col}'] must be a non-empty channel tag.`);
    }
    const normTag = rawTag.trim().toLowerCase();
    if (!Object.hasOwn(ALLOWED_UNITS_BY_CHANNEL_TAG, normTag)) {
      throw new ValidationError(`Unsupported channel tag '${rawTag}' for column '${col}'.`);
    }
    if (seenTags.has(normTag)) {
      throw new ValidationError(`Ambiguous duplicate channel tag mapping for '${rawTag}'.`);
    }
    seenTags.add(normTag);

    if (!Object.hasOwn(rawUnitMap, col)) {
      throw new ValidationError(
        `Missing explicit unit declaration in mapping.unit_map for CSV column '${col}'.`,
      );
    }
    const rawUnit = rawUnitMap[col];
    if (typeof rawUnit !== 'string' || !rawUnit.trim()) {
      throw new ValidationError(`mapping.unit_map['${col}'] must be a non-empty string.`);
    }
    const cleanUnit = rawUnit.trim();
    const allowedUnits = ALLOWED_UNITS_BY_CHANNEL_TAG[normTag];
    if (!allowedUnits.includes(cleanUnit)) {
      throw new ValidationError(
        `Unsupported unit '${cleanUnit}' for column '${col}' (channel '${rawTag}'). Allowed units: ${allowedUnits.join(', ')}.`,
      );
    }
    measurementColumns[col] = rawTag;
    unitMap[col] = cleanUnit;
  }

  for (const unitCol of Object.keys(rawUnitMap)) {
    if (!Object.hasOwn(rawMeasurementCols, unitCol)) {
      throw new ValidationError(`mapping.unit_map contains unmapped column '${unitCol}'.`);
    }
  }

  let sourceUtcOffset: string | undefined;
  if (m.source_utc_offset !== undefined && m.source_utc_offset !== null) {
    if (typeof m.source_utc_offset !== 'string' || !OFFSET_RE.test(m.source_utc_offset.trim())) {
      throw new ValidationError("mapping.source_utc_offset must match 'Z' or '±HH:MM'.");
    }
    sourceUtcOffset = m.source_utc_offset.trim();
  }

  return {
    asset_id_column: m.asset_id_column,
    timestamp_column: m.timestamp_column,
    measurement_columns: measurementColumns,
    unit_map: unitMap,
    ...(sourceUtcOffset ? { source_utc_offset: sourceUtcOffset } : {}),
  };
}

function parseOptionalHeaderBool(raw: string | null, name: string, fallback: boolean): boolean {
  if (raw === null || raw.trim() === '') return fallback;
  const low = raw.trim().toLowerCase();
  if (low === 'true') return true;
  if (low === 'false') return false;
  throw new ValidationError(`${name} header must be 'true' or 'false'.`);
}

export function parseCsvUploadPayload(body: unknown): ValidatedCsvUploadRequest {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    throw new ValidationError('Request body must be a JSON object.');
  }
  const obj = body as Record<string, unknown>;
  const assetId = validateAssetId(obj.assetId);

  if (
    typeof obj.nominal_interval_seconds !== 'number' ||
    !Number.isFinite(obj.nominal_interval_seconds) ||
    obj.nominal_interval_seconds <= 0
  ) {
    throw new ValidationError('nominal_interval_seconds must be a strictly positive finite number.');
  }
  if (typeof obj.csvContent !== 'string' || obj.csvContent.length === 0) {
    throw new ValidationError('csvContent must be a non-empty UTF-8 CSV string.');
  }
  const rawBytes = Buffer.from(obj.csvContent, 'utf8');
  if (rawBytes.byteLength > DEFAULT_CSV_RAW_MAX_BYTES) {
    throw new HttpError(
      413,
      'PAYLOAD_TOO_LARGE',
      `Raw csvContent exceeds maximum allowed size of ${DEFAULT_CSV_RAW_MAX_BYTES} bytes.`,
    );
  }
  const mapping = validateMappingObject(obj.mapping);
  if (obj.strict !== undefined && typeof obj.strict !== 'boolean') {
    throw new ValidationError('strict must be a boolean when provided.');
  }
  if (obj.strict_headers !== undefined && typeof obj.strict_headers !== 'boolean') {
    throw new ValidationError('strict_headers must be a boolean when provided.');
  }
  return {
    transport: 'application/json',
    assetId,
    nominalIntervalSeconds: obj.nominal_interval_seconds,
    csvContent: obj.csvContent,
    rawSourceSha256: crypto.createHash('sha256').update(rawBytes).digest('hex'),
    byteLength: rawBytes.byteLength,
    mapping,
    strict: obj.strict ?? false,
    strictHeaders: obj.strict_headers ?? true,
  };
}

async function parseRawCsvTransport(request: Request): Promise<ValidatedCsvUploadRequest> {
  const assetId = validateAssetId(request.headers.get('x-gridpulse-asset-id'));
  const rawInterval = request.headers.get('x-gridpulse-interval-seconds');
  if (!rawInterval || !rawInterval.trim()) {
    throw new ValidationError('x-gridpulse-interval-seconds header is required.');
  }
  const nominalIntervalSeconds = Number(rawInterval.trim());
  if (!Number.isFinite(nominalIntervalSeconds) || nominalIntervalSeconds <= 0) {
    throw new ValidationError('x-gridpulse-interval-seconds must be a strictly positive finite number.');
  }
  const rawMappingHeader = request.headers.get('x-gridpulse-mapping');
  if (!rawMappingHeader || !rawMappingHeader.trim()) {
    throw new ValidationError('x-gridpulse-mapping JSON header is required.');
  }
  let rawMapping: unknown;
  try {
    rawMapping = JSON.parse(rawMappingHeader);
  } catch {
    throw new ValidationError('Malformed x-gridpulse-mapping JSON header.');
  }
  const mapping = validateMappingObject(rawMapping);
  const strict = parseOptionalHeaderBool(request.headers.get('x-gridpulse-strict'), 'x-gridpulse-strict', false);
  const strictHeaders = parseOptionalHeaderBool(
    request.headers.get('x-gridpulse-strict-headers'),
    'x-gridpulse-strict-headers',
    true,
  );

  const csvContent = await readBoundedTextBody(request, DEFAULT_CSV_RAW_MAX_BYTES, { allowEmpty: false });
  const rawBytes = Buffer.from(csvContent, 'utf8');
  return {
    transport: 'text/csv',
    assetId,
    nominalIntervalSeconds,
    csvContent,
    rawSourceSha256: crypto.createHash('sha256').update(rawBytes).digest('hex'),
    byteLength: rawBytes.byteLength,
    mapping,
    strict,
    strictHeaders,
  };
}

export async function POST(request: Request) {
  const requestId = extractOrCreateRequestId(request);
  try {
    enforceSameOriginCsrf(request);
    const preRate = preAuthLimiter.check(`pre-csv:${extractClientKey(request)}`);
    if (!preRate.allowed) {
      return rateLimitedResponse(preRate, 'Too many CSV ingestion requests.', {
        requestId,
        route: '/api/telemetry/csv',
      });
    }

    const actor = await verifyRequestActor(request);
    const rate = uploadLimiter.check(`csv:${actor.tenantId}:${actor.uid}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many CSV ingestion requests for this account.', {
        requestId,
        route: '/api/telemetry/csv',
      });
    }
    requirePermission(actor, 'pipeline:run');

    const url = new URL(request.url);
    const targetTenant = url.searchParams.get('tenantId') ?? actor.tenantId;
    requireTenantAccess(actor, targetTenant);

    const contentType = (request.headers.get('content-type') ?? '').split(';', 1)[0].trim().toLowerCase();
    const parsed =
      contentType === 'text/csv'
        ? await parseRawCsvTransport(request)
        : parseCsvUploadPayload(await readBoundedJsonBody(request, DEFAULT_CSV_ENVELOPE_MAX_BYTES));

    const bridge = getScientificBridgeStatus();
    if (!bridge.configured || !bridge.endpoint) {
      emitStructuredLog('warn', 'telemetry.csv.bridge_unconfigured', {
        requestId,
        tenantId: targetTenant,
        route: '/api/telemetry/csv',
        status: 503,
        metadata: {
          transport: parsed.transport,
          assetId: parsed.assetId,
          rawSourceSha256: parsed.rawSourceSha256,
          byteLength: parsed.byteLength,
        },
      });
      return NextResponse.json(
        {
          ok: false,
          error_code: 'SCIENTIFIC_BRIDGE_NOT_CONFIGURED',
          message:
            'CSV contract validated, but scientific parsing requires the Python bridge (POST /v1/ingestion/csv wrapping csv_adapter.py). No telemetry was parsed or persisted.',
          persistenceStatus: 'NONE_DEVELOPMENT_ONLY',
          transport: parsed.transport,
          validation: {
            assetId: parsed.assetId,
            rawSourceSha256: parsed.rawSourceSha256,
            byteLength: parsed.byteLength,
          },
        },
        { status: 503, headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
      );
    }

    const serviceKey = process.env.SCIENTIFIC_SERVICE_API_KEY!;
    let upstreamRes: Response;
    try {
      upstreamRes =
        parsed.transport === 'text/csv'
          ? await fetch(`${bridge.endpoint}/v1/ingestion/csv`, {
              method: 'POST',
              headers: {
                'Content-Type': 'text/csv',
                'X-GridPulse-Service-Key': serviceKey,
                'X-Request-Id': requestId,
                'X-GridPulse-Tenant-Id': targetTenant,
                'X-GridPulse-Asset-Id': parsed.assetId,
                'X-GridPulse-Interval-Seconds': String(parsed.nominalIntervalSeconds),
                'X-GridPulse-Mapping': JSON.stringify(parsed.mapping),
                'X-GridPulse-Strict': String(parsed.strict),
                'X-GridPulse-Strict-Headers': String(parsed.strictHeaders),
              },
              body: parsed.csvContent,
              signal: AbortSignal.timeout(DEFAULT_CSV_BRIDGE_TIMEOUT_MS),
            })
          : await fetch(`${bridge.endpoint}/v1/ingestion/csv`, {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                'X-GridPulse-Service-Key': serviceKey,
                'X-Request-Id': requestId,
              },
              body: JSON.stringify({
                tenant_id: targetTenant,
                expected_asset_id: parsed.assetId,
                nominal_interval_seconds: parsed.nominalIntervalSeconds,
                raw_csv: parsed.csvContent,
                mapping: parsed.mapping,
                strict: parsed.strict,
                strict_headers: parsed.strictHeaders,
              }),
              signal: AbortSignal.timeout(DEFAULT_CSV_BRIDGE_TIMEOUT_MS),
            });
    } catch {
      return NextResponse.json(
        {
          ok: false,
          error_code: 'BRIDGE_UNREACHABLE',
          message: 'Python scientific CSV ingestion bridge could not be reached.',
          persistenceStatus: 'NONE_DEVELOPMENT_ONLY',
        },
        { status: 502, headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
      );
    }

    const upstreamBody = (await upstreamRes.json().catch(() => null)) as Record<string, unknown> | null;
    return NextResponse.json(
      {
        ok: upstreamRes.ok,
        persistenceStatus: 'NONE_DEVELOPMENT_ONLY',
        transport: parsed.transport,
        rawSourceSha256: parsed.rawSourceSha256,
        result: upstreamBody,
      },
      { status: upstreamRes.status, headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog(safe.status >= 500 ? 'error' : 'warn', 'telemetry.csv.failed', {
      requestId,
      route: '/api/telemetry/csv',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}
