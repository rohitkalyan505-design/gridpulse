# GridPulse Security & Credential Isolation Baseline (Stage 6.6)

## 1. Security Principles

1. **Zero Credentials in Source Control:** No production keys, service account credentials, certificates, or private keys may ever be committed to Git. `.env*.local` and key material are ignored by `.gitignore`.
2. **Public vs. Server Boundary:** `NEXT_PUBLIC_*` variables are baked into client JavaScript. Server-only secrets (`FIREBASE_PRIVATE_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `SCIENTIFIC_SERVICE_API_KEY`, `GRIDPULSE_SESSION_SECRET`) must never be prefixed with `NEXT_PUBLIC_`.
3. **Fail-Closed Auth & Tenant Isolation:** Client-supplied user IDs, roles, and tenant IDs are never trusted. Cross-tenant access is denied by default for every non-`PLATFORM_ADMIN` role.
4. **LLM Isolation:** Customer-facing `POST /api/recommendations/[id]/explain` hardcodes `{ allowExternal: false }`. External LLM generation remains disabled until a formally validated semantic grounding gate replaces regex checks.

## 2. HTTP Security Headers (`next.config.ts`)

Applied globally to `/:path*` (`poweredByHeader: false`):

- `Content-Security-Policy`: `default-src 'self'; script-src 'self' 'unsafe-inline'` *(+ `'unsafe-eval'` in development only for Fast Refresh/Turbopack HMR)*; `style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'` *(+ `upgrade-insecure-requests` in production)*.
  - **Documented exception:** `'unsafe-inline'` for `script-src`/`style-src` is currently required for Next.js 16 App Router hydration and Tailwind v4 runtime styles without a per-request nonce proxy. Zero arbitrary external domains are allowlisted.
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()`
- `Strict-Transport-Security: max-age=31536000; includeSubDomains` *(production only)*

## 3. Request Origin & CSRF Protection (`lib/api/csrf.ts`)

- Applied to cookie-authenticated browser mutations: `POST /api/auth/session`, `DELETE /api/auth/session`, `POST /api/recommendations/[id]/transition`, `POST /api/recommendations/[id]/explain`.
- `Authorization: Bearer <token>` requests **without** a session cookie are exempt (supports non-browser service-to-service clients).
- Rejects `Sec-Fetch-Site` values other than `same-origin` or `none`.
- Never trusts `Referer`.
- Rejects missing, `"null"`, malformed, credential-bearing, non-http(s), or host-mismatched `Origin` headers with HTTP `403`.
- **Production reverse-proxy policy (L-02):**
  - Set `NEXT_PUBLIC_APP_URL` to the authoritative public HTTPS origin (e.g., `https://app.gridpulse.example`). When set in production, **only** that validated origin is trusted (preventing false `403`s behind TLS-terminating proxies where internal `request.url` uses `http://`).
  - `X-Forwarded-Proto` and `Host` are **never** trusted by default; `X-Forwarded-Proto` is only consulted if `GRIDPULSE_TRUST_PROXY_ORIGIN=true` and `NEXT_PUBLIC_APP_URL` is absent.

## 4. Health vs. Administrative Diagnostics

- `GET /api/health`: public, unauthenticated, `Cache-Control: no-store`. Returns only `{ ok: true, service: "gridpulse-web", status: "alive" }` (zero environment variables, versions, or integration flags).
- `GET /api/status`: strictly restricted to verified `PLATFORM_ADMIN` actors (`401`/`403`/`503` fail-closed). Protected by pre-auth (`120/min`) and per-admin (`30/min`) rate limiting.

## 5. Rate Limiting Constraints (`lib/api/rate-limit.ts`)

- Implements a provider-neutral `RateLimiter` interface.
- Current `InMemoryRateLimiter` is **strictly single-process and non-distributed**.
- **H-01 capacity protection:** Never evicts unexpired active/blocked buckets when full; prunes expired buckets first, then rejects new unknown keys fail-closed with `429 RATE_LIMIT_CAPACITY` and `Retry-After`.
- **Trusted-proxy policy (TP-01–TP-04):**
  - Trusted-proxy mode is **disabled by default** (`X-Forwarded-For`, `X-Real-IP`, and `Forwarded` are ignored; callers share `untrusted-proxy:shared`).
  - To enable client IP extraction, **BOTH** `GRIDPULSE_TRUST_PROXY_HEADERS=true` **AND** an explicit canonical decimal integer `GRIDPULSE_TRUST_PROXY_HOPS` (`1` through `10`, no leading zeros/decimals/whitespace/default fallback to `1`) are required.
  - `GRIDPULSE_TRUST_PROXY_HOPS` represents the exact number of trusted proxies that append verified peer addresses to `X-Forwarded-For` (`parts[parts.length - hops]`).
  - Candidate addresses are validated strictly via Node's built-in `net.isIP()` and canonicalized for IPv6 via RFC 5952 lowercase compressed representation (individual-address identity; no `/64` grouping). Invalid/incomplete chains fail closed to `untrusted-proxy:shared`.
  - **Deployment requirement (unverified until Stage 7):** Every trusted proxy in the chain must overwrite or append the verified peer IP, direct origin access bypassing the proxy must be restricted, and the hop count must be verified against the actual hosting provider. No cloud proxy has been configured or verified.
  - **Shared-fallback trade-off:** Without trusted-proxy mode, unauthenticated callers share a single per-process `pre-*` bucket, so one abusive client can temporarily exhaust that shared budget.
- **M-02 pre-auth throttling:** Protected routes run lightweight pre-auth rate limiting **before** `verifyRequestActor()` and per-actor limiting after authentication.
- Multi-instance production deployments **must** supply a distributed adapter in Stage 7 once the founder selects an infrastructure provider.

## 6. Deferred Security Deliverables (Stage 7)

- Final database provider tenant security rules (e.g., Firestore rules or Postgres RLS).
- Live authentication provider ID-token verification and session minting.
- Distributed rate limiter adapter.
- Backup, retention, tenant deletion, and incident-response automation.
