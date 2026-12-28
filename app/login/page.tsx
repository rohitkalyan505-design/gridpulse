'use client';

import { useEffect, useState } from 'react';
import { AppShell } from '@/components/domain/app-shell';

interface SessionInfo {
  authenticated: boolean;
  message?: string;
  session?: {
    uid: string;
    email: string | null;
    tenantId: string;
    role: string;
    authSource: string;
  };
}

export default function LoginPage() {
  const [info, setInfo] = useState<SessionInfo | null>(null);

  useEffect(() => {
    fetch('/api/auth/session')
      .then(async (res) => {
        const body = (await res.json()) as {
          ok: boolean;
          message?: string;
          session?: SessionInfo['session'];
        };
        if (res.ok && body.ok) {
          setInfo({ authenticated: true, session: body.session });
        } else {
          setInfo({ authenticated: false, message: body.message ?? 'Not signed in.' });
        }
      })
      .catch(() => setInfo({ authenticated: false, message: 'Unable to check session status.' }));
  }, []);

  async function signOut() {
    await fetch('/api/auth/session', { method: 'DELETE' });
    setInfo({ authenticated: false, message: 'Signed out.' });
  }

  return (
    <AppShell
      title="Authentication"
      subtitle="Server-verified session boundary. Client-supplied roles or tenant IDs are never trusted."
    >
      <div className="max-w-xl rounded-xl border border-[#dde3ee] bg-white p-6 space-y-4">
        {!info && <p className="text-sm text-[#52607a]">Checking session state...</p>}
        {info?.authenticated && info.session && (
          <div className="space-y-3">
            <h2 className="text-base font-semibold text-[#0e1f3d]">Active Verified Session</h2>
            <dl className="grid grid-cols-2 gap-3 rounded-lg bg-[#f5f7fb] p-4 text-xs">
              <div>
                <dt className="text-[#52607a]">User ID</dt>
                <dd className="font-mono text-[#0e1f3d] mt-0.5">{info.session.uid}</dd>
              </div>
              <div>
                <dt className="text-[#52607a]">Tenant</dt>
                <dd className="font-mono text-[#0e1f3d] mt-0.5">{info.session.tenantId}</dd>
              </div>
              <div>
                <dt className="text-[#52607a]">Role</dt>
                <dd className="font-medium text-[#0e1f3d] mt-0.5">{info.session.role}</dd>
              </div>
              <div>
                <dt className="text-[#52607a]">Source</dt>
                <dd className="font-mono text-[#0e1f3d] mt-0.5">{info.session.authSource}</dd>
              </div>
            </dl>
            <button
              type="button"
              onClick={signOut}
              className="rounded-lg border border-[#dde3ee] bg-white px-4 py-2 text-sm font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
            >
              Sign out
            </button>
          </div>
        )}
        {info && !info.authenticated && (
          <div className="space-y-3">
            <h2 className="text-base font-semibold text-[#0e1f3d]">Sign In Unavailable in Local Unconfigured Mode</h2>
            <p className="text-sm text-[#52607a] leading-relaxed">{info.message}</p>
            <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900 space-y-1">
              <p className="font-semibold">Required to enable live Firebase Authentication:</p>
              <ul className="list-disc list-inside space-y-0.5">
                <li>Install <code className="font-mono">firebase</code> and <code className="font-mono">firebase-admin</code> packages.</li>
                <li>Configure real project keys in <code className="font-mono">.env.local</code> (never commit secrets).</li>
                <li>Assign tenant custom claims (<code className="font-mono">tenantId</code>, <code className="font-mono">role</code>) via trusted admin script.</li>
              </ul>
            </div>
          </div>
        )}
      </div>
    </AppShell>
  );
}
