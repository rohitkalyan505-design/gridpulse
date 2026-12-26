/**
 * GridPulse — Bounded In-Memory Sliding-Window Rate Limiter (Stage 5.5)
 * NOTE: Single-instance limiter for local/development protection only.
 * Production multi-instance deployments require a shared external store (e.g., Upstash/Redis).
 */

interface WindowBucket {
  timestamps: number[];
}

export class InMemoryRateLimiter {
  private readonly buckets = new Map<string, WindowBucket>();
  private readonly maxRequests: number;
  private readonly windowMs: number;

  constructor(options: { maxRequests: number; windowMs: number }) {
    this.maxRequests = options.maxRequests;
    this.windowMs = options.windowMs;
  }

  check(key: string, nowMs = Date.now()): { allowed: boolean; remaining: number } {
    const cutoff = nowMs - this.windowMs;
    const entry = this.buckets.get(key) ?? { timestamps: [] };
    entry.timestamps = entry.timestamps.filter((t) => t > cutoff);
    if (entry.timestamps.length >= this.maxRequests) {
      this.buckets.set(key, entry);
      return { allowed: false, remaining: 0 };
    }
    entry.timestamps.push(nowMs);
    this.buckets.set(key, entry);
    return { allowed: true, remaining: Math.max(0, this.maxRequests - entry.timestamps.length) };
  }
}
