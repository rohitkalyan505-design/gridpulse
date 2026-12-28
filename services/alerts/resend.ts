/**
 * GridPulse — Resend Email Notification & Owner Summary Adapter (Stage 9, Phase I)
 *
 * Security & Reliability Invariants:
 * - Zero third-party SDK installs (native fetch + AbortSignal.timeout).
 * - API key is NEVER logged, returned in receipts, or echoed in error messages.
 * - Strict HTML escaping on all dynamic fields (prevents email HTML injection).
 * - Routes only HIGH/URGENT priorities on alert `send()` by default.
 * - Supports bounded in-memory duplicate suppression per dedupeKey.
 * - Respects HTTP 429 / Retry-After; NEVER claims delivery on failure.
 * - Verified Resend Free tier limits: 3,000 emails/month, 100 emails/day.
 */

import type {
  NotificationAdapter,
  NotificationDeliveryReceipt,
  NotificationMessage,
} from '@/services/alerts/notifications';

export const DEFAULT_RESEND_TIMEOUT_MS = 10_000;
export const DEFAULT_RESEND_ALLOWED_PRIORITIES = new Set<string>(['HIGH', 'URGENT']);
const MAX_DEDUPE_CACHE_SIZE = 2_000;
const BASIC_EMAIL_RE = /^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/;

