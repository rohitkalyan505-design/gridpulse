'use client';

import { useEffect, useState } from 'react';
import {
  EmptyStatePanel,
  EvidenceBadge,
  PriorityBadge,
  QualityBadge,
  SyntheticBadge,
  WorkflowStateBadge,
} from '@/components/domain/status-badges';
import { getAllowedNextStates } from '@/lib/validation/workflow-transitions';

interface RecommendationItem {
  recommendationId: string;
  assetId: string;
  runId: string;
  policyId: string;
  policyDigest: string;
  ruleId: string;
  ruleVersion: string;
  actionType: string;
  priority: string;
  title: string;
  explanation: string;
  quality: string;
  evidence: string;
  sourceEventIds: string[];
  sourceMeasurementRefs: string[];
  limitations: string[];
  missingInformation: string[];
  workflowState: string;
  workflowVersion: number;
  requiresHumanReview: boolean;
  isSynthetic: boolean;
}

export function AlertsView() {
  const [state, setState] = useState<'loading' | 'unauth' | 'ready' | 'error'>('loading');
  const [message, setMessage] = useState('');
  const [items, setItems] = useState<RecommendationItem[]>([]);
  const [selected, setSelected] = useState<RecommendationItem | null>(null);
  const [note, setNote] = useState('');
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [groundedText, setGroundedText] = useState<string | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [totalCount, setTotalCount] = useState(0);

  useEffect(() => {
    let active = true;
    const params = new URLSearchParams({ limit: '50' });
    if (cursor) params.set('cursor', cursor);
    fetch(`/api/recommendations?${params.toString()}`)
      .then(async (res) => {
        if (!active) return;
        if (res.status === 401 || res.status === 503) {
          const body = (await res.json()) as { message?: string };
          setMessage(body.message ?? 'Authentication required.');
          setState('unauth');
          return;
        }
        if (!res.ok) {
          setMessage('Unable to fetch recommendations.');
          setState('error');
          return;
        }
        const json = (await res.json()) as {
          recommendations: RecommendationItem[];
          total?: number;
          pagination?: { hasMore: boolean; nextCursor: string | null; total: number };
        };
        setItems(json.recommendations);
        setTotalCount(json.pagination?.total ?? json.total ?? json.recommendations.length);
        setHasMore(Boolean(json.pagination?.hasMore));
        setNextCursor(json.pagination?.nextCursor ?? null);
        if (json.recommendations.length > 0) {
          setSelected(json.recommendations[0]);
        } else {
          setSelected(null);
        }
        setState('ready');
      })
      .catch(() => {
        if (!active) return;
        setMessage('Unable to contact /api/recommendations.');
        setState('error');
      });
    return () => {
      active = false;
    };
  }, [cursor]);

  async function submitTransition(targetState: string) {
    if (!selected) return;
    setActionFeedback(null);
    const res = await fetch(
      `/api/recommendations/${encodeURIComponent(selected.recommendationId)}/transition`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          targetState,
          expectedVersion: selected.workflowVersion,
          reason: targetState === 'DISMISSED' ? note : null,
          resolutionNotes: targetState === 'RESOLVED' ? note : null,
          actionPlanSummary: targetState === 'ACTION_PLANNED' ? note : null,
          idempotencyKey: `ui-${selected.recommendationId}-v${selected.workflowVersion}-${targetState}`,
        }),
      },
    );
    const json = (await res.json()) as {
      ok: boolean;
      message?: string;
      recommendation?: RecommendationItem;
    };
    if (!res.ok || !json.ok || !json.recommendation) {
      setActionFeedback(json.message ?? 'Transition rejected by server.');
      return;
    }
    setSelected(json.recommendation);
    setItems((prev) =>
      prev.map((p) =>
        p.recommendationId === json.recommendation!.recommendationId ? json.recommendation! : p,
      ),
    );
    setNote('');
    setActionFeedback(`Workflow updated to ${json.recommendation.workflowState}.`);
  }

  async function requestExplanation() {
    if (!selected) return;
    setGroundedText(null);
    const res = await fetch(
      `/api/recommendations/${encodeURIComponent(selected.recommendationId)}/explain`,
      { method: 'POST' },
    );
    const json = (await res.json()) as {
      ok: boolean;
      explanation?: { summary: string; mode: string; caveat: string };
      message?: string;
    };
    if (res.ok && json.ok && json.explanation) {
      setGroundedText(`[${json.explanation.mode}] ${json.explanation.summary}`);
    } else {
      setGroundedText(json.message ?? 'Explanation unavailable.');
    }
  }

  if (state === 'loading') {
    return (
      <div className="rounded-xl border border-[#dde3ee] bg-white p-6 text-sm text-[#52607a]">
        Loading recommendations...
      </div>
    );
  }
  if (state === 'unauth') {
    return <EmptyStatePanel kind="unauthenticated" title="Authentication Required" detail={message} />;
  }
  if (state === 'error') {
    return <EmptyStatePanel kind="failed" title="Unable to Load Recommendations" detail={message} />;
  }
  if (items.length === 0) {
    return (
      <EmptyStatePanel
        kind="no_data"
        title="No Recommendations Available"
        detail="No persisted decision recommendations exist for this tenant. An empty queue does not imply asset health."
      />
    );
  }

  // M-05A: Only render transitions permitted from the current workflow state
  const allowedNext = selected ? getAllowedNextStates(selected.workflowState) : [];

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      <div className="lg:col-span-5 space-y-2">
        <p className="text-xs text-[#52607a]">
          Showing {items.length} of {totalCount} recommendations
        </p>
        {items.map((rec) => {
          const active = selected?.recommendationId === rec.recommendationId;
          return (
            <button
              key={rec.recommendationId}
              type="button"
              onClick={() => {
                setSelected(rec);
                setGroundedText(null);
                setActionFeedback(null);
              }}
              className={`w-full text-left rounded-xl border p-4 transition-colors ${
                active
                  ? 'border-[#6347f5] bg-white ring-1 ring-[#6347f5]'
                  : 'border-[#dde3ee] bg-white hover:border-[#b7c4da]'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <PriorityBadge priority={rec.priority} />
                <WorkflowStateBadge state={rec.workflowState} />
              </div>
              <p className="mt-2 text-sm font-semibold text-[#0e1f3d]">
                {rec.title} {rec.isSynthetic && <SyntheticBadge />}
              </p>
              <p className="mt-1 text-xs font-mono text-[#52607a]">
                {rec.assetId} · {rec.actionType}
              </p>
            </button>
          );
        })}
        {(cursor || hasMore) && (
          <div className="flex gap-2 pt-2">
            {cursor && (
              <button
                type="button"
                onClick={() => setCursor(null)}
                className="rounded-md border border-[#dde3ee] bg-white px-3 py-1.5 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
              >
                First Page
              </button>
            )}
            {hasMore && nextCursor && (
              <button
                type="button"
                onClick={() => setCursor(nextCursor)}
                className="rounded-md border border-[#dde3ee] bg-white px-3 py-1.5 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
              >
                Next Page
              </button>
            )}
          </div>
        )}
      </div>

      {selected && (
        <div className="lg:col-span-7 rounded-xl border border-[#dde3ee] bg-white p-6 space-y-5">
          <div className="flex flex-wrap items-center gap-2">
            <PriorityBadge priority={selected.priority} />
            <WorkflowStateBadge state={selected.workflowState} />
            <EvidenceBadge evidence={selected.evidence} />
            <QualityBadge quality={selected.quality} />
            {selected.isSynthetic && <SyntheticBadge />}
          </div>

          <div>
            <h2 className="text-lg font-semibold text-[#0e1f3d]">{selected.title}</h2>
            <p className="mt-2 text-sm text-[#32415c] leading-relaxed">{selected.explanation}</p>
          </div>

          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-lg bg-[#f5f7fb] p-4 text-xs">
            <div>
              <dt className="text-[#52607a]">Asset / Run ID</dt>
              <dd className="font-mono text-[#0e1f3d] mt-0.5">
                {selected.assetId} / {selected.runId}
              </dd>
            </div>
            <div>
              <dt className="text-[#52607a]">Rule & Policy</dt>
              <dd className="font-mono text-[#0e1f3d] mt-0.5">
                {selected.ruleId} v{selected.ruleVersion} · {selected.policyId}
              </dd>
            </div>
            <div>
              <dt className="text-[#52607a]">Source Events</dt>
              <dd className="font-mono text-[#0e1f3d] mt-0.5">
                {selected.sourceEventIds.length > 0 ? selected.sourceEventIds.join(', ') : 'None'}
              </dd>
            </div>
            <div>
              <dt className="text-[#52607a]">Human Review Required</dt>
              <dd className="font-medium text-[#0e1f3d] mt-0.5">
                {selected.requiresHumanReview ? 'Yes (mandatory)' : 'No'}
              </dd>
            </div>
          </dl>

          {selected.limitations.length > 0 && (
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wide text-[#52607a]">
                Known Limitations
              </h3>
              <ul className="mt-1.5 list-disc list-inside text-xs text-[#32415c] space-y-1">
                {selected.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="border-t border-[#eef1f7] pt-4 space-y-3">
            {allowedNext.length > 0 ? (
              <>
                <label className="block text-xs font-medium text-[#52607a]">
                  Operator Note (required for Action Plan, Resolve, or Dismiss)
                </label>
                <textarea
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  rows={2}
                  className="w-full rounded-lg border border-[#d2dae8] px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-[#6347f5]"
                  placeholder="Enter documented review rationale, action plan, or resolution evidence..."
                />
              </>
            ) : (
              <p className="text-xs font-medium text-[#52607a]">
                This recommendation is in terminal state ({selected.workflowState}); no further transitions are permitted.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              {allowedNext.map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => submitTransition(st)}
                  className="rounded-lg border border-[#dde3ee] bg-white px-3 py-1.5 text-xs font-medium text-[#0e1f3d] hover:bg-[#eef1f7]"
                >
                  {st.replaceAll('_', ' ')}
                </button>
              ))}
              <button
                type="button"
                onClick={requestExplanation}
                className="rounded-lg bg-[#6347f5] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#5238dc]"
              >
                Grounded Summary
              </button>
            </div>
            {actionFeedback && (
              <p className="text-xs font-medium text-[#0e1f3d]">{actionFeedback}</p>
            )}
            {groundedText && (
              <div className="rounded-lg border border-[#dde3ee] bg-[#f5f7fb] p-3 text-xs text-[#32415c]">
                {groundedText}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
