import { NextResponse } from 'next/server';

/**
 * Minimal public liveness probe (Stage 6.1).
 * Intentionally exposes NO environment variables, integration states,
 * dependency versions, or internal diagnostics.
 */
export async function GET() {
  return NextResponse.json(
    { ok: true, service: 'gridpulse-web', status: 'alive' },
    { headers: { 'Cache-Control': 'no-store' } },
  );
}
