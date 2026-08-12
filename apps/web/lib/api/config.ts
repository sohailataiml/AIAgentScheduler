/**
 * API endpoint resolution.
 *
 * Server components talk to the API over the private network
 * (`API_INTERNAL_URL`); the browser uses the publicly reachable origin.
 * Keeping the two separate is what makes one image work locally, in Compose,
 * and on a hosting platform.
 *
 * The browser value has to be resolved at *runtime*, not at build time. Next.js
 * inlines `process.env.NEXT_PUBLIC_*` into the client bundle when the image is
 * built, but a hosting platform does not tell you the public URL of a service
 * until after it exists - so a baked value would either be wrong or force a
 * rebuild for every environment. The root layout therefore writes the resolved
 * origin onto `window`, and this module prefers it. `NEXT_PUBLIC_API_BASE_URL`
 * still works and still wins at build time for local development.
 */

const DEFAULT_PUBLIC_BASE_URL = 'http://localhost:8000';

/** The global the root layout writes the runtime origin to. */
export const RUNTIME_API_BASE_URL_KEY = '__YUNO_API_BASE_URL__';

declare global {
  var __YUNO_API_BASE_URL__: string | undefined;
}

/**
 * The origin the *browser* should call.
 *
 * Order: the runtime value the server injected, then the build-time public
 * variable, then localhost. A server render has no `window`, so it reads the
 * environment directly and produces the same string the browser will get -
 * which is what keeps the markup identical across hydration.
 */
export function publicApiBaseUrl(): string {
  if (typeof window !== 'undefined' && window[RUNTIME_API_BASE_URL_KEY]) {
    return trimTrailingSlash(window[RUNTIME_API_BASE_URL_KEY]);
  }
  // `API_PUBLIC_URL` is checked *first*, and the order looks backwards until
  // you know that Next.js inlines `process.env.NEXT_PUBLIC_*` at build time on
  // the server as well as in the browser. That reference is a baked string
  // literal, not a lookup, so it is always truthy and would shadow anything
  // after it. Reading the plain variable first is what makes a runtime value
  // possible at all.
  //
  // Nothing regresses: Compose passes the public URL as a build argument and
  // does not set `API_PUBLIC_URL`, so it falls through to the baked value; a
  // local `pnpm dev` reads it from `.env` the same way.
  return trimTrailingSlash(
    process.env.API_PUBLIC_URL || process.env.NEXT_PUBLIC_API_BASE_URL || DEFAULT_PUBLIC_BASE_URL,
  );
}

/** The origin *server-side* code should call. Private network where there is one. */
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
