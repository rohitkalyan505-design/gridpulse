/**
 * GridPulse — Provider-Neutral Structured Logger & Correlation IDs (Stage 8B/8F, SEC-04)
 *
 * Guarantees:
 * - Emits compact single-line JSON records suitable for stdout log collectors.
 * - Redacts known secret/credential/cookie/authorization keys recursively.
 * - Never prints raw stack traces or environment variable values.
 * - Generates/propagates validated request correlation IDs (`x-request-id`).
 */

import crypto from 'node:crypto';

export type LogLevel = 'debug' | 'info' | 'warn' | 'error';

export interface StructuredLogEntry {
  timestampUtc: string;
  level: LogLevel;
  event: string;
  requestId?: string;
  jobId?: string;
  tenantId?: string;
  route?: string;
  status?: number;
  errorCode?: string;
  durationMs?: number;
  metadata?: Record<string, unknown>;
}

const SAFE_REQUEST_ID_RE = /^[A-Za-z0-9._-]{8,128}$/;

const SENSITIVE_KEY_RE =
  /(?:secret|password|token|apikey|api_key|authorization|cookie|private_?key|service_?role|credential|email)/i;

export function redactLogValue(value: unknown, depth = 0): unknown {
  if (depth > 5) return '[MAX_DEPTH]';
  if (value === null || value === undefined) return value;
  if (typeof value === 'boolean' || typeof value === 'number') {
    return Number.isFinite(value) || typeof value === 'boolean' ? value : String(value);
  }
  if (typeof value === 'string') {
    if (value.length > 512) return `${value.slice(0, 512)}...[TRUNCATED]`;
    return value;
  }
  if (Array.isArray(value)) {
    return value.slice(0, 25).map((item) => redactLogValue(item, depth + 1));
  }
  if (typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = SENSITIVE_KEY_RE.test(k) ? '[REDACTED]' : redactLogValue(v, depth + 1);
    }
    return out;
  }
  return String(value);
}

export function extractOrCreateRequestId(request?: Request): string {
  const incoming = request?.headers.get('x-request-id')?.trim();
  if (incoming && SAFE_REQUEST_ID_RE.test(incoming)) {
    return incoming;
  }
  return `req-${crypto.randomUUID()}`;
}

export interface LogSink {
  write(entry: StructuredLogEntry): void;
}

const defaultSink: LogSink = {
  write(entry) {
    const line = JSON.stringify(entry);
    if (entry.level === 'error' || entry.level === 'warn') {
      process.stderr.write(`${line}\n`);
    } else {
      process.stdout.write(`${line}\n`);
    }
  },
};

export function emitStructuredLog(
  level: LogLevel,
  event: string,
  fields: Omit<StructuredLogEntry, 'timestampUtc' | 'level' | 'event'> = {},
  sink: LogSink = defaultSink,
): StructuredLogEntry {
  const entry: StructuredLogEntry = {
    timestampUtc: new Date().toISOString(),
    level,
    event,
    ...(fields.requestId ? { requestId: fields.requestId } : {}),
    ...(fields.jobId ? { jobId: fields.jobId } : {}),
    ...(fields.tenantId ? { tenantId: fields.tenantId } : {}),
    ...(fields.route ? { route: fields.route } : {}),
    ...(typeof fields.status === 'number' ? { status: fields.status } : {}),
    ...(fields.errorCode ? { errorCode: fields.errorCode } : {}),
    ...(typeof fields.durationMs === 'number' ? { durationMs: fields.durationMs } : {}),
    ...(fields.metadata
      ? { metadata: redactLogValue(fields.metadata) as Record<string, unknown> }
      : {}),
  };
  sink.write(entry);
  return entry;
}
