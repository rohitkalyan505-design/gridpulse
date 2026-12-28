/**
 * GridPulse — Telegram Bot API Notification Adapter (Stage 9, Phase I)
 *
 * Security & Reliability Invariants:
 * - Zero third-party SDK installs (native fetch + AbortSignal.timeout).
 * - Bot token is NEVER logged, returned in receipts, or echoed in error messages.
 * - Strictly enforces an allowlist of chat IDs (TELEGRAM_ALLOWED_CHAT_IDS).
 * - Routes only HIGH/URGENT priorities by default (never invents severity).
 * - Supports bounded in-memory duplicate suppression per dedupeKey.
 * - Handles HTTP 429 retry_after honestly; NEVER claims delivery on failure.
 * - Note: Telegram users must initiate (/start) or authorize the bot before
 *   the bot can deliver private messages.
 */

import type {
  NotificationAdapter,
  NotificationDeliveryReceipt,
  NotificationMessage,
} from '@/services/alerts/notifications';

export const DEFAULT_TELEGRAM_TIMEOUT_MS = 10_000;
export const DEFAULT_TELEGRAM_ALLOWED_PRIORITIES = new Set<string>(['HIGH', 'URGENT']);
const MAX_DEDUPE_CACHE_SIZE = 2_000;
const SAFE_CHAT_ID_RE = /^-?\d{1,20}$/;

function isRealSecret(val: string | undefined): val is string {
  if (!val || !val.trim()) return false;
  const low = val.trim().toLowerCase();
  return !low.includes('placeholder') && !low.includes('your_telegram');
}

function parseAllowedChatIds(raw: string | undefined): ReadonlySet<string> {
  if (!raw || !raw.trim()) return new Set();
  const ids = raw
    .split(',')
    .map((s) => s.trim())
    .filter((s) => SAFE_CHAT_ID_RE.test(s));
  return new Set(ids);
}

export function getTelegramConfigStatus(): {
  configured: boolean;
  allowedChatCount: number;
  liveVerified: false;
} {
  const tokenOk = isRealSecret(process.env.TELEGRAM_BOT_TOKEN);
  const allowed = parseAllowedChatIds(process.env.TELEGRAM_ALLOWED_CHAT_IDS);
  return {
    configured: tokenOk && allowed.size > 0,
    allowedChatCount: allowed.size,
    liveVerified: false,
  };
}

export class TelegramNotificationAdapter implements NotificationAdapter {
  readonly providerName = 'telegram_bot_api';

  private readonly botToken: string | null;
  private readonly allowedChatIds: ReadonlySet<string>;
  private readonly allowedTenantIds?: ReadonlySet<string>;
  private readonly allowedPriorities: ReadonlySet<string>;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly dedupeChecker?: (dedupeKey: string) => Promise<boolean>;
  private readonly onReceipt?: (info: {
    dedupeKey: string;
    message: NotificationMessage;
    receipt: NotificationDeliveryReceipt;
  }) => Promise<void>;
  private readonly dedupeKeys = new Set<string>();

  constructor(options?: {
    botToken?: string;
    allowedChatIds?: readonly string[];
    allowedTenantIds?: readonly string[];
    allowedPriorities?: readonly string[];
    timeoutMs?: number;
    fetchImpl?: typeof fetch;
    dedupeChecker?: (dedupeKey: string) => Promise<boolean>;
    onReceipt?: (info: {
      dedupeKey: string;
      message: NotificationMessage;
      receipt: NotificationDeliveryReceipt;
    }) => Promise<void>;
  }) {
    const rawToken = options?.botToken ?? process.env.TELEGRAM_BOT_TOKEN;
    this.botToken = isRealSecret(rawToken) ? rawToken.trim() : null;
    this.allowedChatIds = options?.allowedChatIds
      ? new Set(options.allowedChatIds.filter((id) => SAFE_CHAT_ID_RE.test(id)))
      : parseAllowedChatIds(process.env.TELEGRAM_ALLOWED_CHAT_IDS);
    this.allowedTenantIds = options?.allowedTenantIds
      ? new Set(options.allowedTenantIds)
      : undefined;
    this.allowedPriorities = options?.allowedPriorities
      ? new Set(options.allowedPriorities.map((p) => p.toUpperCase()))
      : DEFAULT_TELEGRAM_ALLOWED_PRIORITIES;
    this.timeoutMs = options?.timeoutMs ?? DEFAULT_TELEGRAM_TIMEOUT_MS;
    this.fetchImpl = options?.fetchImpl ?? fetch;
    this.dedupeChecker = options?.dedupeChecker;
    this.onReceipt = options?.onReceipt;
  }

  get isConfigured(): boolean {
    return this.botToken !== null && this.allowedChatIds.size > 0;
  }

