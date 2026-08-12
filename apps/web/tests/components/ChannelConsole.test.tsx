import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ChannelConsole } from '@/components/channels/ChannelConsole';
import { DeliveryQueue } from '@/components/channels/DeliveryQueue';
import { InboundLedger } from '@/components/channels/InboundLedger';
import type { ChannelConnection, ChannelOutput, ChannelUpdateRecord } from '@/lib/api/channels';

vi.mock('@/lib/api/channels', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api/channels')>('@/lib/api/channels');
  return {
    ...actual,
    connectChannel: vi.fn(),
    updateChannel: vi.fn(),
    registerWebhook: vi.fn(),
    unregisterWebhook: vi.fn(),
    sendTestMessage: vi.fn(),
    replayChannelOutput: vi.fn(),
  };
});

const api = await import('@/lib/api/channels');

function connection(overrides: Partial<ChannelConnection> = {}): ChannelConnection {
  return {
    id: 'conn-1',
    channel: 'telegram',
    status: 'active',
    mode: 'webhook',
    displayName: 'yuno_bot',
    externalId: '4242',
    defaultWorkflowId: null,
    defaultWorkflowSlug: '',
    defaultAgentId: null,
    allowedChatIds: [],
    webhookRegistered: false,
    webhookUrl: '',
    lastInboundAt: null,
    lastOutboundAt: null,
    lastError: null,
    createdAt: '2026-08-11T00:00:00Z',
    updatedAt: '2026-08-11T00:00:00Z',
    health: {
      healthy: true,
      detail: '@yuno_bot',
      simulated: false,
      botUsername: 'yuno_bot',
      apiVersion: '10.2',
      webhookUrl: '',
      webhookPendingUpdates: 0,
      webhookLastError: '',
    },
    pendingDeliveries: 0,
    failedDeliveries: 0,
    ...overrides,
  } as ChannelConnection;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('ChannelConsole', () => {
  it('offers to connect when nothing is connected yet', () => {
    render(<ChannelConsole connection={null} workflows={[]} agents={[]} />);

    expect(screen.getByTestId('connect-channel')).toBeInTheDocument();
  });

  it('explains where the credential comes from instead of asking for one', () => {
    // A token field would put a credential in a browser, a request log, and
    // probably a browser history.
    render(<ChannelConsole connection={null} workflows={[]} agents={[]} />);

    expect(screen.getByText(/TELEGRAM_BOT_TOKEN/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/token/i)).not.toBeInTheDocument();
  });

  it('says plainly when the channel is simulated', () => {
    render(
      <ChannelConsole
        connection={connection({
          health: {
            healthy: true,
            detail: 'simulated',
            simulated: true,
            botUsername: '',
            apiVersion: '10.2',
            webhookUrl: '',
            webhookPendingUpdates: 0,
            webhookLastError: '',
          },
        })}
        workflows={[]}
        agents={[]}
      />,
    );

    expect(screen.getByTestId('channel-health')).toHaveTextContent('no bot token configured');
  });

  it('shows the queued and failed delivery counts', () => {
    render(
      <ChannelConsole
        connection={connection({ pendingDeliveries: 3, failedDeliveries: 2 })}
        workflows={[]}
        agents={[]}
      />,
    );

    expect(screen.getByTestId('channel-pending')).toHaveTextContent('3');
    expect(screen.getByTestId('channel-failed')).toHaveTextContent('2');
  });

  it('surfaces what Telegram last complained about', () => {
    render(
      <ChannelConsole
        connection={connection({
          health: {
            healthy: true,
            detail: '@yuno_bot',
            simulated: false,
            botUsername: 'yuno_bot',
            apiVersion: '10.2',
            webhookUrl: '',
            webhookPendingUpdates: 4,
            webhookLastError: 'Wrong response from the webhook: 500',
          },
        })}
        workflows={[]}
        agents={[]}
      />,
    );

    expect(screen.getByRole('alert')).toHaveTextContent('Wrong response');
  });

  it('only offers workflows that are actually published', () => {
    // Binding an unpublished workflow produces a bot that fails on every
    // message, so it is not offered in the first place.
    render(
      <ChannelConsole
        connection={connection()}
        workflows={
          [
            { id: 'w1', name: 'Published', publishedVersionId: 'v1' },
            { id: 'w2', name: 'Draft only', publishedVersionId: null },
          ] as never
        }
        agents={[]}
      />,
    );

    expect(screen.getByRole('option', { name: 'Published' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Draft only' })).not.toBeInTheDocument();
  });

  it('explains that assigning an agent publishes a workflow for it', async () => {
    vi.mocked(api.updateChannel).mockResolvedValue(connection({ defaultAgentId: 'a1' }));
    render(
      <ChannelConsole
        connection={connection()}
        workflows={[]}
        agents={[{ id: 'a1', name: 'Researcher' }] as never}
      />,
    );

    await userEvent.selectOptions(screen.getByLabelText('What answers a message'), 'agent:a1');

    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent('single-agent workflow'),
    );
  });

  it('reports a webhook registration failure rather than claiming success', async () => {
    vi.mocked(api.registerWebhook).mockResolvedValue({
      registered: false,
      webhookUrl: '',
      detail: 'Telegram only accepts an HTTPS webhook.',
    });
    render(<ChannelConsole connection={connection()} workflows={[]} agents={[]} />);

    await userEvent.click(screen.getByRole('button', { name: 'Register webhook' }));

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('HTTPS'));
  });
});

describe('InboundLedger', () => {
  function update(overrides: Partial<ChannelUpdateRecord> = {}): ChannelUpdateRecord {
    return {
      id: 'u1',
      channel: 'telegram',
      externalUpdateId: 100,
      chatId: '555',
      sender: '@ada',
      kind: 'message',
      command: '',
      status: 'accepted',
      reason: '',
      attachments: 0,
      textChars: 24,
      runId: null,
      receivedAt: '2026-08-11T00:00:00Z',
      ...overrides,
    } as ChannelUpdateRecord;
  }

  it('explains the deduplication guarantee when the ledger is empty', () => {
    render(<InboundLedger updates={[]} />);

    expect(screen.getByText(/update id/)).toBeInTheDocument();
  });

  it('shows a refused update alongside the accepted ones', () => {
    // This is the whole reason the panel exists: "nothing arrived" and "it
    // arrived and was refused" must be distinguishable.
    render(
      <InboundLedger
        updates={[
          update(),
          update({
            id: 'u2',
            externalUpdateId: 101,
            status: 'rejected',
            reason: 'chat_not_allowed',
          }),
        ]}
      />,
    );

    expect(screen.getByTestId('inbound-ledger')).toHaveTextContent('chat_not_allowed');
    expect(screen.getAllByText('rejected')).toHaveLength(1);
  });

  it('links an accepted update to the run it started', () => {
    render(<InboundLedger updates={[update({ runId: 'run-9' })]} />);

    expect(screen.getByRole('link', { name: /View the run/ })).toHaveAttribute(
      'href',
      '/runs/run-9',
    );
  });
});

describe('DeliveryQueue', () => {
  function output(overrides: Partial<ChannelOutput> = {}): ChannelOutput {
    return {
      id: 'o1',
      channel: 'telegram',
      destination: '555',
      body: 'the answer',
      status: 'sent',
      attempt: 1,
      maxAttempts: 5,
      availableAt: null,
      sentAt: '2026-08-11T00:00:00Z',
      errorMessage: null,
      externalMessageId: 'm-1',
      segments: 1,
      simulated: false,
      runId: null,
      createdAt: '2026-08-11T00:00:00Z',
      ...overrides,
    } as ChannelOutput;
  }

  it('explains durability when the queue is empty', () => {
    render(<DeliveryQueue outputs={[]} />);

    expect(screen.getByText(/before it is transmitted/)).toBeInTheDocument();
  });

  it('shows how many attempts a struggling message has left', () => {
    // "Failed" and "failed four times and is about to give up" are different
    // situations.
    render(<DeliveryQueue outputs={[output({ status: 'retry_wait', attempt: 4 })]} />);

    expect(screen.getByTestId('delivery-queue')).toHaveTextContent('attempt 4/5');
  });

  it('marks a simulated send so it cannot be mistaken for a real one', () => {
    render(<DeliveryQueue outputs={[output({ simulated: true })]} />);

    expect(screen.getByTestId('delivery-queue')).toHaveTextContent('simulated');
  });

  it('offers replay only for a message that gave up', () => {
    render(
      <DeliveryQueue
        outputs={[
          output({ id: 'sent', status: 'sent' }),
          output({ id: 'dead', status: 'dead_letter' }),
        ]}
      />,
    );

    expect(screen.getAllByRole('button', { name: 'Replay' })).toHaveLength(1);
  });

  it('reports an already-replayed message instead of sending it twice', async () => {
    vi.mocked(api.replayChannelOutput).mockResolvedValue({ outputId: 'o1', replayed: false });
    render(<DeliveryQueue outputs={[output({ status: 'dead_letter' })]} />);

    await userEvent.click(screen.getByRole('button', { name: 'Replay' }));

    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent('nothing was sent twice'),
    );
  });
});
