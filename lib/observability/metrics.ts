/**
 * GridPulse — Provider-Neutral Metrics & Alert-Sink Interfaces (Stage 8F)
 *
 * Emits zero external notifications. Stores lightweight in-process counters
 * strictly for local diagnostics and contract testing.
 */

export type MetricName =
  | 'api_errors_total'
  | 'api_requests_total'
  | 'auth_failures_total'
  | 'ingestion_failures_total'
  | 'job_failures_total'
  | 'storage_failures_total'
  | 'rate_limit_blocks_total';

export interface AlertEvent {
  severity: 'WARN' | 'CRITICAL';
  metric: MetricName;
  observedValue: number;
  threshold: number;
  message: string;
  timestampUtc: string;
}

export interface AlertSink {
  readonly sinkName: string;
  readonly sendsExternalNotifications: boolean;
  emit(alert: AlertEvent): Promise<void>;
}

/**
 * Proposed operational alert thresholds (not SLA guarantees).
 */
export const PROPOSED_ALERT_THRESHOLDS: Record<MetricName, number> = {
  api_errors_total: 10,
  api_requests_total: 10_000,
  auth_failures_total: 25,
  ingestion_failures_total: 10,
  job_failures_total: 5,
  storage_failures_total: 3,
  rate_limit_blocks_total: 50,
};

export class InMemoryMetricsRegistry {
  private readonly counters = new Map<MetricName, number>();

  increment(name: MetricName, by = 1): number {
    if (!Number.isFinite(by) || by < 0) {
      throw new Error('Metric increment must be a non-negative finite number.');
    }
    const next = (this.counters.get(name) ?? 0) + by;
    this.counters.set(name, next);
    return next;
  }

  get(name: MetricName): number {
    return this.counters.get(name) ?? 0;
  }

  snapshot(): Record<MetricName, number> {
    return {
      api_errors_total: this.get('api_errors_total'),
      api_requests_total: this.get('api_requests_total'),
      auth_failures_total: this.get('auth_failures_total'),
      ingestion_failures_total: this.get('ingestion_failures_total'),
      job_failures_total: this.get('job_failures_total'),
      storage_failures_total: this.get('storage_failures_total'),
      rate_limit_blocks_total: this.get('rate_limit_blocks_total'),
    };
  }
}

export class NoopAlertSink implements AlertSink {
  readonly sinkName = 'noop_local_dev';
  readonly sendsExternalNotifications = false;
  readonly recorded: AlertEvent[] = [];

  async emit(alert: AlertEvent): Promise<void> {
    this.recorded.push(alert);
  }
}
