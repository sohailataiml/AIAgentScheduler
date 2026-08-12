import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type Message = Schemas['MessageRead'];
export type MessagePage = Schemas['Page_MessageRead_'];
export type Delivery = Schemas['DeliveryRead'];
export type DeadLetter = Schemas['DeadLetterRead'];
export type DeadLetterPage = Schemas['Page_DeadLetterRead_'];
export type ReplayResult = Schemas['ReplayResult'];

const BASE = '/api/v1';

export interface MessageFilters {
  toAgentId?: string;
  fromAgentId?: string;
  runId?: string;
  status?: string;
  limit?: number;
}

export async function listMessages(
  filters: MessageFilters = {},
  signal?: AbortSignal,
): Promise<MessagePage> {
  const query = new URLSearchParams();
  if (filters.toAgentId) query.set('toAgentId', filters.toAgentId);
  if (filters.fromAgentId) query.set('fromAgentId', filters.fromAgentId);
  if (filters.runId) query.set('runId', filters.runId);
  if (filters.status) query.set('status', filters.status);
  query.set('limit', String(filters.limit ?? 50));

  return apiRequest<MessagePage>(`${BASE}/messages?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function listDeadLetters(
  includeReplayed = false,
  signal?: AbortSignal,
): Promise<DeadLetterPage> {
  const query = new URLSearchParams({ includeReplayed: String(includeReplayed) });
  return apiRequest<DeadLetterPage>(`${BASE}/dead-letters?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

/**
 * Replaying is idempotent on the server: the dead letter is claimed with a
 * conditional update, so a double-click returns `replayed: false` rather than
 * delivering the message twice.
 */
export async function replayDeadLetter(deadLetterId: string): Promise<ReplayResult> {
  return apiRequest<ReplayResult>(`${BASE}/dead-letters/${deadLetterId}/replay`, {
    method: 'POST',
  });
}
