import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type Agent = Schemas['AgentRead'];
export type AgentCreate = Schemas['AgentCreate'];
export type AgentUpdate = Schemas['AgentUpdate'];
export type TestTurnAccepted = Schemas['TestTurnAccepted'];
export type AgentPage = Schemas['Page_AgentRead_'];
export type RunDetail = Schemas['RunDetail'];
export type RunNode = Schemas['RunNodeRead'];
export type EventRecord = Schemas['EventRead'];
export type Memory = Schemas['MemoryRead'];
export type MemoryPage = Schemas['Page_MemoryRead_'];

const BASE = '/api/v1';

export async function listAgents(options?: {
  includeArchived?: boolean;
  signal?: AbortSignal;
}): Promise<AgentPage> {
  const query = options?.includeArchived ? '?includeArchived=true' : '';
  return apiRequest<AgentPage>(`${BASE}/agents${query}`, {
    cache: 'no-store',
    ...(options?.signal ? { signal: options.signal } : {}),
  });
}

export async function getAgent(agentId: string, signal?: AbortSignal): Promise<Agent> {
  return apiRequest<Agent>(`${BASE}/agents/${agentId}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function createAgent(payload: AgentCreate): Promise<Agent> {
  return apiRequest<Agent>(`${BASE}/agents`, { method: 'POST', json: payload });
}

export async function updateAgent(agentId: string, payload: AgentUpdate): Promise<Agent> {
  return apiRequest<Agent>(`${BASE}/agents/${agentId}`, { method: 'PATCH', json: payload });
}

export async function archiveAgent(agentId: string): Promise<Agent> {
  return apiRequest<Agent>(`${BASE}/agents/${agentId}`, { method: 'DELETE' });
}

export async function startTestTurn(
  agentId: string,
  input: string,
  idempotencyKey?: string,
): Promise<TestTurnAccepted> {
  return apiRequest<TestTurnAccepted>(`${BASE}/agents/${agentId}/test-turn`, {
    method: 'POST',
    json: { input },
    ...(idempotencyKey ? { headers: { 'Idempotency-Key': idempotencyKey } } : {}),
  });
}

export async function getRun(runId: string, signal?: AbortSignal): Promise<RunDetail> {
  return apiRequest<RunDetail>(`${BASE}/runs/${runId}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function listRunEvents(runId: string, after = 0): Promise<EventRecord[]> {
  return apiRequest<EventRecord[]>(`${BASE}/runs/${runId}/events?after=${after}`, {
    cache: 'no-store',
  });
}

export async function listMemories(agentId: string, signal?: AbortSignal): Promise<MemoryPage> {
  return apiRequest<MemoryPage>(`${BASE}/agents/${agentId}/memories`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function deleteMemory(memoryId: string): Promise<void> {
  await apiRequest<void>(`${BASE}/memories/${memoryId}`, { method: 'DELETE' });
}

export function runStreamUrl(runId: string, after: number, baseUrl: string): string {
  return `${baseUrl}${BASE}/events/stream?runId=${runId}&after=${after}`;
}
