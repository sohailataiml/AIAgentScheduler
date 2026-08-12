/**
 * Thin fetch wrapper around the Yuno control plane.
 *
 * Every failure - transport, HTTP, or malformed body - surfaces as an
 * `ApiError` carrying the server's problem-details `code` and `correlationId`,
 * so UI components have one error shape to render.
 */
import type { ApiErrorBody } from '@yuno/contracts';

import { apiBaseUrl } from './config';

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: Record<string, unknown>;
  readonly correlationId?: string;
  /**
   * The parsed response body, if there was one. Some endpoints (notably
   * `/health/ready`) answer a non-2xx status with a meaningful domain payload
   * rather than a problem-details document.
   */
  readonly body: unknown;

  constructor(init: {
    code: string;
    message: string;
    status: number;
    details?: Record<string, unknown>;
    correlationId?: string;
    body?: unknown;
  }) {
    super(init.message);
    this.name = 'ApiError';
    this.code = init.code;
    this.status = init.status;
    this.details = init.details ?? {};
    this.correlationId = init.correlationId;
    this.body = init.body ?? null;
  }

  /** True when retrying the same request could plausibly succeed. */
  get isTransient(): boolean {
    return this.status === 0 || this.status === 503 || this.status >= 500;
  }
}

export interface RequestOptions extends Omit<RequestInit, 'body'> {
  /** JSON body; serialized and given the correct content type. */
  json?: unknown;
  /** Passed straight through to fetch; `no-store` for live status views. */
  cache?: RequestCache;
  signal?: AbortSignal;
}

export async function apiRequest<TResponse>(
  path: string,
  options: RequestOptions = {},
): Promise<TResponse> {
  const { json, headers, ...rest } = options;
  const url = `${apiBaseUrl()}${path}`;

  let response: Response;
  try {
    response = await fetch(url, {
      ...rest,
      headers: {
        Accept: 'application/json',
        ...(json === undefined ? {} : { 'Content-Type': 'application/json' }),
        ...headers,
      },
      ...(json === undefined ? {} : { body: JSON.stringify(json) }),
    });
  } catch (cause) {
    throw new ApiError({
      code: 'network_error',
      message: `Could not reach the Yuno API at ${url}.`,
      status: 0,
      details: { cause: cause instanceof Error ? cause.message : String(cause) },
    });
  }

  if (response.status === 204) {
    return undefined as TResponse;
  }

  const body = await readJson(response);

  if (!response.ok) {
    const problem = (body ?? {}) as Partial<ApiErrorBody>;
    throw new ApiError({
      code: problem.code ?? 'http_error',
      message: problem.message ?? `Request failed with status ${response.status}.`,
      status: response.status,
      details: problem.details,
      correlationId: problem.correlationId ?? response.headers.get('x-correlation-id') ?? undefined,
      body,
    });
  }

  return body as TResponse;
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) {
    return null;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new ApiError({
      code: 'invalid_response',
      message: 'The API returned a response that was not valid JSON.',
      status: response.status,
    });
  }
}
