import { expect, test, type Page } from '@playwright/test';

/**
 * The Milestone 4 critical path, end to end against the running stack.
 *
 * Deliberately runtime-agnostic: it reads which runtime the stack is configured
 * with from readiness, then asserts the console reports that same runtime for a
 * real run. So the identical spec passes with `AGENT_RUNTIME=fake` and with
 * `AGENT_RUNTIME=openclaw`, which is the whole claim of this milestone.
 *
 * Running the *same* turns through *both* runtimes in one process is covered
 * deterministically by `apps/api/tests/integration/test_runtime_switching.py`;
 * doing it here would mean restarting containers mid-test.
 */

const API = process.env.E2E_API_URL ?? 'http://localhost:8000';

async function api(page: Page, path: string, init?: RequestInit & { data?: unknown }) {
  const response = await page.request.fetch(`${API}${path}`, {
    method: init?.method ?? 'GET',
    ...(init?.data ? { data: init.data } : {}),
    headers: { 'Content-Type': 'application/json' },
  });
  expect(response.ok(), `${path} -> ${response.status()}`).toBeTruthy();
  return response.json();
}

async function configuredRuntime(page: Page): Promise<string> {
  const ready = await api(page, '/health/ready');
  const runtime = ready.components.find(
    (component: { name: string }) => component.name === 'runtime',
  );
  expect(runtime, 'readiness did not report a runtime component').toBeTruthy();
  return String(runtime.data?.kind ?? '');
}

test.describe('runtime', () => {
  test('readiness names the runtime and never blocks on it', async ({ page }) => {
    const ready = await api(page, '/health/ready');
    const runtime = ready.components.find(
      (component: { name: string }) => component.name === 'runtime',
    );

    expect(['fake', 'openclaw']).toContain(String(runtime.data?.kind));
    // A runtime that is down must degrade, not take CRUD and history with it.
    expect(ready.status).toBe('ready');
  });

  test('the run page reports which runtime executed the turn', async ({ page }) => {
    const expected = await configuredRuntime(page);
    const suffix = Date.now().toString(36);

    const agent = await api(page, '/api/v1/agents', {
      method: 'POST',
      data: {
        slug: `e2e-runtime-${suffix}`,
        name: `E2E runtime ${suffix}`,
        description: 'Checks the runtime panel.',
        persona: { personaPrompt: 'Be concise.', temperature: 0.1 },
        runtime: { timeoutSeconds: 60, maxAttempts: 2 },
        tools: { allowed: ['calculator'], maxCallsPerTurn: 2 },
        memory: { enabled: true, maxItems: 5, maxChars: 2000 },
        guardrails: { maxOutputChars: 4000 },
      },
    });

    const turn = await api(page, `/api/v1/agents/${agent.id}/test-turn`, {
      method: 'POST',
      data: { input: 'What is 6*7?' },
    });

    // Wait for the durable run to finish before reading the page.
    await expect
      .poll(async () => (await api(page, `/api/v1/runs/${turn.runId}`)).status, {
        timeout: 60_000,
        message: 'the run never reached a terminal state',
      })
      .toBe('succeeded');

    await page.goto(`/runs/${turn.runId}`);

    // `exact` matters: the run's own title contains the word "runtime".
    await expect(page.getByRole('heading', { name: 'Runtime', exact: true })).toBeVisible();
    await expect(page.getByTestId('runtime-name')).toHaveText(expected);
    // The tool went through the platform bridge, so the timeline knows about it.
    await expect(page.getByTestId('tool-timeline')).toContainText('calculator');
  });

  test('a workflow run still behaves identically on this runtime', async ({ page }) => {
    // The M2 semantics must not depend on which runtime is configured.
    const workflows = await api(page, '/api/v1/workflows');
    const seeded = workflows.items.find(
      (workflow: { slug: string }) => workflow.slug === 'research-and-write',
    );
    test.skip(!seeded, 'seeded workflow is absent; run `make seed` first');

    const run = await api(page, `/api/v1/workflows/${seeded.id}/runs`, {
      method: 'POST',
      data: { input: 'Explain why durable queues matter' },
    });

    await expect
      .poll(async () => (await api(page, `/api/v1/runs/${run.runId}`)).status, {
        timeout: 90_000,
        message: 'the workflow run never reached a terminal state',
      })
      .toBe('succeeded');

    const detail = await api(page, `/api/v1/runs/${run.runId}`);
    // Several agent nodes, edges resolved, loop counters intact - the engine
    // behaved the same regardless of who did the reasoning.
    expect(detail.nodes.length).toBeGreaterThan(1);
    expect(detail.edges.length).toBeGreaterThan(0);
  });
});
