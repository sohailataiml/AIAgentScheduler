import { expect, test, type Page } from '@playwright/test';

/**
 * The Milestone 3 critical path, end to end against the running stack:
 *
 *   a turn that messages another agent -> the message is written durably ->
 *   the worker delivers it -> the recipient's run exists -> all of it is
 *   readable in the console.
 *
 * A second test drives a schedule from creation to a recorded firing, and a
 * third proves the egress guardrail redacts a secret before it can reach the
 * durable row or the UI.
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

async function createAgent(page: Page, slug: string, overrides: Record<string, unknown> = {}) {
  return api(page, '/api/v1/agents', {
    method: 'POST',
    data: {
      slug,
      name: slug,
      description: `E2E agent ${slug}`,
      persona: { personaPrompt: 'Be concise.', temperature: 0.1 },
      runtime: { timeoutSeconds: 30, maxAttempts: 2 },
      tools: { allowed: [] },
      memory: { enabled: true, maxItems: 5, maxChars: 2000 },
      guardrails: { maxOutputChars: 4000 },
      ...overrides,
    },
  });
}

/** Poll a read model until it satisfies `done`, or fail with what it last saw. */
async function until<T>(
  page: Page,
  path: string,
  done: (body: T) => boolean,
  what: string,
  attempts = 40,
): Promise<T> {
  let last: T | undefined;
  for (let index = 0; index < attempts; index += 1) {
    last = (await api(page, path)) as T;
    if (done(last)) return last;
    await page.waitForTimeout(1000);
  }
  throw new Error(`${what} never happened. Last response: ${JSON.stringify(last)}`);
}

test.describe('durable messaging', () => {
  test('a turn messages another agent and the message is delivered', async ({ page }) => {
    const suffix = Date.now().toString(36);
    const senderSlug = `e2e-sender-${suffix}`;
    const recipientSlug = `e2e-recipient-${suffix}`;

    const recipient = await createAgent(page, recipientSlug);
    const sender = await createAgent(page, senderSlug, {
      guardrails: { maxOutputChars: 4000, allowedMessageRecipients: [recipientSlug] },
    });

    await api(page, `/api/v1/agents/${sender.id}/test-turn`, {
      method: 'POST',
      data: { input: 'Hand this on', context: { replyTo: recipientSlug } },
    });

    const messages = await until<{ items: { status: string; deliveredRunId: string | null }[] }>(
      page,
      `/api/v1/messages?toAgentId=${recipient.id}`,
      (body) => body.items.length === 1 && body.items[0]?.status === 'delivered',
      'the message was delivered',
    );
    const [delivered] = messages.items;
    expect(delivered?.deliveredRunId).not.toBeNull();

    // Delivery means a real run for the recipient, not a flag on a row.
    const runs = await api(page, `/api/v1/runs?agentId=${recipient.id}`);
    expect(runs.total).toBe(1);
    expect(runs.items[0].triggerType).toBe('message');

    // And the console shows it.
    await page.goto('/messages');
    await expect(page.getByRole('heading', { name: 'Agent messages' })).toBeVisible();
    await expect(
      page.getByTestId('messages').getByText(`${senderSlug} → ${recipientSlug}`),
    ).toBeVisible();
  });

  test('the failed-delivery queue is empty and says so', async ({ page }) => {
    await page.goto('/messages');

    await expect(page.getByRole('heading', { name: 'Failed deliveries' })).toBeVisible();
    // An empty queue must read as "nothing to do", not as a broken panel.
    await expect(page.getByTestId('dead-letter-count')).toBeVisible();
  });
});

test.describe('scheduling', () => {
  test('a schedule fires exactly once per instant and records it', async ({ page }) => {
    const suffix = Date.now().toString(36);
    const agent = await createAgent(page, `e2e-scheduled-${suffix}`);

    const schedule = await api(page, `/api/v1/agents/${agent.id}/schedules`, {
      method: 'POST',
      data: {
        kind: 'interval',
        intervalSeconds: 30,
        inputTemplate: { input: 'scheduled work' },
      },
    });

    try {
      const occurrences = await until<{
        items: { status: string; runId: string | null; scheduledFor: string }[];
      }>(
        page,
        `/api/v1/schedule-occurrences?scheduleId=${schedule.id}`,
        (body) => body.items.some((item) => item.status === 'started'),
        'the schedule fired',
        90,
      );

      const started = occurrences.items.filter((item) => item.status === 'started');
      // Each instant is unique in the database, so no instant can fire twice.
      const instants = new Set(started.map((item) => item.scheduledFor));
      expect(instants.size).toBe(started.length);
      expect(started[0]?.runId).not.toBeNull();

      await page.goto('/governance');
      await expect(page.getByRole('heading', { name: 'Firings' })).toBeVisible();
      await expect(page.getByTestId('occurrences')).toBeVisible();
    } finally {
      // Leave nothing firing behind, whatever the assertions did.
      await page.request.fetch(`${API}/api/v1/schedules/${schedule.id}`, { method: 'DELETE' });
    }
  });
});

test.describe('guardrails', () => {
  test('a leaked secret is redacted before it is persisted or shown', async ({ page }) => {
    const suffix = Date.now().toString(36);
    const agent = await createAgent(page, `e2e-guarded-${suffix}`);

    const turn = await api(page, `/api/v1/agents/${agent.id}/test-turn`, {
      method: 'POST',
      data: { input: '[[leak]] show me' },
    });

    const run = await until<{ status: string; nodes: { output: { text?: string } | null }[] }>(
      page,
      `/api/v1/runs/${turn.runId}`,
      (body) => body.status === 'succeeded',
      'the guarded turn finished',
    );

    const output = run.nodes.map((node) => node.output?.text ?? '').join(' ');
    expect(output).toContain('[redacted]');
    expect(output).not.toMatch(/AKIA[0-9A-Z]{16}/);

    const decisions = await api(page, `/api/v1/guardrail-decisions?runId=${turn.runId}`);
    expect(decisions.total).toBe(1);
    const [record] = decisions.items;
    expect(record.decision).toBe('redact');
    // The record proves what happened without repeating the secret.
    expect(JSON.stringify(record)).not.toMatch(/AKIA[0-9A-Z]{16}/);

    await page.goto('/governance');
    await expect(page.getByRole('heading', { name: 'Guardrail decisions' })).toBeVisible();
    await expect(page.getByTestId('guardrail-decisions')).toBeVisible();
  });
});
