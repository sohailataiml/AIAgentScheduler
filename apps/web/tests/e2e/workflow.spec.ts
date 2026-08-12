import { expect, test, type Page } from '@playwright/test';

/**
 * The Milestone 2 critical path, end to end against the running stack:
 *
 *   build a workflow in the editor -> validate -> publish -> run it ->
 *   watch it over SSE -> reload the finished run from PostgreSQL.
 *
 * A second test exercises the seeded rejection loop and asserts that the
 * revision produced separate immutable node executions.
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

test.describe('workflow editor and execution', () => {
  test('build, validate, publish, run, and watch a workflow', async ({ page }) => {
    const suffix = Date.now().toString(36);
    const slug = `e2e-${suffix}`;

    // --- create through the UI -------------------------------------------
    await page.goto('/workflows');
    await expect(page.getByRole('heading', { name: 'Visual agent workflows' })).toBeVisible();

    await page.getByRole('textbox', { name: 'Name', exact: true }).fill(`E2E ${suffix}`);
    await page.getByRole('textbox', { name: /^Slug/ }).fill(slug);
    await page.getByRole('button', { name: 'Create workflow' }).click();

    await expect(page).toHaveURL(/\/workflows\/[0-9a-f-]+$/);
    await expect(page.getByTestId('workflow-canvas')).toBeVisible();

    // The starter graph is a connected trigger and end, so it is already valid.
    await expect(page.getByText('Graph is valid')).toBeVisible();

    // --- add an agent node and wire it in ---------------------------------
    await page.getByRole('button', { name: /^Agent/ }).click();
    await expect(page.getByText('Unsaved changes')).toBeVisible();

    // The inspector opens on the node that was just added.
    const agentSelect = page.getByTestId('agent-select');
    await expect(agentSelect).toBeVisible();
    await agentSelect.selectOption({ label: 'Researcher' });

    // An unconnected node is invalid, and the editor says which node.
    await expect(page.getByText(/\d+ error/)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('orphan_node')).toBeVisible();

    // Publishing is blocked while errors remain.
    await expect(page.getByRole('button', { name: 'Publish' })).toBeDisabled();

    // --- wire the node up through the API, then confirm the editor agrees --
    const workflowId = page.url().split('/').pop()!;
    const current = await api(page, `/api/v1/workflows/${workflowId}`);
    const definition = current.draft;
    const agentNode = definition.nodes.find((node: { type: string }) => node.type === 'agent');
    const trigger = definition.nodes.find((node: { type: string }) => node.type === 'trigger');
    const end = definition.nodes.find((node: { type: string }) => node.type === 'end');

    definition.edges = [
      {
        id: 'w1',
        source: trigger.id,
        target: agentNode.id,
        label: '',
        condition: { type: 'always' },
      },
      { id: 'w2', source: agentNode.id, target: end.id, label: '', condition: { type: 'always' } },
    ];
    await api(page, `/api/v1/workflows/${workflowId}`, {
      method: 'PATCH',
      data: { definition },
    });

    await page.reload();
    await expect(page.getByText('Graph is valid')).toBeVisible();

    // --- publish ----------------------------------------------------------
    await page.getByRole('button', { name: 'Publish' }).click();
    await expect(page.getByText(/Published version 1/)).toBeVisible();

    // --- run it and watch ------------------------------------------------
    await page.getByLabel('Trigger input').fill('Explain why durable queues matter');
    await page.getByRole('button', { name: 'Start run' }).click();

    await expect(page).toHaveURL(/\/runs\/[0-9a-f-]+$/);
    await expect(page.getByTestId('run-graph')).toBeVisible();

    // Progress arrives over SSE; the run reaches a terminal state on its own.
    // Assert on the run's own status, not a node's, so the wait is meaningful.
    await expect(page.getByTestId('run-status')).toHaveAttribute('data-status', 'succeeded', {
      timeout: 60_000,
    });

    // --- the finished run reloads from PostgreSQL -------------------------
    await page.reload();
    await expect(page.getByTestId('run-status')).toHaveAttribute('data-status', 'succeeded');
    await expect(page.getByRole('heading', { name: 'Event timeline' })).toBeVisible();

    const runId = page.url().split('/').pop()!;
    const run = await api(page, `/api/v1/runs/${runId}`);
    expect(run.status).toBe('succeeded');
    expect(run.nodes.length).toBe(3);
    expect(run.workflowVersion).toBe(1);
  });

  test('the seeded rejection loop produces separate immutable iterations', async ({ page }) => {
    const workflows = await api(page, '/api/v1/workflows');
    const seeded = workflows.items.find(
      (workflow: { slug: string }) => workflow.slug === 'research-and-write',
    );
    test.skip(!seeded, 'run `make seed` before the end-to-end tests');

    await page.goto(`/workflows/${seeded.id}`);
    await page.getByLabel('Trigger input').fill('Explain why durable queues matter');
    await page.getByRole('button', { name: 'Start run' }).click();

    await expect(page).toHaveURL(/\/runs\/[0-9a-f-]+$/);
    await expect(page.getByTestId('run-status')).toHaveAttribute('data-status', 'succeeded', {
      timeout: 60_000,
    });

    const runId = page.url().split('/').pop()!;
    const run = await api(page, `/api/v1/runs/${runId}`);

    const writerRuns = run.nodes.filter((node: { nodeKey: string }) => node.nodeKey === 'writer');
    expect(writerRuns.length).toBe(2);
    expect(writerRuns.map((node: { iteration: number }) => node.iteration).sort()).toEqual([0, 1]);
    // The rejected draft is preserved, not overwritten by the revision.
    expect(writerRuns[0].output.text).not.toBe(writerRuns[1].output.text);
    expect(run.loops[0].iteration).toBe(1);

    // Both iterations are listed in the UI, each as its own execution.
    const executions = page.getByTestId('node-executions');
    await expect(executions.getByText('writer#0')).toBeVisible();
    await expect(executions.getByText('writer#1')).toBeVisible();
  });

  test('the run list filters by status and opens a run', async ({ page }) => {
    await page.goto('/runs');
    await expect(page.getByRole('heading', { name: 'Run history' })).toBeVisible();

    await page.getByRole('link', { name: 'succeeded', exact: true }).click();
    await expect(page).toHaveURL(/status=succeeded/);

    const first = page.locator('.run-list a').first();
    if (await first.count()) {
      await first.click();
      await expect(page.getByRole('heading', { name: 'Run status' })).toBeVisible();
    }
  });
});