  private rememberDedupe(key: string): void {
    if (this.dedupeKeys.size >= MAX_DEDUPE_CACHE_SIZE) {
      const oldest = this.dedupeKeys.values().next().value;
      if (oldest !== undefined) this.dedupeKeys.delete(oldest);
    }
    this.dedupeKeys.add(key);
  }

  private formatAlertText(message: NotificationMessage): string {
    const safeSummary = message.summary.slice(0, 1200);
    return [
      `[GridPulse ${message.priority.toUpperCase()}] Asset: ${message.assetId}`,
      `Tenant: ${message.tenantId}`,
      `Recommendation: ${message.recommendationId}`,
      `Summary: ${safeSummary}`,
      'Action: Human engineering review required. Zero autonomous control.',
    ].join('\n');
  }

  async send(message: NotificationMessage): Promise<NotificationDeliveryReceipt> {
    if (!this.botToken || this.allowedChatIds.size === 0) {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Telegram Bot API is not configured (missing token or allowlisted chat IDs); delivery NOT attempted.',
      };
    }

    const priority = message.priority.toUpperCase();
    if (!this.allowedPriorities.has(priority)) {
      return {
        delivered: false,
        provider: this.providerName,
        suppressed: true,
        reason: `Priority '${priority}' is outside Telegram routing policy (${Array.from(this.allowedPriorities).join(', ')}).`,
      };
    }

    const chatId = message.recipientRef.trim();
    if (!SAFE_CHAT_ID_RE.test(chatId) || !this.allowedChatIds.has(chatId)) {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Recipient chat ID is not present in TELEGRAM_ALLOWED_CHAT_IDS; delivery denied.',
      };
    }

    if (this.allowedTenantIds && !this.allowedTenantIds.has(message.tenantId)) {
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Tenant is not authorized for this Telegram bot destination; delivery denied.',
      };
    }

    const dedupeKey = message.dedupeKey ?? `${message.tenantId}:${message.recommendationId}:${priority}:${chatId}`;
    let externallySeen = false;
    if (this.dedupeChecker) {
      try {
        externallySeen = await this.dedupeChecker(dedupeKey);
      } catch {
        return {
          delivered: false,
          provider: this.providerName,
          suppressed: true,
          reason: 'Deduplication check failed; delivery suppressed safely to prevent duplicates.',
        };
      }
    }
    if (this.dedupeKeys.has(dedupeKey) || externallySeen) {
      return {
        delivered: false,
        provider: this.providerName,
        suppressed: true,
        reason: 'Duplicate alert suppressed for this dedupeKey.',
      };
    }

    const endpoint = `https://api.telegram.org/bot${this.botToken}/sendMessage`;
    let response: Response;
    try {
      response = await this.fetchImpl(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chat_id: chatId,
          text: this.formatAlertText(message),
          disable_web_page_preview: true,
        }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch {
      // Never include endpoint URL (which embeds the bot token) in any message.
      return {
        delivered: false,
        provider: this.providerName,
        reason: 'Telegram Bot API request failed or timed out; delivery NOT confirmed.',
      };
    }

    if (response.status === 429) {
      let retryAfter: number | undefined;
      try {
        const body = (await response.json()) as { parameters?: { retry_after?: unknown } };
        const raw = body?.parameters?.retry_after;
        if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
          retryAfter = Math.ceil(raw);
        }
      } catch {
        // Ignore parse failure; still return 429 honestly.
      }
      return {
        delivered: false,
        provider: this.providerName,
        httpStatus: 429,
        retryAfterSeconds: retryAfter,
        reason: 'Telegram Bot API rate limit reached (HTTP 429). Retry after backoff.',
      };
    }

    if (!response.ok) {
      return {
        delivered: false,
        provider: this.providerName,
        httpStatus: response.status,
        reason: `Telegram Bot API rejected delivery with HTTP ${response.status}.`,
      };
    }

    let messageId: string | undefined;
    try {
      const parsed = (await response.json()) as { ok?: unknown; result?: { message_id?: unknown } };
      if (parsed.ok !== true) {
        return {
          delivered: false,
          provider: this.providerName,
          httpStatus: response.status,
          reason: 'Telegram Bot API returned ok=false.',
        };
      }
      if (typeof parsed.result?.message_id === 'number') {
        messageId = String(parsed.result.message_id);
      }
    } catch {
      return {
        delivered: false,
        provider: this.providerName,
        httpStatus: response.status,
        reason: 'Telegram Bot API returned an unreadable response.',
      };
    }

    this.rememberDedupe(dedupeKey);
    const receipt: NotificationDeliveryReceipt = {
      delivered: true,
      provider: this.providerName,
      httpStatus: response.status,
      providerMessageId: messageId,
      reason: 'Delivered via Telegram Bot API.',
    };
    if (this.onReceipt) {
      await this.onReceipt({ dedupeKey, message, receipt }).catch(() => undefined);
    }
    return receipt;
  }
}
