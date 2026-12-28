'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import React from 'react';
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Cpu,
  FileText,
  LayoutDashboard,
  Lock,
  Settings,
  Shield,
  ShieldCheck,
} from 'lucide-react';

const NAV_ITEMS = [
  { href: '/', label: 'Platform', icon: Activity },
  { href: '/dashboard', label: 'Overview', icon: LayoutDashboard },
  { href: '/assets', label: 'Assets', icon: Cpu },
  { href: '/alerts', label: 'Recommendations', icon: AlertTriangle },
  { href: '/analytics', label: 'Analytics', icon: BarChart3 },
  { href: '/reports', label: 'Reports', icon: FileText },
  { href: '/settings', label: 'Settings', icon: Settings },
  { href: '/admin', label: 'Admin', icon: Shield },
  { href: '/login', label: 'Auth', icon: Lock },
];

export function AppShell({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle: string;
  children: React.ReactNode;
}) {
  const pathname = usePathname();

  return (
    <div className="min-h-screen flex flex-col lg:flex-row bg-[#f5f7fb] text-[#0e1f3d]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-[#6347f5] focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-white"
      >
        Skip to main content
      </a>
      <aside
        aria-label="Primary navigation"
        className="w-full lg:w-64 shrink-0 bg-[#0e1f3d] text-[#f4f6fb] flex flex-col border-b lg:border-b-0 lg:border-r border-[#1e335c]"
      >
        <div className="px-6 py-5 border-b border-[#1e335c]">
          <div className="flex items-center gap-2.5">
            <div className="h-8 w-8 rounded-lg bg-[#6347f5] flex items-center justify-center">
              <ShieldCheck className="h-4 w-4 text-white" aria-hidden="true" />
            </div>
            <div>
              <p className="text-sm font-semibold tracking-tight leading-none">GridPulse</p>
              <p className="text-[11px] text-[#a9b8d4] mt-1">DAIL · Decision Support</p>
            </div>
          </div>
        </div>
        <nav className="p-3 flex flex-wrap lg:flex-col lg:flex-nowrap gap-1">
          {NAV_ITEMS.map((item) => {
            const active =
              item.href === '/' ? pathname === '/' : pathname === item.href || pathname.startsWith(`${item.href}/`);
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                aria-current={active ? 'page' : undefined}
                className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#a798ff] ${
                  active
                    ? 'bg-[#6347f5] text-white'
                    : 'text-[#c9d4e8] hover:bg-[#1a2f57] hover:text-white'
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                {item.label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-auto hidden lg:block px-5 py-4 border-t border-[#1e335c] text-[11px] leading-relaxed text-[#a9b8d4]">
          Decision-support software only. No autonomous electrical switching, protection
          control, or confirmed fault diagnosis without qualified engineer review.
        </div>
      </aside>

      <div className="flex-1 flex flex-col min-w-0">
        <header className="bg-white border-b border-[#dde3ee] px-6 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-[#0e1f3d]">{title}</h1>
            <p className="text-sm text-[#52607a] mt-0.5">{subtitle}</p>
          </div>
          <span className="inline-flex items-center gap-1.5 self-start sm:self-auto rounded-full border border-[#dde3ee] bg-[#f5f7fb] px-3 py-1 text-xs font-medium text-[#0e1f3d]">
            <span className="h-2 w-2 rounded-full bg-[#6347f5]" aria-hidden="true" />
            Human review required
          </span>
        </header>
        <main id="main-content" className="flex-1 p-6 max-w-7xl w-full mx-auto space-y-6">
          {children}
        </main>
      </div>
    </div>
  );
}
