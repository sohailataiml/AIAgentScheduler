import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { NodePalette } from '@/components/workflows/NodePalette';
import { RunTimeline } from '@/components/runs/RunTimeline';
import type { EventRecord } from '@/lib/api/agents';

describe('NodePalette', () => {
  it('offers every node type the engine can execute', () => {
    render(<NodePalette onAdd={vi.fn()} present={new Set()} />);

    for (const label of ['Trigger', 'Agent', 'Router', 'Merge', 'Channel reply', 'End']) {
      expect(screen.getByRole('button', { name: new RegExp(label, 'i') })).toBeInTheDocument();
    }
  });

  it('adds the node type that was clicked', async () => {
    const onAdd = vi.fn();
    render(<NodePalette onAdd={onAdd} present={new Set()} />);

    await userEvent.click(screen.getByRole('button', { name: /Router/i }));

    expect(onAdd).toHaveBeenCalledWith('router');
  });

  it('disables a second trigger, since a workflow may only have one', () => {
    render(<NodePalette onAdd={vi.fn()} present={new Set(['trigger'])} />);

    expect(screen.getByRole('button', { name: /Trigger/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Agent/i })).toBeEnabled();
  });
});

function event(sequence: number, type: string, payload: Record<string, unknown> = {}): EventRecord {
  return {
    sequence,
    id: `id-${sequence}`,
    type,
    runId: 'run-1',
    runNodeId: null,
    agentId: null,
    payload,
    correlationId: 'corr',
    occurredAt: '2026-01-01T00:00:00Z',
  } as EventRecord;
}

describe('RunTimeline', () => {
  it('renders events in sequence order with their node', () => {
    render(
      <RunTimeline
        events={[
          event(1, 'run.created'),
          event(2, 'node.started', { nodeKey: 'writer', iteration: 1 }),
          event(3, 'edge.taken', { source: 'writer', target: 'done' }),
        ]}
      />,
    );

    const items = screen.getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[1]).toHaveTextContent('node.started');
    expect(items[1]).toHaveTextContent('writer#1');
    expect(items[2]).toHaveTextContent('writer → done');
  });

  it('explains a scheduled retry', () => {
    render(
      <RunTimeline
        events={[
          event(1, 'node.retry_scheduled', {
            attempt: 1,
            maxAttempts: 3,
            errorCode: 'runtime_unavailable',
          }),
        ]}
      />,
    );

    expect(screen.getByText(/attempt 1 of 3 — runtime_unavailable/)).toBeInTheDocument();
  });

  it('says so when nothing has happened yet', () => {
    render(<RunTimeline events={[]} />);

    expect(screen.getByText(/no events yet/i)).toBeInTheDocument();
  });
});
