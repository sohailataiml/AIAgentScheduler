#!/usr/bin/env node
/**
 * Cross-platform Python launcher.
 *
 * Resolves an interpreter in this order:
 *   1. $YUNO_PYTHON
 *   2. apps/api/.venv (created by `make setup`)
 *   3. `py -3.12` (Windows launcher)
 *   4. python3.12 / python3 / python on PATH
 *
 * Commands always run with `apps/api` as the working directory so that Ruff,
 * mypy, pytest, and Alembic pick up `apps/api/pyproject.toml` as their root.
 *
 * Usage: node scripts/py.mjs -m pytest
 */
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const isWindows = process.platform === 'win32';

/** @returns {{command: string, prefixArgs: string[]} | null} */
function resolveInterpreter() {
  if (process.env.YUNO_PYTHON) {
    return { command: process.env.YUNO_PYTHON, prefixArgs: [] };
  }

  const venvPython = isWindows
    ? join(repoRoot, 'apps', 'api', '.venv', 'Scripts', 'python.exe')
    : join(repoRoot, 'apps', 'api', '.venv', 'bin', 'python');
  if (existsSync(venvPython)) {
    return { command: venvPython, prefixArgs: [] };
  }

  const candidates = isWindows
    ? [
        { command: 'py', prefixArgs: ['-3.12'] },
        { command: 'python', prefixArgs: [] },
      ]
    : [
        { command: 'python3.12', prefixArgs: [] },
        { command: 'python3', prefixArgs: [] },
        { command: 'python', prefixArgs: [] },
      ];

  for (const candidate of candidates) {
    const probe = spawnSync(candidate.command, [...candidate.prefixArgs, '--version'], {
      stdio: 'ignore',
      shell: isWindows,
    });
    if (probe.status === 0) {
      return candidate;
    }
  }
  return null;
}

const interpreter = resolveInterpreter();
if (!interpreter) {
  console.error('[yuno] No Python 3.12 interpreter found. Run `make setup` or set YUNO_PYTHON.');
  process.exit(1);
}

const apiDir = join(repoRoot, 'apps', 'api');

const result = spawnSync(
  interpreter.command,
  [...interpreter.prefixArgs, ...process.argv.slice(2)],
  {
    stdio: 'inherit',
    cwd: apiDir,
    shell: isWindows,
    env: { ...process.env, PYTHONPATH: apiDir },
  },
);

process.exit(result.status ?? 1);
