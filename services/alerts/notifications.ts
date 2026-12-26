/**
 * GridPulse — Notification Boundary Interface (Stage 5.6)
 * Does NOT claim delivery without a real configured external provider.
 */

export interface NotificationMessage {
  tenantId: string;
  recommendationId: string;
  assetId: string;
  priority: string;
  summary: string;
  recipientRef: string;
}

export interface NotificationDeliveryReceipt {
  delivered: boolean;
  provider: string;
  reason: string;
}

export interface NotificationAdapter {
  readonly providerName: string;
  readonly isConfigured: boolean;
  send(message: NotificationMessage): Promise<NotificationDeliveryReceipt>;
}

export class UnconfiguredNotificationAdapter implements NotificationAdapter {
  readonly providerName = 'none_configured';
  readonly isConfigured = false;

  async send(): Promise<NotificationDeliveryReceipt> {
    return {
      delivered: false,
      provider: this.providerName,
      reason: 'No external notification provider is configured; delivery was NOT attempted.',
    };
  }
}
