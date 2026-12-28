'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import {
  EmptyStatePanel,
  EvidenceBadge,
  PriorityBadge,
  QualityBadge,
  SyntheticBadge,
  WorkflowStateBadge,
} from '@/components/domain/status-badges';
import { Alert } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { FormField } from '@/components/ui/form-field';
import { Select, Textarea } from '@/components/ui/input';
import { LoadingPanel } from '@/components/ui/skeleton';
import {
  filterRecommendationsByFacet,
  PRIORITY_BAND_DEFINITIONS,
} from '@/lib/product/catalog';
import { validateTransitionNote } from '@/lib/ui/table-utils';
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
  const [noteError, setNoteError] = useState<string | null>(null);
  const [actionFeedback, setActionFeedback] = useState<{ kind: 'success' | 'error'; text: string } | null>(null);
  const [groundedText, setGroundedText] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [priorityFilter, setPriorityFilter] = useState('ALL');
  const [stateFilter, setStateFilter] = useState('ALL');
  const [cursor, setCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [totalCount, setTotalCount] = useState(0);

  const visibleItems = useMemo(
    () =>
      filterRecommendationsByFacet(items, {
        priority: priorityFilter,
        workflowState: stateFilter,
      }),
    [items, priorityFilter, stateFilter],
  );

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
        setSelected(json.recommendations.length > 0 ? json.recommendations[0] : null);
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
    if (!selected || isSubmitting) return;
    const validationError = validateTransitionNote(targetState, note);
    if (validationError) {
      setNoteError(validationError);
      setActionFeedback(null);
      return;
    }
    setNoteError(null);
    setActionFeedback(null);
    setIsSubmitting(true);
    try {
      const res = await fetch(
        `/api/recommendations/${encodeURIComponent(selected.recommendationId)}/transition`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            targetState,
            expectedVersion: selected.workflowVersion,
            reason: targetState === 'DISMISSED' ? note.trim() : null,
            resolutionNotes: targetState === 'RESOLVED' ? note.trim() : null,
            actionPlanSummary: targetState === 'ACTION_PLANNED' ? note.trim() : null,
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
        setActionFeedback({ kind: 'error', text: json.message ?? 'Transition rejected by server.' });
        return;
      }
      setSelected(json.recommendation);
      setItems((prev) =>
        prev.map((p) =>
          p.recommendationId === json.recommendation!.recommendationId ? json.recommendation! : p,
        ),
      );
      setNote('');
      setActionFeedback({
        kind: 'success',
        text: `Workflow updated to ${json.recommendation.workflowState.replaceAll('_', ' ')}.`,
      });
    } catch {
      setActionFeedback({ kind: 'error', text: 'Network error while submitting workflow transition.' });
    } finally {
      setIsSubmitting(false);
    }
  }

  async function requestExplanation() {
    if (!selected || isSubmitting) return;
    setGroundedText(null);
    setIsSubmitting(true);
    try {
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
    } catch {
      setGroundedText('Unable to contact explanation endpoint.');
    } finally {
      setIsSubmitting(false);
    }
  }

  if (state === 'loading') {
    return <LoadingPanel label="Loading operational recommendations..." />;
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

  const allowedNext = selected ? getAllowedNextStates(selected.workflowState) : [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-wrap gap-3">
          <div className="w-40">
            <label htmlFor="rec-priority-filter" className="block text-[11px] font-medium text-muted-foreground mb-1">
              Priority Band (J1)
            </label>
            <Select
              id="rec-priority-filter"
              value={priorityFilter}
              onChange={(e) => setPriorityFilter(e.target.value)}
            >
              <option value="ALL">All priorities</option>
              {PRIORITY_BAND_DEFINITIONS.map((p) => (
                <option key={p.band} value={p.band}>{p.band}</option>
              ))}
            </Select>
          </div>
          <div className="w-44">
            <label htmlFor="rec-state-filter" className="block text-[11px] font-medium text-muted-foreground mb-1">
              Workflow State
            </label>
            <Select
              id="rec-state-filter"
              value={stateFilter}
              onChange={(e) => setStateFilter(e.target.value)}
            >
              <option value="ALL">All states</option>
              <option value="OPEN">OPEN</option>
              <option value="ACKNOWLEDGED">ACKNOWLEDGED</option>
              <option value="UNDER_REVIEW">UNDER REVIEW</option>
              <option value="ACTION_PLANNED">ACTION PLANNED</option>
              <option value="RESOLVED">RESOLVED</option>
              <option value="DISMISSED">DISMISSED</option>
            </Select>
          </div>
        </div>
        <p className="text-[11px] text-muted-foreground">
          Advisory priority bands only (no 0–100 health score). All recommendations require human review.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      <div className="lg:col-span-5 space-y-2">
        <p className="text-xs text-muted-foreground">
          Showing {visibleItems.length} of {items.length} loaded ({totalCount} total)
        </p>
        {visibleItems.length === 0 ? (
          <Card className="p-4 text-xs text-muted-foreground">
            No loaded recommendations match the current filter.
          </Card>
        ) : (
        visibleItems.map((rec) => {
          const active = selected?.recommendationId === rec.recommendationId;
          return (
            <button
              key={rec.recommendationId}
              type="button"
              aria-pressed={active}
              onClick={() => {
                setSelected(rec);
                setGroundedText(null);
                setActionFeedback(null);
                setNoteError(null);
              }}
              className={`w-full text-left rounded-xl border p-4 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                active
                  ? 'border-accent bg-card ring-1 ring-accent'
                  : 'border-border bg-card hover:border-input'
              }`}
            >
              <span className="flex items-center justify-between gap-2">
                <PriorityBadge priority={rec.priority} />
                <WorkflowStateBadge state={rec.workflowState} />
              </span>
              <span className="mt-2 block text-sm font-semibold text-foreground">
                {rec.title} {rec.isSynthetic ? <SyntheticBadge /> : null}
              </span>
              <span className="mt-1 block text-xs font-mono text-muted-foreground">
                {rec.assetId} · {rec.actionType}
              </span>
            </button>
          );
        })
        )}
        {(cursor || hasMore) ? (
          <div className="flex gap-2 pt-2">
            {cursor ? (
              <Button type="button" variant="outline" size="sm" onClick={() => setCursor(null)}>
                First Page
              </Button>
            ) : null}
            {hasMore && nextCursor ? (
              <Button type="button" variant="outline" size="sm" onClick={() => setCursor(nextCursor)}>
                Next Page
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>

      {selected ? (
        <Card className="lg:col-span-7 p-6 space-y-5">
          <div className="flex flex-wrap items-center gap-2">
            <PriorityBadge priority={selected.priority} />
            <WorkflowStateBadge state={selected.workflowState} />
            <EvidenceBadge evidence={selected.evidence} />
            <QualityBadge quality={selected.quality} />
            {selected.isSynthetic ? <SyntheticBadge /> : null}
          </div>

          <div>
            <h2 className="text-lg font-semibold text-foreground">{selected.title}</h2>
            <p className="mt-2 text-sm text-foreground/85 leading-relaxed">{selected.explanation}</p>
          </div>

          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-lg bg-secondary/60 p-4 text-xs">
            <div>
              <dt className="text-muted-foreground">Asset / Run ID</dt>
              <dd className="font-mono text-foreground mt-0.5 break-all">
                <Link href={`/assets/${encodeURIComponent(selected.assetId)}`} className="text-accent hover:underline">
                  {selected.assetId}
                </Link>{' '}
                / {selected.runId}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Rule &amp; Policy</dt>
              <dd className="font-mono text-foreground mt-0.5 break-all">
                {selected.ruleId} v{selected.ruleVersion} · {selected.policyId}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Policy Digest</dt>
              <dd className="font-mono text-foreground mt-0.5 break-all">
                {selected.policyDigest || 'UNKNOWN'}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Source Events</dt>
              <dd className="font-mono text-foreground mt-0.5 break-all">
                {selected.sourceEventIds.length > 0 ? selected.sourceEventIds.join(', ') : 'None'}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Source Measurement Refs</dt>
              <dd className="font-mono text-foreground mt-0.5 break-all">
                {selected.sourceMeasurementRefs.length > 0 ? selected.sourceMeasurementRefs.join(', ') : 'None recorded'}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Human Review Required</dt>
              <dd className="font-medium text-foreground mt-0.5">
                {selected.requiresHumanReview ? 'Yes (mandatory)' : 'No'}
              </dd>
            </div>
          </dl>

          {selected.missingInformation.length > 0 ? (
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Missing Information
              </h3>
              <ul className="mt-1.5 list-disc list-inside text-xs text-foreground/85 space-y-1">
                {selected.missingInformation.map((m) => (
                  <li key={m}>{m}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="flex flex-wrap gap-3 text-xs">
            <Link href="/analytics" className="font-medium text-accent hover:underline">
              M1–M7 Anomaly Reference →
            </Link>
            <Link href="/reports" className="font-medium text-accent hover:underline">
              Reports &amp; Export Lineage →
            </Link>
          </div>

          {selected.limitations.length > 0 ? (
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Known Limitations
              </h3>
              <ul className="mt-1.5 list-disc list-inside text-xs text-foreground/85 space-y-1">
                {selected.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="border-t border-border pt-4 space-y-3">
            {allowedNext.length > 0 ? (
              <FormField
                id="operator-transition-note"
                label="Operator Note"
                description="Documented rationale (at least 5 characters) required for Action Planned, Resolved, or Dismissed."
                error={noteError}
              >
                <Textarea
                  value={note}
                  disabled={isSubmitting}
                  onChange={(e) => {
                    setNote(e.target.value);
                    if (noteError) setNoteError(null);
                  }}
                  rows={2}
                  placeholder="Enter documented review rationale, action plan, or resolution evidence..."
                />
              </FormField>
            ) : (
              <p className="text-xs font-medium text-muted-foreground">
                This recommendation is in terminal state ({selected.workflowState}); no further transitions are permitted.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              {allowedNext.map((st) => (
                <Button
                  key={st}
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={isSubmitting}
                  onClick={() => submitTransition(st)}
                >
                  {st.replaceAll('_', ' ')}
                </Button>
              ))}
              <Button
                type="button"
                size="sm"
                disabled={isSubmitting}
                onClick={requestExplanation}
                className="bg-accent text-accent-foreground hover:bg-accent/90"
              >
                {isSubmitting ? 'Working...' : 'Grounded Summary'}
              </Button>
            </div>
            {actionFeedback ? (
              <Alert variant={actionFeedback.kind}>{actionFeedback.text}</Alert>
            ) : null}
            {groundedText ? (
              <Alert variant="info" title="Deterministic Grounded Explanation">
                {groundedText}
              </Alert>
            ) : null}
          </div>
        </Card>
      ) : null}
      </div>
    </div>
  );
}
