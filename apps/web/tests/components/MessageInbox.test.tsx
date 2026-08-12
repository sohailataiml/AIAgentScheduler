import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { MessageInbox } from '@/components/messaging/MessageInbox';
import type { Message } from '@/lib/api/messaging';

const AGENT_NAMES = { 'agent-1': 'researcher', 'agent-2': 'editor' };

function message(overrides: Partial<Message> = {}): Message {
  return {
    id: 'message-1',
    fromAgentId: 'agent-1',
    toAgentId: 'agent-2',
    messageType: 'task',
    subject: 'Result from researcher',
    payload: { text: 'here it is' },
    status: 'pending',
    dedupeKey: 'exec:abc:editor:0',
    correlationId: 'corr-1',
    deliveryAttempts: 0,
    createdAt: '2026-01-01T00:00:00Z',
    delivery: {
      status: 'pending',
      attempt: 0,
      maxAttempts: 5,
      availableAt: '2026-01-01T00:00:00Z',
    },
    ...overrides,
  } as Message;
}

describe('MessageInbox', () => {
  it('explains the empty state rather than showing a blank panel', () => {
    render(<MessageInbox messages={[]} agentNames={AGENT_NAMES} />);

    expect(screen.getByText(/No agent-to-agent messages yet/)).toBeInTheDocument();
  });

  it('names both ends of the message by slug rather than by id', () => {
    render(<MessageInbox messages={[message()]} agentNames={AGENT_NAMES} />);

    expect(screen.getByText('researcher → editor')).toBeInTheDocument();
  });

  it('shows the delivery attempt so a struggling message is visible before it dies', () => {
    render(
      <MessageInbox
        messages={[
          message({
            delivery: {
              status: 'retry_wait',
              attempt: 3,
              maxAttempts: 5,
              availableAt: '2026-01-01T00:01:00Z',
            },
            lastError: 'The recipient agent is disabled, not active.',
          }),
        ]}
        agentNames={AGENT_NAMES}
      />,
    );

    expect(screen.getByText(/attempt 3\/5/)).toBeInTheDocument();
    expect(screen.getByText(/recipient agent is disabled/)).toBeInTheDocument();
  });

  it('labels a dead-lettered message by text, not only colour', () => {
    render(
      <MessageInbox messages={[message({ status: 'dead_letter' })]} agentNames={AGENT_NAMES} />,
    );

    expect(screen.getByText('dead letter')).toBeInTheDocument();
  });

  it('falls back to a readable label when an agent has been deleted', () => {
    render(<MessageInbox messages={[message()]} agentNames={{}} />);

    expect(screen.getByText('unknown → unknown')).toBeInTheDocument();
  });
});
