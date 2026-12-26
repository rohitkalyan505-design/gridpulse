/**
 * GridPulse — Safe HTTP Error Mapping (Stage 5.5 / 5.9)
 * Ensures API routes never expose stack traces, secrets, or internal credentials.
 */

import { AuthenticationError } from '@/lib/auth/session';
import { AuthorizationError } from '@/lib/permissions/roles';
import {
  StorageConflictError,
  StorageIntegrityError,
  StorageNotConfiguredError,
} from '@/lib/supabase/storage';
import { ValidationError } from '@/lib/validation/schemas';

export class HttpError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = 'HttpError';
    this.status = status;
    this.code = code;
  }
}

export function toSafeErrorPayload(err: unknown): {
  status: number;
  body: { ok: false; error_code: string; message: string };
} {
  if (
    err instanceof AuthenticationError ||
    err instanceof AuthorizationError ||
    err instanceof StorageNotConfiguredError ||
    err instanceof StorageConflictError ||
    err instanceof StorageIntegrityError ||
    err instanceof ValidationError ||
    err instanceof HttpError
  ) {
    return {
      status: err.status,
      body: { ok: false, error_code: err.code, message: err.message },
    };
  }
  return {
    status: 500,
    body: {
      ok: false,
      error_code: 'INTERNAL_ERROR',
      message: 'The request could not be completed safely.',
    },
  };
}
