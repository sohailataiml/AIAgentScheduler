import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type OperationsSnapshot = Schemas['OperationsSnapshotRead'];
export type ActiveRun = Schemas['ActiveRunRead'];
export type QueueDepth = Schemas['QueueDepthRead'];
export type WorkerLiveness = Schemas['WorkerLivenessRead'];
export type UpcomingOccurrence = Schemas['UpcomingOccurrenceRead'];

const BASE = '/api/v1';

/**
 * One request, not a dozen.
 *
 * A dashboard assembled from twelve calls shows twelve moments in time, and the
 * numbers disagree with each other in ways that look exactly like bugs.
 */
export async function fetchOperationsSnapshot(signal?: AbortSignal): Promise<OperationsSnapshot> {
  return apiRequest<OperationsSnapshot>(`${BASE}/operations/snapshot`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}
