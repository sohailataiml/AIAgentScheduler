import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type ChannelConnection = Schemas['ChannelConnectionRead'];
export type ChannelHealth = Schemas['ChannelHealthRead'];
export type ChannelUpdateRecord = Schemas['ChannelUpdateRead'];
export type ChannelUpdatePage = Schemas['Page_ChannelUpdateRead_'];
export type ChannelOutput = Schemas['ChannelDeliveryRead'];
export type ChannelOutputPage = Schemas['Page_ChannelDeliveryRead_'];
export type WebhookRegistration = Schemas['WebhookRegistrationResult'];
export type ChannelTestResult = Schemas['ChannelTestResult'];
export type ChannelOutputReplayResult = Schemas['ChannelOutputReplayResult'];

const BASE = '/api/v1';

export async function listChannels(signal?: AbortSignal): Promise<ChannelConnection[]> {
  return apiRequest<ChannelConnection[]>(`${BASE}/channels`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export interface ConnectChannelInput {
  channel?: 'telegram';
  defaultWorkflowId?: string | null;
  defaultAgentId?: string | null;
  allowedChatIds?: string[];
  mode?: 'webhook' | 'polling';
  registerWebhook?: boolean;
}

/**
 * Connect or reconfigure the workspace's channel.
 *
 * There is deliberately no token field: the bot credential comes from the
 * server's environment, so it never travels through a browser, a request log,
 * or a fetch call here.
 */
export async function connectChannel(input: ConnectChannelInput): Promise<ChannelConnection> {
  return apiRequest<ChannelConnection>(`${BASE}/channels`, {
    method: 'POST',
    json: { channel: 'telegram', ...input },
  });
}

export async function updateChannel(
  connectionId: string,
  changes: Partial<{
    status: 'active' | 'disabled';
    defaultWorkflowId: string | null;
    defaultAgentId: string | null;
    allowedChatIds: string[];
    mode: 'webhook' | 'polling';
  }>,
): Promise<ChannelConnection> {
  return apiRequest<ChannelConnection>(`${BASE}/channels/${connectionId}`, {
    method: 'PATCH',
    json: changes,
  });
}

export async function registerWebhook(connectionId: string): Promise<WebhookRegistration> {
  return apiRequest<WebhookRegistration>(`${BASE}/channels/${connectionId}/webhook`, {
    method: 'POST',
  });
}

export async function unregisterWebhook(connectionId: string): Promise<WebhookRegistration> {
  return apiRequest<WebhookRegistration>(`${BASE}/channels/${connectionId}/webhook`, {
    method: 'DELETE',
  });
}

export async function sendTestMessage(
  connectionId: string,
  chatId: string,
  text: string,
): Promise<ChannelTestResult> {
  return apiRequest<ChannelTestResult>(`${BASE}/channels/${connectionId}/test`, {
    method: 'POST',
    json: { chatId, text },
  });
}

export async function listChannelUpdates(
  limit = 25,
  signal?: AbortSignal,
): Promise<ChannelUpdatePage> {
  return apiRequest<ChannelUpdatePage>(`${BASE}/channel-updates?limit=${limit}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export interface ChannelOutputFilters {
  status?: string;
  failedOnly?: boolean;
  limit?: number;
}

export async function listChannelOutputs(
  filters: ChannelOutputFilters = {},
  signal?: AbortSignal,
): Promise<ChannelOutputPage> {
  const query = new URLSearchParams();
  if (filters.status) query.set('status', filters.status);
  if (filters.failedOnly) query.set('failedOnly', 'true');
  query.set('limit', String(filters.limit ?? 25));

  return apiRequest<ChannelOutputPage>(`${BASE}/channel-outputs?${query.toString()}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

/**
 * Idempotent on the server: an output that is not in a replayable state answers
 * `replayed: false` rather than being sent a second time.
 */
export async function replayChannelOutput(outputId: string): Promise<ChannelOutputReplayResult> {
  return apiRequest<ChannelOutputReplayResult>(`${BASE}/channel-outputs/${outputId}/replay`, {
    method: 'POST',
  });
}
