import { NextResponse } from 'next/server';
import { enforceSameOriginCsrf } from '@/lib/api/csrf';
import { toSafeErrorPayload } from '@/lib/api/errors';
import {
  extractClientKey,
  InMemoryRateLimiter,
  rateLimitedResponse,
} from '@/lib/api/rate-limit';
import { SESSION_COOKIE_NAME, verifyRequestActor } from '@/lib/auth/session';
import { emitStructuredLog, extractOrCreateRequestId } from '@/lib/observability/logger';

const sessionLimiter = new InMemoryRateLimiter({ maxRequests: 60, windowMs: 60_000 });

export async function GET(request: Request) {
  const requestId = extractOrCreateRequestId(request);
  try {
    const rate = sessionLimiter.check(`session-get:${extractClientKey(request)}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many session inspection requests.', { requestId, route: '/api/auth/session' });
    }
    const actor = await verifyRequestActor(request);
    return NextResponse.json(
      {
        ok: true,
        session: {
          uid: actor.uid,
          email: actor.email,
          tenantId: actor.tenantId,
          role: actor.role,
          authSource: actor.authSource,
        },
      },
      { headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog('warn', 'auth.session.get.failed', {
      requestId,
      route: '/api/auth/session',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}

export async function POST(request: Request) {
  const requestId = extractOrCreateRequestId(request);
  try {
    enforceSameOriginCsrf(request, { alwaysEnforceForBrowserMutation: true });
    const rate = sessionLimiter.check(`session-post:${extractClientKey(request)}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many authentication attempts.', { requestId, route: '/api/auth/session' });
    }
    // Never mint sessions from client-supplied userId/role/tenantId.
    return NextResponse.json(
      {
        ok: false,
        error_code: 'AUTH_NOT_CONFIGURED',
        message:
          'Live authentication provider integration is deferred pending founder provider selection. No session was minted.',
      },
      { status: 503, headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog('warn', 'auth.session.post.failed', {
      requestId,
      route: '/api/auth/session',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}

export async function DELETE(request: Request) {
  const requestId = extractOrCreateRequestId(request);
  try {
    enforceSameOriginCsrf(request, { alwaysEnforceForBrowserMutation: true });
    const rate = sessionLimiter.check(`session-del:${extractClientKey(request)}`);
    if (!rate.allowed) {
      return rateLimitedResponse(rate, 'Too many sign-out requests.', { requestId, route: '/api/auth/session' });
    }
    const res = NextResponse.json(
      { ok: true, signedOut: true },
      { headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' } },
    );
    res.cookies.set({
      name: SESSION_COOKIE_NAME,
      value: '',
      httpOnly: true,
      sameSite: 'lax',
      secure: process.env.NODE_ENV === 'production',
      path: '/',
      maxAge: 0,
    });
    return res;
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    emitStructuredLog('warn', 'auth.session.delete.failed', {
      requestId,
      route: '/api/auth/session',
      status: safe.status,
      errorCode: safe.body.error_code,
    });
    return NextResponse.json(safe.body, {
      status: safe.status,
      headers: { 'x-request-id': requestId, 'Cache-Control': 'no-store' },
    });
  }
}
