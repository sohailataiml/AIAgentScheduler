#!/usr/bin/env node
/**
 * Regenerate the TypeScript API contract from FastAPI's OpenAPI document.
 *
 *   1. python -m yuno.scripts.dump_openapi packages/contracts/openapi.json
 *   2. openapi-typescript -> packages/contracts/src/generated/api.ts
 *
 * Both outputs are committed so a clean checkout builds without Python. CI runs
 * this and fails if the working tree changes, which catches contract drift.
 *
 * Pass --check to fail instead of writing when the output would change.
 */
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const isWindows = process.platform === 'win32';
const checkOnly = process.argv.includes('--check');

const openapiPath = join(repoRoot, 'packages', 'contracts', 'openapi.json');
const generatedPath = join(repoRoot, 'packages', 'contracts', 'src', 'generated', 'api.ts');

function readIfExists(path) {
  return existsSync(path) ? readFileSync(path, 'utf8') : null;
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    stdio: 'inherit',
    cwd: repoRoot,
    shell: isWindows,
    ...options,
  });
  if (result.status !== 0) {
    console.error(`[contracts] Command failed: ${command} ${args.join(' ')}`);
    process.exit(result.status ?? 1);
  }
}

const previousSpec = readIfExists(openapiPath);
const previousTypes = readIfExists(generatedPath);

run('node', [
  join(repoRoot, 'scripts', 'py.mjs'),
  '-m',
  'yuno.scripts.dump_openapi',
  openapiPath,
]);

run('pnpm', ['--filter', '@yuno/contracts', 'run', 'generate']);

if (checkOnly) {
  const specChanged = previousSpec !== readIfExists(openapiPath);
  const typesChanged = previousTypes !== readIfExists(generatedPath);
  if (specChanged || typesChanged) {
    console.error(
      '[contracts] Generated contracts are out of date. Run `pnpm run contracts` and commit the result.',
    );
    process.exit(1);
  }
  console.log('[contracts] Committed contracts match the API schema.');
} else {
  console.log('[contracts] Regenerated packages/contracts.');
}
