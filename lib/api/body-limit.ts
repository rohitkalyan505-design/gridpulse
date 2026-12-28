/**
 * GridPulse — Bounded Request-Body Reader (Stage 8B, SEC-03)
 *
 * Enforces an explicit encoded byte limit while reading Request bodies so
 * oversized payloads are rejected with HTTP 413 PAYLOAD_TOO_LARGE before
 * allocating unbounded buffers or invoking JSON.parse().
 */

import { HttpError } from '@/lib/api/errors';
import { ValidationError } from '@/lib/validation/schemas';

export const DEFAULT_JSON_BODY_MAX_BYTES = 64 * 1024; // 64 KiB
export const DEFAULT_CSV_RAW_MAX_BYTES = 10 * 1024 * 1024; // 10 MiB raw CSV (matches csv_adapter.py)
// +2 MiB envelope overhead allows JSON escaping of a full 10 MiB raw CSV payload + mapping metadata.
export const DEFAULT_CSV_ENVELOPE_MAX_BYTES = 12 * 1024 * 1024; // 12 MiB JSON envelope
export const DEFAULT_CSV_UPLOAD_MAX_BYTES = DEFAULT_CSV_RAW_MAX_BYTES;

export async function readBoundedTextBody(
  request: Request,
  maxBytes: number,
  options?: { allowEmpty?: boolean },
): Promise<string> {
  if (!Number.isInteger(maxBytes) || maxBytes < 1) {
    throw new Error('maxBytes must be a positive integer.');
  }

  const contentLengthHeader = request.headers.get('content-length');
  if (contentLengthHeader !== null && /^\d+$/.test(contentLengthHeader.trim())) {
    const declared = Number(contentLengthHeader.trim());
    if (Number.isFinite(declared) && declared > maxBytes) {
      throw new HttpError(
        413,
        'PAYLOAD_TOO_LARGE',
        `Request body exceeds maximum allowed size of ${maxBytes} bytes.`,
      );
    }
  }

  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  if (request.body) {
    const reader = request.body.getReader();
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!value || value.byteLength === 0) continue;
        totalBytes += value.byteLength;
        if (totalBytes > maxBytes) {
          await reader.cancel().catch(() => undefined);
          throw new HttpError(
            413,
            'PAYLOAD_TOO_LARGE',
            `Request body exceeds maximum allowed size of ${maxBytes} bytes.`,
          );
        }
        chunks.push(value);
      }
    } finally {
      reader.releaseLock();
    }
  }

  if (totalBytes === 0) {
    if (options?.allowEmpty) return '';
    throw new ValidationError('Request body must be a non-empty JSON object.');
  }

  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }

  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(combined);
  } catch {
    throw new ValidationError('Request body must be valid UTF-8.');
  }
}

export async function readBoundedJsonBody(
  request: Request,
  maxBytes: number = DEFAULT_JSON_BODY_MAX_BYTES,
): Promise<unknown> {
  const text = await readBoundedTextBody(request, maxBytes, { allowEmpty: false });
  if (!text.trim()) {
    throw new ValidationError('Request body must be a non-empty JSON object.');
  }
  try {
    return JSON.parse(text);
  } catch {
    throw new ValidationError('Malformed JSON request body.');
  }
}