function isRealSecret(val: string | undefined): val is string {
  if (!val || !val.trim()) return false;
  const low = val.trim().toLowerCase();
  return !low.includes('placeholder') && !low.includes('your_resend');
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function parseRetryAfterHeader(value: string | null): number | undefined {
  if (!value) return undefined;
  const n = Number(value.trim());
  if (Number.isFinite(n) && n > 0) return Math.ceil(n);
  return undefined;
}

export function getResendConfigStatus(): {
  configured: boolean;
  fromDomainConfigured: boolean;
  liveVerified: false;
} {
  const keyOk = isRealSecret(process.env.RESEND_API_KEY);
  const from = process.env.RESEND_FROM_EMAIL?.trim() ?? '';
  const fromOk = isRealSecret(from) && BASIC_EMAIL_RE.test(from);
  return {
    configured: keyOk && fromOk,
    fromDomainConfigured: fromOk,
    liveVerified: false,
  };
}

export interface OwnerSummaryEmailPayload {
  recipientEmail: string;
  organizationName: string;
  periodLabel: string;
  assetsMonitored: number;
  openHighAlerts: number;
  openUrgentAlerts: number;
  isSyntheticData: boolean;
  dedupeKey?: string;
}

export class ResendEmailAdapter implements NotificationAdapter {
  readonly providerName = 'resend_email';

  private readonly apiKey: string | null;
  private readonly fromEmail: string | null;
  private readonly allowedPriorities: ReadonlySet<string>;
  private readonly allowedTenantIds?: ReadonlySet<string>;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly dedupeChecker?: (dedupeKey: string) => Promise<boolean>;
  private readonly onReceipt?: (info: {
    dedupeKey: string;
    to: string;
    receipt: NotificationDeliveryReceipt;
  }) => Promise<void>;
  private readonly dedupeKeys = new Set<string>();

  constructor(options?: {
    apiKey?: string;
    fromEmail?: string;
    allowedPriorities?: readonly string[];
    allowedTenantIds?: readonly string[];
    timeoutMs?: number;
    fetchImpl?: typeof fetch;
    dedupeChecker?: (dedupeKey: string) => Promise<boolean>;
    onReceipt?: (info: {
      dedupeKey: string;
      to: string;
      receipt: NotificationDeliveryReceipt;
    }) => Promise<void>;
  }) {
    const rawKey = options?.apiKey ?? process.env.RESEND_API_KEY;
    const rawFrom = options?.fromEmail ?? process.env.RESEND_FROM_EMAIL;
    this.apiKey = isRealSecret(rawKey) ? rawKey.trim() : null;
    this.fromEmail =
      isRealSecret(rawFrom) && BASIC_EMAIL_RE.test(rawFrom.trim()) ? rawFrom.trim() : null;
    this.allowedPriorities = options?.allowedPriorities
      ? new Set(options.allowedPriorities.map((p) => p.toUpperCase()))
      : DEFAULT_RESEND_ALLOWED_PRIORITIES;
    this.allowedTenantIds = options?.allowedTenantIds
      ? new Set(options.allowedTenantIds)
      : undefined;
    this.timeoutMs = options?.timeoutMs ?? DEFAULT_RESEND_TIMEOUT_MS;
    this.fetchImpl = options?.fetchImpl ?? fetch;
    this.dedupeChecker = options?.dedupeChecker;
    this.onReceipt = options?.onReceipt;
  }

  get isConfigured(): boolean {
    return this.apiKey !== null && this.fromEmail !== null;
  }

  private rememberDedupe(key: string): void {
    if (this.dedupeKeys.size >= MAX_DEDUPE_CACHE_SIZE) {
      const oldest = this.dedupeKeys.values().next().value;
      if (oldest !== undefined) this.dedupeKeys.delete(oldest);
    }
    this.dedupeKeys.add(key);
  }

  private async dispatchEmail(params: {
    to: string;
    subject: string;
    text: string;
    html: string;
    dedupeKey: string;
  }): Promise<NotificationDeliveryReceipt> {
    if (!this.apiKey || !this.fromEmail) {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Resend is not configured (missing API key or verified sender email); delivery NOT attempted.',
      };
    }
    if (!BASIC_EMAIL_RE.test(params.to)) {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Invalid recipient email format.',
      };
    }
    let externallySeen = false;
    if (this.dedupeChecker) {
      try {
        externallySeen = await this.dedupeChecker(params.dedupeKey);
      } catch {
        return {
          delivered: false,
          provider: this.providerName,
          suppressed: true,
          reason: 'Deduplication check failed; delivery suppressed safely to prevent duplicates.',
        };
      }
    }
    if (this.dedupeKeys.has(params.dedupeKey) || externallySeen) {
      return {
        delivered: false,
        provider: this.providerName,
        suppressed: true,
        reason: 'Duplicate email suppressed for this dedupeKey.',
      };
    }

    let response: Response;
    try {
      response = await this.fetchImpl('https://api.resend.com/emails', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${this.apiKey}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          from: this.fromEmail,
          to: [params.to],
          subject: params.subject,
          text: params.text,
          html: params.html,
        }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Resend API request failed or timed out; delivery NOT confirmed.',
      };
    }

    if (response.status === 429) {
      return {
        delivered: false,
        provider: this.providerName,
        httpStatus: 429,
        retryAfterSeconds: parseRetryAfterHeader(response.headers.get('retry-after')),
        reason: 'Resend rate/quota limit reached (HTTP 429; Free plan cap is 100/day, 3,000/month).',
      };
    }

    if (!response.ok) {
      return {
        delivered: false,
        provider: this.providerName,
        httpStatus: response.status,
        reason: `Resend rejected email delivery with HTTP ${response.status}.`,
      };
    }

    let messageId: string | undefined;
    try {
      const body = (await response.json()) as { id?: unknown };
      if (typeof body.id === 'string' && body.id.trim()) {
        messageId = body.id.trim();
      }
    } catch {
      // Response still returned 2xx; report without fabricated ID.
    }

    this.rememberDedupe(params.dedupeKey);
    const receipt: NotificationDeliveryReceipt = {
      delivered: true,
      provider: this.providerName,
      httpStatus: response.status,
      providerMessageId: messageId,
      reason: 'Accepted by Resend API.',
    };
    if (this.onReceipt) {
      await this.onReceipt({ dedupeKey: params.dedupeKey, to: params.to, receipt }).catch(() => undefined);
    }
    return receipt;
  }

  async send(message: NotificationMessage): Promise<NotificationDeliveryReceipt> {
    const priority = message.priority.toUpperCase();
    if (!this.allowedPriorities.has(priority)) {
      return {
        delivered: false,
        provider: this.providerName,
        suppressed: true,
        reason: `Priority '${priority}' is outside email routing policy (${Array.from(this.allowedPriorities).join(', ')}).`,
      };
    }

    if (this.allowedTenantIds && !this.allowedTenantIds.has(message.tenantId)) {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Tenant is not authorized for this Resend destination; delivery denied.',
      };
    }

    const to = message.recipientRef.trim();
    const subject = `[GridPulse ${priority}] ${message.assetId} — Review Required`;
    const safeSummary = message.summary.slice(0, 2000);
    const text = [
      `GridPulse Operational Alert (${priority})`,
      `Tenant: ${message.tenantId}`,
      `Asset: ${message.assetId}`,
      `Recommendation: ${message.recommendationId}`,
      '',
      safeSummary,
      '',
      'Human engineering review is required. GridPulse performs zero autonomous electrical control.',
    ].join('\n');
    const html = `
      <div style="font-family:system-ui,sans-serif;max-width:600px">
        <h2>GridPulse Operational Alert (${escapeHtml(priority)})</h2>
        <p><strong>Asset:</strong> ${escapeHtml(message.assetId)}<br/>
        <strong>Tenant:</strong> ${escapeHtml(message.tenantId)}<br/>
        <strong>Recommendation:</strong> ${escapeHtml(message.recommendationId)}</p>
        <p>${escapeHtml(safeSummary)}</p>
        <hr/>
        <p style="font-size:12px;color:#555">Human engineering review is required. GridPulse performs zero autonomous electrical control.</p>
      </div>
    `.trim();

    const dedupeKey = message.dedupeKey ?? `${message.tenantId}:${message.recommendationId}:${priority}:${to}`;
    return this.dispatchEmail({ to, subject, text, html, dedupeKey });
  }

  async sendOwnerSummary(payload: OwnerSummaryEmailPayload): Promise<NotificationDeliveryReceipt> {
    const syntheticNote = payload.isSyntheticData
      ? 'NOTE: Counts include SYNTHETIC test data and are NOT live utility results.'
      : 'Data provenance: validated tenant records only.';
    const subject = `GridPulse Summary — ${payload.organizationName} (${payload.periodLabel})`;
    const text = [
      `GridPulse Summary for ${payload.organizationName}`,
      `Period: ${payload.periodLabel}`,
      `Assets tracked: ${payload.assetsMonitored}`,
      `Open HIGH alerts: ${payload.openHighAlerts}`,
      `Open URGENT alerts: ${payload.openUrgentAlerts}`,
      '',
      syntheticNote,
    ].join('\n');
    const html = `
      <div style="font-family:system-ui,sans-serif;max-width:600px">
        <h2>GridPulse Summary — ${escapeHtml(payload.organizationName)}</h2>
        <p><strong>Period:</strong> ${escapeHtml(payload.periodLabel)}</p>
        <ul>
          <li>Assets tracked: ${escapeHtml(String(payload.assetsMonitored))}</li>
          <li>Open HIGH alerts: ${escapeHtml(String(payload.openHighAlerts))}</li>
          <li>Open URGENT alerts: ${escapeHtml(String(payload.openUrgentAlerts))}</li>
        </ul>
        <p style="font-size:12px;color:#555">${escapeHtml(syntheticNote)}</p>
      </div>
    `.trim();
    const dedupeKey = payload.dedupeKey ?? `summary:${payload.organizationName}:${payload.periodLabel}:${payload.recipientEmail}`;
    return this.dispatchEmail({
      to: payload.recipientEmail.trim(),
      subject,
      text,
      html,
      dedupeKey,
    });
  }
}
