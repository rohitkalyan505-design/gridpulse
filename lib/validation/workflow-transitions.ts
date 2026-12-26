/**
 * GridPulse — Shared Workflow Transition Matrix (Client- & Server-Safe)
 * Mirrors server enforcement in services/alerts/workflow.ts so UI only shows
 * transitions permitted from the current state. Server validation remains authoritative.
 */

import type { WorkflowState } from '@/lib/validation/schemas';

export const ALLOWED_WORKFLOW_TRANSITIONS: Record<WorkflowState, readonly WorkflowState[]> = {
  OPEN: ['ACKNOWLEDGED', 'UNDER_REVIEW', 'DISMISSED'],
  ACKNOWLEDGED: ['UNDER_REVIEW', 'ACTION_PLANNED', 'DISMISSED'],
  UNDER_REVIEW: ['ACTION_PLANNED', 'RESOLVED', 'DISMISSED'],
  ACTION_PLANNED: ['UNDER_REVIEW', 'RESOLVED', 'DISMISSED'],
  RESOLVED: [],
  DISMISSED: [],
};

export function getAllowedNextStates(currentState: string): readonly WorkflowState[] {
  if (currentState in ALLOWED_WORKFLOW_TRANSITIONS) {
    return ALLOWED_WORKFLOW_TRANSITIONS[currentState as WorkflowState];
  }
  return [];
}
