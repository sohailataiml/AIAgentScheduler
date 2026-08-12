import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiError, apiRequest } from '@/lib/api/client';

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('apiRequest', () => {
  it('returns the parsed body on success', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse({ status: 'alive', service: 'yuno-api' })),
    );

    await expect(apiRequest('/health/live')).resolves.toEqual({
      status: 'alive',
      service: 'yuno-api',
    });
  });

  it('sends JSON bodies with the correct content type', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }));
    vi.stubGlobal('fetch', fetchMock);

    await apiRequest('/api/v1/agents', { method: 'POST', json: { slug: 'writer' } });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.body).toBe('{"slug":"writer"}');
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json');
  });

  it('maps problem details onto ApiError', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        jsonResponse(
          {
            code: 'not_found',
            message: 'Agent does not exist.',
            details: { agentId: 'abc' },
            correlationId: 'corr-9',
          },
          { status: 404 },
        ),
      ),
    );

    const error = await apiRequest('/api/v1/agents/abc').catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.code).toBe('not_found');
    expect(apiError.status).toBe(404);
    expect(apiError.details).toEqual({ agentId: 'abc' });
    expect(apiError.correlationId).toBe('corr-9');
    expect(apiError.isTransient).toBe(false);
  });

  it('preserves the raw body for non-2xx domain payloads', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(jsonResponse({ status: 'not_ready', components: [] }, { status: 503 })),
    );

    const error = (await apiRequest('/health/ready').catch(
      (caught: unknown) => caught,
    )) as ApiError;

    expect(error.body).toEqual({ status: 'not_ready', components: [] });
    expect(error.isTransient).toBe(true);
  });

  it('turns transport failures into a network_error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('fetch failed')));

    const error = (await apiRequest('/health/ready').catch(
      (caught: unknown) => caught,
    )) as ApiError;

    expect(error.code).toBe('network_error');
    expect(error.status).toBe(0);
    expect(error.isTransient).toBe(true);
  });

  it('rejects non-JSON responses instead of returning undefined', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<html>oops</html>')));

    const error = (await apiRequest('/health/ready').catch(
      (caught: unknown) => caught,
    )) as ApiError;

    expect(error.code).toBe('invalid_response');
  });

  it('returns undefined for 204 responses', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));

    await expect(apiRequest('/api/v1/memories/abc', { method: 'DELETE' })).resolves.toBeUndefined();
  });
});
