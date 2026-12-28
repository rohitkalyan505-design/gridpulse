'use client';

import React from 'react';

const PRIORITY_STYLES: Record<string, string> = {
  URGENT: 'bg-red-50 text-red-800 border-red-200',
  HIGH: 'bg-orange-50 text-orange-800 border-orange-200',
  MEDIUM: 'bg-amber-50 text-amber-800 border-amber-200',
  LOW: 'bg-sky-50 text-sky-800 border-sky-200',
  INFO: 'bg-slate-100 text-slate-700 border-slate-200',
};

const STATE_STYLES: Record<string, string> = {
  OPEN: 'bg-indigo-50 text-indigo-800 border-indigo-200',
  ACKNOWLEDGED: 'bg-sky-50 text-sky-800 border-sky-200',
  UNDER_REVIEW: 'bg-purple-50 text-purple-800 border-purple-200',
  ACTION_PLANNED: 'bg-teal-50 text-teal-800 border-teal-200',
  RESOLVED: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  DISMISSED: 'bg-slate-100 text-slate-600 border-slate-300',
};

const EVIDENCE_STYLES: Record<string, string> = {
  MEASURED: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  CALCULATED: 'bg-blue-50 text-blue-800 border-blue-200',
  MODELED: 'bg-violet-50 text-violet-800 border-violet-200',
  INFERRED: 'bg-amber-50 text-amber-800 border-amber-200',
  UNKNOWN: 'bg-slate-100 text-slate-700 border-slate-300',
};

export function PriorityBadge({ priority }: { priority: string }) {
  const cls = PRIORITY_STYLES[priority] ?? PRIORITY_STYLES.INFO;
  return (
    <span className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-semibold tracking-wide ${cls}`}>
      {priority}
    </span>
  );
}

export function WorkflowStateBadge({ state }: { state: string }) {
  const cls = STATE_STYLES[state] ?? STATE_STYLES.OPEN;
  return (
    <span className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium ${cls}`}>
      {state.replaceAll('_', ' ')}
    </span>
  );
}

export function EvidenceBadge({ evidence }: { evidence: string }) {
  const cls = EVIDENCE_STYLES[evidence] ?? EVIDENCE_STYLES.UNKNOWN;
  return (
    <span className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium ${cls}`}>
      {evidence}
    </span>
  );
}

export function QualityBadge({ quality }: { quality: string }) {
  const warn = quality !== 'GOOD';
  return (
    <span
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium ${
        warn
          ? 'bg-amber-50 text-amber-800 border-amber-200'
          : 'bg-emerald-50 text-emerald-800 border-emerald-200'
      }`}
    >
      {quality}
    </span>
  );
}

export function SyntheticBadge() {
  return (
    <span className="inline-flex items-center rounded-md border border-purple-300 bg-purple-50 px-2 py-0.5 text-[11px] font-semibold text-purple-800">
      SYNTHETIC
    </span>
  );
}

export function EmptyStatePanel({
  title,
  detail,
  kind = 'no_data',
}: {
  title: string;
  detail: string;
  kind?: 'no_data' | 'unauthenticated' | 'insufficient' | 'failed';
}) {
  const tone =
    kind === 'failed'
      ? 'border-red-200 bg-red-50/60'
      : kind === 'insufficient'
        ? 'border-amber-200 bg-amber-50/60'
        : 'border-[#dde3ee] bg-white';
  const showHealthCaveat = kind === 'no_data' || kind === 'insufficient';
  return (
    <div className={`rounded-xl border p-8 text-center ${tone}`}>
      <h2 className="text-base font-semibold text-[#0e1f3d]">{title}</h2>
      <p className="mx-auto mt-2 max-w-xl text-sm text-[#52607a]">{detail}</p>
      {showHealthCaveat ? (
        <p className="mt-3 text-xs font-medium text-[#6347f5]">
          Absence of recommendations does not indicate that an asset is healthy.
        </p>
      ) : null}
    </div>
  );
}
