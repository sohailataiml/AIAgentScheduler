import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type ScheduleRead = Schemas['ScheduleRead'];
export type ScheduleOccurrence = Schemas['ScheduleOccurrenceRead'];
export type OccurrencePage = Schemas['Page_ScheduleOccurrenceRead_'];
export type ConversationSummary = Schemas['ConversationSummaryRead'];
export type SummaryPage = Schemas['Page_ConversationSummaryRead_'];
export type GuardrailDecision = Schemas['GuardrailDecisionRead'];
export type GuardrailPage = Schemas['Page_GuardrailDecisionRead_'];

const BASE = '/api/v1';

export async function listSchedules(
  enabledOnly = false,
  signal?: AbortSignal,
): Promise<ScheduleRead[]> {
  const query = new URLSearchParams({ enabledOnly: String(enabledOnly) });
  return apiRequest<ScheduleRead[]>(`${BASE}/schedules?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function listOccurrences(
  filters: { scheduleId?: string; status?: string; limit?: number } = {},
  signal?: AbortSignal,
): Promise<OccurrencePage> {
  const query = new URLSearchParams();
  if (filters.scheduleId) query.set('scheduleId', filters.scheduleId);
  if (filters.status) query.set('status', filters.status);
  query.set('limit', String(filters.limit ?? 50));

  return apiRequest<OccurrencePage>(`${BASE}/schedule-occurrences?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function listConversationSummaries(
  agentId?: string,
  signal?: AbortSignal,
): Promise<SummaryPage> {
  const query = new URLSearchParams();
  if (agentId) query.set('agentId', agentId);

  return apiRequest<SummaryPage>(`${BASE}/conversation-summaries?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function listGuardrailDecisions(
  filters: { agentId?: string; runId?: string; stage?: string; decision?: string } = {},
  signal?: AbortSignal,
): Promise<GuardrailPage> {
  const query = new URLSearchParams();
  if (filters.agentId) query.set('agentId', filters.agentId);
  if (filters.runId) query.set('runId', filters.runId);
  if (filters.stage) query.set('stage', filters.stage);
  if (filters.decision) query.set('decision', filters.decision);

  return apiRequest<GuardrailPage>(`${BASE}/guardrail-decisions?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}
