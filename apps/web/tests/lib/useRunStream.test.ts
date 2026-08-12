import { describe, expect, it } from 'vitest';

import type { EventRecord } from '@/lib/api/agents';
import { runStreamReducer } from '@/lib/hooks/useRunStream';

function event(sequence: number, type: string, payload: Record<string, unknown> = {}): EventRecord {
  return {
    sequence,
    id: `id-${sequence}`,
    type,
    runId: 'run-1',
    runNodeId: 'node-1',
    agentId: 'agent-1',
    payload,
    correlationId: 'corr-1',
    occurredAt: '2026-01-01T00:00:00Z',
  } as EventRecord;
}

const EMPTY = {
  events: [],
  lastSequence: 0,
  connection: 'idle' as const,
  streamedText: '',
  terminalEvent: null,
};

describe('runStreamReducer', () => {
  it('appends events in arrival order', () => {
    const first = runStreamReducer(EMPTY, { kind: 'event', event: event(1, 'run.created') });
    const second = runStreamReducer(first, { kind: 'event', event: event(2, 'node.started') });

    expect(second.events.map((item) => item.sequence)).toEqual([1, 2]);
    expect(second.lastSequence).toBe(2);
  });

  it('drops replayed events after a reconnect', () => {
    /** The exact duplicate-suppression the SSE contract depends on. */
    const state = [1, 2, 3].reduce(
      (accumulator, sequence) =>
        runStreamReducer(accumulator, { kind: 'event', event: event(sequence, 'runtime.delta') }),
      EMPTY as ReturnType<typeof runStreamReducer>,
    );

    const replayed = runStreamReducer(state, {
      kind: 'event',
      event: event(2, 'runtime.delta'),
    });

    expect(replayed).toBe(state);
    expect(replayed.events).toHaveLength(3);
  });

  it('assembles streamed text from coalesced deltas', () => {
    const first = runStreamReducer(EMPTY, {
      kind: 'event',
      event: event(1, 'runtime.delta', { text: 'Durable ' }),
    });
    const second = runStreamReducer(first, {
      kind: 'event',
      event: event(2, 'runtime.delta', { text: 'queues.' }),
    });

    expect(second.streamedText).toBe('Durable queues.');
  });

  it('ignores a delta whose payload has no text', () => {
    const state = runStreamReducer(EMPTY, {
      kind: 'event',
      event: event(1, 'runtime.delta', {}),
    });

    expect(state.streamedText).toBe('');
  });

  it('records the terminal event', () => {
    const state = runStreamReducer(EMPTY, {
      kind: 'event',
      event: event(9, 'run.succeeded'),
    });

    expect(state.terminalEvent?.type).toBe('run.succeeded');
  });

  it.each(['run.failed', 'run.cancelled', 'run.timed_out'])('treats %s as terminal too', (type) => {
    const state = runStreamReducer(EMPTY, { kind: 'event', event: event(9, type) });

    expect(state.terminalEvent?.type).toBe(type);
  });

  it('does not treat a node event as terminal for the run', () => {
    const state = runStreamReducer(EMPTY, {
      kind: 'event',
      event: event(4, 'node.succeeded'),
    });

    expect(state.terminalEvent).toBeNull();
  });

  it('tracks the connection state independently of events', () => {
    const state = runStreamReducer(EMPTY, { kind: 'connection', state: 'reconnecting' });

    expect(state.connection).toBe('reconnecting');
    expect(state.events).toHaveLength(0);
  });

  it('reset clears everything for a new run', () => {
    const populated = runStreamReducer(EMPTY, {
      kind: 'event',
      event: event(1, 'run.created'),
    });

    expect(runStreamReducer(populated, { kind: 'reset' })).toEqual(EMPTY);
  });
});
