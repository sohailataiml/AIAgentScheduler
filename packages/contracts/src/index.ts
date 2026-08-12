/**
 * Generated API contract surface.
 *
 * `src/generated/api.ts` is produced from the FastAPI OpenAPI document by
 * `pnpm run contracts` (see scripts/generate-contracts.mjs) and is committed so
 * a clean checkout type-checks without running Python. CI regenerates it and
 * fails on drift, so never hand-edit the generated file.
 */
export type { components, operations, paths } from './generated/api.js';

import type { components, paths } from './generated/api.js';

/** Response body of a successful `GET` on `path`. */
export type ApiResponse<
  Path extends keyof paths,
  Status extends number = 200,
> = paths[Path] extends {
  get: { responses: Record<Status, { content: { 'application/json': infer Body } }> };
}
  ? Body
  : never;

export type Schemas = components['schemas'];

/** Problem-details payload returned by every failing endpoint. */
export interface ApiErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown>;
  correlationId?: string;
}
