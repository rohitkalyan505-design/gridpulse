/**
 * GridPulse — Scientific Pipeline Server Client (Stage 5.8)
 * Connects Next.js server boundaries to the Python ScientificServiceHandler
 * with strict shared-secret headers, idempotency keys, and safe failure mapping.
 * Never retries unsafe operational mutations automatically.
 */

export interface ScientificBridgeStatus {
  configured: boolean;
  endpoint: string | null;
}

function isRealSecret(val: string | undefined): val is string {
  if (!val || !val.trim()) return false;
  const low = val.toLowerCase();
  return !low.includes('placeholder') && val.trim().length >= 16;
}

export function getScientificBridgeStatus(): ScientificBridgeStatus {
  const url = process.env.SCIENTIFIC_SERVICE_URL;
  const key = process.env.SCIENTIFIC_SERVICE_API_KEY;
  const configured = Boolean(url && url.trim() && isRealSecret(key));
  return {
    configured,
    endpoint: configured ? url!.replace(/\/+$/, '') : null,
  };
}

export const DEFAULT_BRIDGE_TIMEOUT_MS = 15_000;

export async function invokeScientificPipelineBridge(params: {
  payload: Record<string, unknown>;
  idempotencyKey: string;
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}): Promise<
  | { ok: true; status: number; data: unknown }
  | { ok: false; status: number; errorCode: string; message: string }
> {
  const status = getScientificBridgeStatus();
  const key = process.env.SCIENTIFIC_SERVICE_API_KEY;
  if (!status.configured || !status.endpoint || !key) {
    return {
      ok: false,
      status: 503,
      errorCode: 'SCIENTIFIC_BRIDGE_NOT_CONFIGURED',
      message:
        'SCIENTIFIC_SERVICE_URL and a non-placeholder SCIENTIFIC_SERVICE_API_KEY are required.',
    };
  }
  const doFetch = params.fetchImpl ?? fetch;
  const timeoutMs = params.timeoutMs ?? DEFAULT_BRIDGE_TIMEOUT_MS;
  try {
    const res = await doFetch(`${status.endpoint}/v1/pipeline/run`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-GridPulse-Service-Key': key,
        'Idempotency-Key': params.idempotencyKey,
      },
      body: JSON.stringify(params.payload),
      signal: AbortSignal.timeout(timeoutMs),
    });
    const parsed = (await res.json()) as Record<string, unknown>;
    if (!res.ok || parsed.ok === false) {
      return {
        ok: false,
        status: res.status,
        errorCode:
          typeof parsed.error_code === 'string' ? parsed.error_code : 'BRIDGE_ERROR',
        message:
          typeof parsed.message === 'string'
            ? parsed.message
            : 'Scientific bridge rejected the request.',
      };
    }
    return { ok: true, status: res.status, data: parsed.result };
  } catch {
    return {
      ok: false,
      status: 502,
      errorCode: 'BRIDGE_UNREACHABLE',
      message: 'Python scientific service bridge could not be reached.',
    };
  }
}
