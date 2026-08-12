import { afterEach, describe, expect, it, vi } from 'vitest';

import { fetchPlatformStatus } from '@/lib/api/health';

afterEach(() => {
  vi.unstubAllGlobals();
});

function readinessResponse(status: 'ready' | 'not_ready', httpStatus: number): Response {
  return new Response(
    JSON.stringify({
      status,
      components: [{ name: 'database', status: status === 'ready' ? 'ok' : 'error' }],
    }),
    { status: httpStatus, headers: { 'Content-Type': 'application/json' } },
  );
}

describe('fetchPlatformStatus', () => {
  it('reports a ready platform', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(readinessResponse('ready', 200)));

    const status = await fetchPlatformStatus();

    expect(status).toEqual({
      kind: 'reachable',
      readiness: { status: 'ready', components: [{ name: 'database', status: 'ok' }] },
    });
  });

  it('treats a 503 readiness answer as data, not as a failure', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(readinessResponse('not_ready', 503)));

    const status = await fetchPlatformStatus();

    expect(status.kind).toBe('reachable');
    if (status.kind === 'reachable') {
      expect(status.readiness.status).toBe('not_ready');
    }
  });

  it('reports an unreachable API when the request cannot complete', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')));

    const status = await fetchPlatformStatus();

    expect(status.kind).toBe('unreachable');
    if (status.kind === 'unreachable') {
      expect(status.code).toBe('network_error');
    }
  });
});
