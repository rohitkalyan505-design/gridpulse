import type { NextConfig } from 'next';

const isProd = process.env.NODE_ENV === 'production';

/**
 * Strict, provider-independent Content-Security-Policy.
 * Exceptions documented intentionally:
 * - 'unsafe-inline' in script-src and style-src is currently required for Next.js 16
 *   App Router inline hydration scripts and Tailwind v4 runtime styles without a per-request nonce proxy.
 * - 'unsafe-eval' is permitted ONLY in development for Fast Refresh / Turbopack HMR.
 * - Zero arbitrary third-party external domains are allowlisted.
 */
const cspDirectives = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isProd ? '' : " 'unsafe-eval'"}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
];

if (isProd) {
  cspDirectives.push('upgrade-insecure-requests');
}

const securityHeaders: { key: string; value: string }[] = [
  { key: 'Content-Security-Policy', value: cspDirectives.join('; ') },
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'X-Frame-Options', value: 'DENY' },
  { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
  {
    key: 'Permissions-Policy',
    value: 'camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()',
  },
  ...(isProd
    ? [
        {
          key: 'Strict-Transport-Security',
          value: 'max-age=31536000; includeSubDomains',
        },
      ]
    : []),
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: '/:path*',
        headers: securityHeaders,
      },
    ];
  },
};

export default nextConfig;
