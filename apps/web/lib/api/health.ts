import type { Schemas } from '@yuno/contracts';

import { ApiError, apiRequest } from './client';

export type ReadinessResponse = Schemas['ReadinessResponse'];
export type ComponentStatus = Schemas['ComponentStatus'];
export type LivenessResponse = Schemas['LivenessResponse'];

export type PlatformStatus =
  | { kind: 'reachable'; readiness: ReadinessResponse }
  | { kind: 'unreachable'; code: string; message: string };

/**
 * Readiness for the status page.
 *
 * A 503 is a valid, informative answer - not an exception - because the whole
 * point of the page is to show which dependency is down.
 */
export async function fetchPlatformStatus(signal?: AbortSignal): Promise<PlatformStatus> {
  try {
    const readiness = await apiRequest<ReadinessResponse>('/health/ready', {
      cache: 'no-store',
      signal,
    });
    return { kind: 'reachable', readiness };
  } catch (error) {
    if (error instanceof ApiError && error.status === 503 && isReadiness(error.body)) {
      return { kind: 'reachable', readiness: error.body };
    }
    if (error instanceof ApiError) {
      return { kind: 'unreachable', code: error.code, message: error.message };
    }
    throw error;
  }
}

function isReadiness(value: unknown): value is ReadinessResponse {
  return (
    typeof value === 'object' &&
    value !== null &&
    'status' in value &&
    Array.isArray((value as { components?: unknown }).components)
  );
}
