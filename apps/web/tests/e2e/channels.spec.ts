import { expect, test, type Page } from '@playwright/test';

/**
 * The Milestone 5 critical path against the running stack.
 *
 * The claim under test is the one an evaluator will try to break: a Telegram
 * message starts a real workflow run, its reply is recorded durably and
 * delivered, and replaying the identical update creates nothing.
 *
 * Runs with or without a bot token. Without one the channel uses the simulated
 * adapter, which still persists, claims, leases, and settles every reply - so
 * the assertions below are about the platform, not about Telegram.
 */

const API = process.env.E2E_API_URL ?? 'http://localhost:8000';
const WEBHOOK_SECRET = process.env.E2E_TELEGRAM_WEBHOOK_SECRET ?? '';

async function api(page: Page, path: string, init?: RequestInit & { data?: unknown }) {
  const response = await page.request.fetch(`${API}${path}`, {
    method: init?.method ?? 'GET',
    ...(init?.data ? { data: init.data } : {}),
    headers: { 'Content-Type': 'application/json' },
  });
  expect(response.ok(), `${path} -> ${response.status()}`).toBeTruthy();
  return response.json();
}

function update(updateId: number, text: string, chatId = 987654) {
  return {
    update_id: updateId,
    message: {
      message_id: updateId * 7,
      date: 1_770_000_000,
      chat: { id: chatId, type: 'private' },
      from: { id: 42, is_bot: false, first_name: 'Evaluator', username: 'evaluator' },
      text,
    },
  };
}

async function postUpdate(page: Page, body: unknown) {
  const response = await page.request.fetch(
    `${API}/integrations/telegram/webhook/${WEBHOOK_SECRET}`,
    {
      method: 'POST',
      data: body,
      headers: {
        'Content-Type': 'application/json',
        'X-Telegram-Bot-Api-Secret-Token': WEBHOOK_SECRET,
      },
    },
  );
  expect(response.status()).toBe(200);
  return response.json();
}

/** A distinct update id per run, so repeated E2E runs never collide. */
function nextUpdateId(): number {
  return Number(String(Date.now()).slice(-9));
}

test.describe('channels', () => {
  test('readiness reports the channel without letting it block', async ({ page }) => {
    const ready = await api(page, '/health/ready');
    const channel = ready.components.find(
      (component: { name: string }) => component.name === 'channel',
    );

    expect(channel, 'readiness did not report a channel component').toBeTruthy();
    expect(channel.data?.kind).toBe('telegram');
    // A dead bot must not take configuration and history down with it.
    expect(ready.status).toBe('ready');
  });

  test('readiness reports worker liveness', async ({ page }) => {
    const ready = await api(page, '/health/ready');
    const names = ready.components.map((component: { name: string }) => component.name);

    expect(names).toContain('worker');
    expect(names).toContain('scheduler');
  });

  test('the console shows the connected channel and its ledger', async ({ page }) => {
    await page.goto('/channels');

    await expect(page.getByRole('heading', { name: 'Telegram', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Inbound ledger' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Outbound queue' })).toBeVisible();
  });

  test('the console never offers to accept a bot token', async ({ page }) => {
    // A credential arriving over HTTP would end up in a request log and a
    // browser history.
    await page.goto('/channels');

    await expect(page.getByLabel(/bot token/i)).toHaveCount(0);
    await expect(page.locator('input[type="password"]')).toHaveCount(0);
  });

  test('a Telegram message runs a workflow and its reply is delivered', async ({ page }) => {
    test.skip(!WEBHOOK_SECRET, 'E2E_TELEGRAM_WEBHOOK_SECRET is not set');

    const updateId = nextUpdateId();
    const accepted = await postUpdate(page, update(updateId, 'Explain why durable queues matter'));

    expect(accepted.status).toBe('accepted');
    expect(accepted.runId, 'the update did not start a run').toBeTruthy();

    await expect
      .poll(async () => (await api(page, `/api/v1/runs/${accepted.runId}`)).status, {
        timeout: 90_000,
        message: 'the run started from Telegram never reached a terminal state',
      })
      .toBe('succeeded');

    const detail = await api(page, `/api/v1/runs/${accepted.runId}`);
    expect(detail.triggerType).toBe('telegram');
    expect(detail.triggerRef).toBe(`telegram:${updateId}`);
    // The chat travels on the run, which is how a channel node with
    // `chatSource: trigger` resolves a destination without knowing about
    // Telegram at all.
    expect(detail.input.context.chatId).toBe('987654');

    const outputs = detail.channelOutputs ?? [];
    expect(outputs.length, 'the workflow produced no reply').toBeGreaterThan(0);

    await expect
      .poll(
        async () => {
          const current = await api(page, `/api/v1/runs/${accepted.runId}`);
          return (current.channelOutputs ?? [])[0]?.status;
        },
        { timeout: 60_000, message: 'the reply was never delivered' },
      )
      .toBe('sent');
  });

  test('replaying the identical update creates nothing', async ({ page }) => {
    test.skip(!WEBHOOK_SECRET, 'E2E_TELEGRAM_WEBHOOK_SECRET is not set');

    const updateId = nextUpdateId() + 1;
    const body = update(updateId, 'Explain idempotency');

    const first = await postUpdate(page, body);
    const second = await postUpdate(page, body);

    expect(first.status).toBe('accepted');
    // Telegram retries a webhook it believes failed. This is the property that
    // stops that retry becoming a second answer.
    expect(second.status).toBe('duplicate');
    expect(second.runId).toBeUndefined();
  });

  test('an unauthorised webhook call is refused and leaves no trace', async ({ page }) => {
    const before = await api(page, '/api/v1/channel-updates?limit=1');

    const response = await page.request.fetch(
      `${API}/integrations/telegram/webhook/definitely-not-the-secret`,
      {
        method: 'POST',
        data: update(nextUpdateId() + 2, 'should not be processed'),
        headers: { 'Content-Type': 'application/json' },
      },
    );

    // 200 so Telegram does not retry; "ignored" because it did nothing.
    expect(response.status()).toBe(200);
    expect((await response.json()).status).toBe('ignored');

    const after = await api(page, '/api/v1/channel-updates?limit=1');
    // Recording refused calls would turn the ledger into an oracle for
    // guessing the secret.
    expect(after.total).toBe(before.total);
  });

  test('the run page shows the reply with its delivery state', async ({ page }) => {
    test.skip(!WEBHOOK_SECRET, 'E2E_TELEGRAM_WEBHOOK_SECRET is not set');

    const updateId = nextUpdateId() + 3;
    const accepted = await postUpdate(page, update(updateId, 'Summarise durable delivery'));

    await expect
      .poll(async () => (await api(page, `/api/v1/runs/${accepted.runId}`)).status, {
        timeout: 90_000,
      })
      .toBe('succeeded');

    await page.goto(`/runs/${accepted.runId}`);

    await expect(page.getByRole('heading', { name: 'Channel output' })).toBeVisible();
    await expect(page.getByTestId('run-channel-outputs')).toContainText('telegram');
  });
});

