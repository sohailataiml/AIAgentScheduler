import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { RuntimePanel, readRuntimeFacts } from '@/components/runs/RuntimePanel';
import type { EventRecord } from '@/lib/api/agents';

let sequence = 0;

function event(type: string, payload: Record<string, unknown> = {}): EventRecord {
  sequence += 1;
  return {
    id: `event-${sequence}`,
    sequence,
    type,
    payload,
    occurredAt: '2026-01-01T00:00:00Z',
  } as EventRecord;
}

const DIGEST = 'a'.repeat(64);

function openclawRun(): EventRecord[] {
  return [
    event('runtime.started', { runtime: 'openclaw' }),
    event('workspace.compiled', { digest: DIGEST, totalChars: 1228 }),
    event('memory.compiled', { pinned: 1, summaries: 1, facts: 2, workingEntries: 4 }),
    event('runtime.completed', {
      runtime: 'openclaw',
      providerVersion: '2026.6.34',
      latencyMs: 412,
    }),
  ];
}

describe('readRuntimeFacts', () => {
  it('folds the event log into what actually ran', () => {
    const facts = readRuntimeFacts(openclawRun());

    expect(facts.runtime).toBe('openclaw');
    expect(facts.providerVersion).toBe('2026.6.34');
    expect(facts.latencyMs).toBe(412);
    expect(facts.workspaceDigest).toBe(DIGEST);
  });

  it('pairs a tool request with its result', () => {
    const facts = readRuntimeFacts([
      event('tool.requested', { callId: 'c1', tool: 'calculator' }),
      event('tool.result', { callId: 'c1', tool: 'calculator', ok: true }),
    ]);

    expect(facts.toolCalls).toEqual([{ name: 'calculator', ok: true, error: '' }]);
  });

  it('shows a tool that was requested but has not answered as in flight', () => {
    // A missing result means the turn is still running, not that nothing happened.
    const facts = readRuntimeFacts([
      event('tool.requested', { callId: 'c1', tool: 'memory_search' }),
    ]);

    expect(facts.toolCalls).toEqual([{ name: 'memory_search', ok: null, error: '' }]);
  });

  it('keeps the error from a failed tool', () => {
    const facts = readRuntimeFacts([
      event('tool.requested', { callId: 'c1', tool: 'calculator' }),
      event('tool.result', { callId: 'c1', tool: 'calculator', ok: false, error: 'nope' }),
    ]);

    expect(facts.toolCalls[0]).toMatchObject({ ok: false, error: 'nope' });
  });

  it('records a runtime failure and whether it may be retried', () => {
    const facts = readRuntimeFacts([
      event('runtime.failed', {
        runtime: 'openclaw',
        code: 'runtime_unavailable',
        retryable: true,
      }),
    ]);

    expect(facts.failure).toEqual({ code: 'runtime_unavailable', retryable: true });
  });
});

describe('RuntimePanel', () => {
  it('names the runtime that executed the turn', () => {
    render(<RuntimePanel events={openclawRun()} />);

    expect(screen.getByTestId('runtime-name')).toHaveTextContent('openclaw');
  });

  it('reads identically for the fake runtime', () => {
    // Interchangeability is the point: only the name should differ.
    render(
      <RuntimePanel
        events={[
          event('runtime.started', { runtime: 'fake' }),
          event('runtime.completed', { runtime: 'fake', providerVersion: '1.0.0', latencyMs: 3 }),
        ]}
      />,
    );

    expect(screen.getByTestId('runtime-name')).toHaveTextContent('fake');
    expect(screen.getByText('3 ms')).toBeInTheDocument();
  });

  it('shows a truncated workspace digest rather than the prompt itself', () => {
    // The compiled prompt can contain memory; the run page is not the place to
    // republish it.
    render(<RuntimePanel events={openclawRun()} />);

    const digest = screen.getByTestId('workspace-digest');
    expect(digest).toHaveTextContent('aaaaaaaaaaaa');
    expect(digest.textContent).not.toContain(DIGEST);
  });

  it('summarises what memory was compiled in', () => {
    render(<RuntimePanel events={openclawRun()} />);

    expect(screen.getByText(/1 pinned · 1 summary · 2 facts · 4 recent/)).toBeInTheDocument();
  });

  it('lists tool calls with their outcome', () => {
    render(
      <RuntimePanel
        events={[
          event('runtime.started', { runtime: 'openclaw' }),
          event('tool.requested', { callId: 'c1', tool: 'calculator' }),
          event('tool.result', { callId: 'c1', tool: 'calculator', ok: true }),
        ]}
      />,
    );

    expect(screen.getByTestId('tool-timeline')).toHaveTextContent('calculator');
    expect(screen.getByText('succeeded')).toBeInTheDocument();
  });

  it('says plainly when no tools were used', () => {
    render(<RuntimePanel events={openclawRun()} />);

    expect(screen.getByText('No tools were called during this run.')).toBeInTheDocument();
  });

  it('explains an empty panel instead of rendering a blank box', () => {
    render(<RuntimePanel events={[]} />);

    expect(screen.getByText(/do not reach a runtime at all/)).toBeInTheDocument();
  });

  it('raises a runtime failure as an alert', () => {
    render(
      <RuntimePanel
        events={[
          event('runtime.started', { runtime: 'openclaw' }),
          event('runtime.failed', {
            runtime: 'openclaw',
            code: 'runtime_unavailable',
            retryable: true,
          }),
        ]}
      />,
    );

    expect(screen.getByRole('alert')).toHaveTextContent('runtime_unavailable');
    expect(screen.getByRole('alert')).toHaveTextContent('may retry');
  });
});
