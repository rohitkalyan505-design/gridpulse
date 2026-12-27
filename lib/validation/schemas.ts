/**
 * GridPulse — Strict Runtime Input Validation (Zero Extra Dependencies)
 * Stage 5.5 / 5.6 Operational Boundary Schemas
 */

export const WORKFLOW_STATES = [
  'OPEN',
  'ACKNOWLEDGED',
  'UNDER_REVIEW',
  'ACTION_PLANNED',
  'RESOLVED',
  'DISMISSED',
] as const;

export type WorkflowState = (typeof WORKFLOW_STATES)[number];

export class ValidationError extends Error {
  readonly status = 400;
  readonly code = 'VALIDATION_ERROR';

  constructor(message: string) {
    super(message);
    this.name = 'ValidationError';
  }
}

export function isWorkflowState(value: unknown): value is WorkflowState {
  return typeof value === 'string' && (WORKFLOW_STATES as readonly string[]).includes(value);
}

export function requireNonEmptyString(value: unknown, fieldName: string, maxLen = 200): string {
  if (typeof value !== 'string') {
    throw new ValidationError(`${fieldName} must be a string.`);
  }
  const trimmed = value.trim();
  if (!trimmed) {
    throw new ValidationError(`${fieldName} must be non-empty.`);
  }
  if (trimmed.length > maxLen) {
    throw new ValidationError(`${fieldName} exceeds maximum length (${maxLen}).`);
  }
  return trimmed;
}

export function optionalString(value: unknown, fieldName: string, maxLen = 2000): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'string') {
    throw new ValidationError(`${fieldName} must be a string or null.`);
  }
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (trimmed.length > maxLen) {
    throw new ValidationError(`${fieldName} exceeds maximum length (${maxLen}).`);
  }
  return trimmed;
}

export function requireStrictUtcIso(value: unknown, fieldName: string): string {
  const s = requireNonEmptyString(value, fieldName, 64);
  if (!/(?:Z|\+00:00)$/.test(s)) {
    throw new ValidationError(`${fieldName} must be strictly UTC (ending in Z or +00:00).`);
  }
  const ms = Date.parse(s);
  if (Number.isNaN(ms)) {
    throw new ValidationError(`${fieldName} is not a valid ISO-8601 timestamp.`);
  }
  return new Date(ms).toISOString();
}

const SAFE_RECOMMENDATION_ID_RE = /^rec-[0-9a-f]{24}$/;
const SAFE_ASSET_ID_RE = /^[A-Za-z0-9._-]+$/;

export function validateAssetId(value: unknown): string {
  if (typeof value !== 'string') {
    throw new ValidationError('assetId must be a string.');
  }
  if (!value || value !== value.trim() || value.length > 128) {
    throw new ValidationError(
      'assetId must be a trimmed non-empty string up to 128 characters.',
    );
  }
  if (!SAFE_ASSET_ID_RE.test(value) || value.includes('..')) {
    throw new ValidationError(
      'assetId may contain only letters, digits, dot, underscore, and hyphen (no "..").',
    );
  }
  return value;
}

export function validateRecommendationId(value: unknown): string {
  const s = requireNonEmptyString(value, 'recommendationId', 64);
  if (!SAFE_RECOMMENDATION_ID_RE.test(s)) {
    throw new ValidationError(
      'recommendationId must match deterministic format rec-<24 lowercase hex chars>.',
    );
  }
  return s;
}

export interface TransitionRequest {
  targetState: WorkflowState;
  expectedVersion: number;
  reason: string | null;
  resolutionNotes: string | null;
  actionPlanSummary: string | null;
  assigneeUid: string | null;
  idempotencyKey: string | null;
}

export function parseTransitionRequest(body: unknown): TransitionRequest {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    throw new ValidationError('Request body must be a JSON object.');
  }
  const b = body as Record<string, unknown>;
  if (!isWorkflowState(b.targetState)) {
    throw new ValidationError(
      `targetState must be one of: ${WORKFLOW_STATES.join(', ')}.`,
    );
  }
  if (
    typeof b.expectedVersion !== 'number' ||
    !Number.isInteger(b.expectedVersion) ||
    b.expectedVersion < 1
  ) {
    throw new ValidationError('expectedVersion must be a positive integer.');
  }
  return {
    targetState: b.targetState,
    expectedVersion: b.expectedVersion,
    reason: optionalString(b.reason, 'reason', 2000),
    resolutionNotes: optionalString(b.resolutionNotes, 'resolutionNotes', 4000),
    actionPlanSummary: optionalString(b.actionPlanSummary, 'actionPlanSummary', 4000),
    assigneeUid: optionalString(b.assigneeUid, 'assigneeUid', 128),
    idempotencyKey: optionalString(b.idempotencyKey, 'idempotencyKey', 128),
  };
}