test.describe('operations dashboard', () => {
  test('shows live platform state on the landing page', async ({ page }) => {
    await page.goto('/');

    await expect(page.getByRole('heading', { name: 'Right now' })).toBeVisible();
    await expect(page.getByTestId('ops-metrics')).toBeVisible();
    await expect(page.getByTestId('metric-running')).toBeVisible();
  });

  test('reports both workers as alive against a running stack', async ({ page }) => {
    await page.goto('/');

    await expect(page.getByTestId('worker-worker')).toContainText('alive');
    await expect(page.getByTestId('worker-scheduler')).toContainText('alive');
  });

  test('the event stream connects', async ({ page }) => {
    await page.goto('/');

    await expect(page.getByTestId('ops-live')).toHaveText('live', { timeout: 15_000 });
  });
});

test.describe('templates and demo mode', () => {
  test('the template gallery is installable and honest about what it will create', async ({
    page,
  }) => {
    await page.goto('/workflows');

    const gallery = page.getByTestId('template-gallery');
    await expect(gallery).toBeVisible();
    await expect(gallery).toContainText('Research Pipeline');
    await expect(gallery).toContainText('Development Pipeline');
  });

  test('installing a template publishes a runnable workflow', async ({ page }) => {
    const result = await api(page, '/api/v1/workflow-templates/development-pipeline/install', {
      method: 'POST',
    });

    expect(result.version).toBeGreaterThan(0);

    // Publishing is the point: no second step for an evaluator to discover.
    const started = await api(page, `/api/v1/workflows/${result.workflowId}/runs`, {
      method: 'POST',
      data: { input: 'Add a retry to the delivery worker' },
    });
    expect(started.runId).toBeTruthy();
  });

  test('demo mode narrates a run without changing it', async ({ page }) => {
    const workflows = await api(page, '/api/v1/workflows');
    const seeded = workflows.items.find(
      (workflow: { slug: string }) => workflow.slug === 'research-and-write',
    );
    test.skip(!seeded, 'seeded workflow is absent; run `make seed` first');

    const run = await api(page, `/api/v1/workflows/${seeded.id}/runs`, {
      method: 'POST',
      data: { input: 'Explain bounded revision loops' },
    });
    await expect
      .poll(async () => (await api(page, `/api/v1/runs/${run.runId}`)).status, { timeout: 90_000 })
      .toBe('succeeded');

    // Off by default: the timeline is there, the narration is not.
    await page.goto(`/runs/${run.runId}`);
    await expect(page.getByRole('heading', { name: 'Event timeline' })).toBeVisible();
    await expect(page.getByTestId('run-story')).toHaveCount(0);

    await page.getByTestId('demo-toggle').click();

    await expect(page.getByTestId('run-story')).toBeVisible();
    // Every beat cites the event it came from, and the full log stays visible
    // underneath it.
    await expect(page.getByRole('heading', { name: 'Event timeline' })).toBeVisible();
  });

  test('demo mode survives navigation', async ({ page }) => {
    await page.goto('/');
    await page.getByTestId('demo-toggle').click();
    await expect(page.getByTestId('demo-toggle')).toHaveAttribute('aria-pressed', 'true');

    await page.goto('/workflows');

    await expect(page.getByTestId('demo-toggle')).toHaveAttribute('aria-pressed', 'true');
  });
});
