import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type RunSummary = Schemas['RunRead'];
export type RunDetail = Schemas['RunDetail'];
export type RunPage = Schemas['Page_RunRead_'];
export type RunNodeRead = Schemas['RunNodeRead'];
export type RunEdgeRead = Schemas['RunEdgeRead'];
export type RunLoopRead = Schemas['RunLoopRead'];
export type ChannelOutputRead = Schemas['ChannelOutputRead'];
export type CancelAccepted = Schemas['CancelAccepted'];
export type RunAccepted = Schemas['RunAccepted'];

const BASE = '/api/v1';

export interface RunFilters {
  status?: string;
  workflowId?: string;
  agentId?: string;
  limit?: number;
}

export async function listRuns(filters: RunFilters = {}, signal?: AbortSignal): Promise<RunPage> {
  const query = new URLSearchParams();
  if (filters.status) query.set('status', filters.status);
  if (filters.workflowId) query.set('workflowId', filters.workflowId);
  if (filters.agentId) query.set('agentId', filters.agentId);
  query.set('limit', String(filters.limit ?? 50));

  return apiRequest<RunPage>(`${BASE}/runs?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function getRunDetail(runId: string, signal?: AbortSignal): Promise<RunDetail> {
  return apiRequest<RunDetail>(`${BASE}/runs/${runId}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function cancelRun(runId: string): Promise<CancelAccepted> {
  return apiRequest<CancelAccepted>(`${BASE}/runs/${runId}/cancel`, { method: 'POST' });
}

export async function retryRun(runId: string): Promise<RunAccepted> {
  return apiRequest<RunAccepted>(`${BASE}/runs/${runId}/retry`, { method: 'POST' });
}
