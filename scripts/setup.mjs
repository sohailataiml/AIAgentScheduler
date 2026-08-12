#!/usr/bin/env node
/**
 * One-shot developer bootstrap:
 *   - copies .env.example to .env when missing (never overwrites)
 *   - creates apps/api/.venv with Python 3.12 and installs the API in editable mode
 *   - installs pnpm workspace dependencies
 */
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const isWindows = process.platform === 'win32';

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    stdio: 'inherit',
    cwd: repoRoot,
    shell: isWindows,
    ...options,
  });
  if (result.status !== 0) {
    console.error(`[yuno] Command failed: ${command} ${args.join(' ')}`);
    process.exit(result.status ?? 1);
  }
}

// 1. Environment file
const envPath = join(repoRoot, '.env');
if (existsSync(envPath)) {
  console.log('[yuno] .env already exists, leaving it untouched.');
} else {
  copyFileSync(join(repoRoot, '.env.example'), envPath);
  console.log('[yuno] Created .env from .env.example.');
}

// 2. Python virtual environment
const venvDir = join(repoRoot, 'apps', 'api', '.venv');
const venvPython = isWindows
  ? join(venvDir, 'Scripts', 'python.exe')
  : join(venvDir, 'bin', 'python');

if (!existsSync(venvPython)) {
  console.log('[yuno] Creating apps/api/.venv ...');
  const bootstrap = isWindows
    ? [
        { command: 'py', args: ['-3.12', '-m', 'venv', venvDir] },
        { command: 'python', args: ['-m', 'venv', venvDir] },
      ]
    : [
        { command: 'python3.12', args: ['-m', 'venv', venvDir] },
        { command: 'python3', args: ['-m', 'venv', venvDir] },
      ];
  let created = false;
  for (const attempt of bootstrap) {
    const result = spawnSync(attempt.command, attempt.args, {
      stdio: 'inherit',
      cwd: repoRoot,
      shell: isWindows,
    });
    if (result.status === 0) {
      created = true;
      break;
    }
  }
  if (!created) {
    console.error('[yuno] Could not create a Python 3.12 virtual environment.');
    process.exit(1);
  }
}

console.log('[yuno] Installing API dependencies ...');
run(venvPython, ['-m', 'pip', 'install', '--upgrade', 'pip']);
run(venvPython, ['-m', 'pip', 'install', '-e', './apps/api[dev]']);

// 3. Node dependencies
console.log('[yuno] Installing workspace dependencies ...');
run('pnpm', ['install']);

console.log('[yuno] Setup complete. Next: `make up` (or `pnpm run up`).');
