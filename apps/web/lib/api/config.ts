/**
 * API endpoint resolution.
 *
 * Server components talk to the API over the Compose network
 * (`API_INTERNAL_URL`); the browser uses the publicly reachable origin
 * (`NEXT_PUBLIC_API_BASE_URL`). Keeping the two separate is what makes the same
 * image work locally and inside Docker.
 */

const DEFAULT_PUBLIC_BASE_URL = 'http://localhost:8000';

export function publicApiBaseUrl(): string {
  return trimTrailingSlash(process.env.NEXT_PUBLIC_API_BASE_URL ?? DEFAULT_PUBLIC_BASE_URL);
}

export function serverApiBaseUrl(): string {
  return trimTrailingSlash(process.env.API_INTERNAL_URL ?? publicApiBaseUrl());
}

/** The base URL to use from wherever this code is currently executing. */
export function apiBaseUrl(): string {
  return typeof window === 'undefined' ? serverApiBaseUrl() : publicApiBaseUrl();
}

function trimTrailingSlash(value: string): string {
  return value.endsWith('/') ? value.slice(0, -1) : value;
}
