import { NextResponse } from 'next/server';
import { toSafeErrorPayload } from '@/lib/api/errors';
import { SESSION_COOKIE_NAME, verifyRequestActor } from '@/lib/auth/session';

export async function GET(request: Request) {
  try {
    const actor = await verifyRequestActor(request);
    return NextResponse.json({
      ok: true,
      session: {
        uid: actor.uid,
        email: actor.email,
        tenantId: actor.tenantId,
        role: actor.role,
        authSource: actor.authSource,
      },
    });
  } catch (err) {
    const safe = toSafeErrorPayload(err);
    return NextResponse.json(safe.body, { status: safe.status });
  }
}

export async function POST() {
  // Never mint sessions from client-supplied userId/role/tenantId.
  return NextResponse.json(
    {
      ok: false,
      error_code: 'AUTH_NOT_CONFIGURED',
      message:
        'Live Firebase ID-token exchange is not configured in this environment. Install firebase-admin and supply server credentials in .env.local.',
    },
    { status: 503 },
  );
}

export async function DELETE() {
  const res = NextResponse.json({ ok: true, signedOut: true });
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
}
