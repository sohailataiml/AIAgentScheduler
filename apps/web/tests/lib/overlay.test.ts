import { describe, expect, it } from 'vitest';

import type { RunDetail } from '@/lib/api/runs';
import { buildOverlay, latestExecution, redact, strongerStatus } from '@/lib/workflow/overlay';

function node(nodeKey: string, iteration: number, status: string, attempt = 1) {
  return {
    id: `${nodeKey}-${iteration}`,
    runId: 'run-1',
    agentId: null,
    nodeKey,
    nodeType: 'agent',
    iteration,
    status,
    input: {},
    output: {},
    attempt,
    maxAttempts: 3,
    inputTokens: 0,
    outputTokens: 0,
  };
}

function run(overrides: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 'run-1',
    status: 'succeeded',
    nodes: [],
    edges: [],
    loops: [],
    channelOutputs: [],
    definition: {
      schemaVersion: 1,
      nodes: [
        { id: 'start', type: 'trigger', label: '', position: { x: 0, y: 0 }, config: {} },
        { id: 'writer', type: 'agent', label: '', position: { x: 0, y: 0 }, config: {} },
        { id: 'skipped', type: 'agent', label: '', position: { x: 0, y: 0 }, config: {} },
      ],
      edges: [
        { id: 'e1', source: 'start', target: 'writer', label: '', condition: { type: 'always' } },
        { id: 'e2', source: 'start', target: 'skipped', label: '', condition: { type: 'always' } },
      ],
      limits: { maxNodeExecutions: 20, maxRunSeconds: 300 },
    },
    ...overrides,
  } as RunDetail;
}

describe('buildOverlay', () => {
  it('marks definition nodes that never ran as not reached', () => {
    const overlay = buildOverlay(run({ nodes: [node('start', 0, 'succeeded')] as never }));

    expect(overlay.nodes.start?.status).toBe('succeeded');
    expect(overlay.nodes.writer?.status).toBe('not_reached');
    expect(overlay.nodes.writer?.executions).toHaveLength(0);
  });

  it('counts iterations when a node ran more than once', () => {
    const overlay = buildOverlay(
      run({
        nodes: [node('writer', 0, 'succeeded'), node('writer', 1, 'succeeded')] as never,
      }),
    );

    expect(overlay.nodes.writer?.iterations).toBe(2);
  });

  it('shows the most serious outcome across iterations', () => {
    const overlay = buildOverlay(
      run({ nodes: [node('writer', 0, 'succeeded'), node('writer', 1, 'failed')] as never }),
    );

    expect(overlay.nodes.writer?.status).toBe('failed');
  });

  it('keeps the highest attempt count for a retried node', () => {
    const overlay = buildOverlay(run({ nodes: [node('writer', 0, 'succeeded', 3)] as never }));

    expect(overlay.nodes.writer?.attempts).toBe(3);
  });

  it('marks a declined edge as skipped and an untraversed edge as unresolved', () => {
    const overlay = buildOverlay(
      run({
        edges: [
          {
            edgeId: 'e2',
            sourceKey: 'start',
            targetKey: 'skipped',
            sourceIteration: 0,
            targetIteration: 0,
            resolution: 'skipped',
          },
        ] as never,
      }),
    );

    expect(overlay.edges.e2?.resolution).toBe('skipped');
    expect(overlay.edges.e1?.resolution).toBe('unresolved');
  });

  it('a single taken traversal wins over an earlier skip', () => {
    /** The loop exit edge is declined on lap one and taken on lap two. */
    const overlay = buildOverlay(
      run({
        edges: [
          {
            edgeId: 'e1',
            sourceKey: 'start',
            targetKey: 'writer',
            sourceIteration: 0,
            targetIteration: 0,
            resolution: 'skipped',
          },
          {
            edgeId: 'e1',
            sourceKey: 'start',
            targetKey: 'writer',
            sourceIteration: 1,
            targetIteration: 0,
            resolution: 'taken',
          },
        ] as never,
      }),
    );

    expect(overlay.edges.e1?.resolution).toBe('taken');
    expect(overlay.edges.e1?.traversals).toBe(2);
  });
});

describe('strongerStatus', () => {
  it.each([
    ['succeeded', 'failed', 'failed'],
    ['succeeded', 'running', 'running'],
    ['failed', 'succeeded', 'failed'],
    ['not_reached', 'skipped', 'skipped'],
  ])('%s vs %s is %s', (a, b, expected) => {
    expect(strongerStatus(a as never, b as never)).toBe(expected);
  });
});

describe('latestExecution', () => {
  it('returns the highest iteration', () => {
    const overlay = buildOverlay(
      run({
        nodes: [node('writer', 0, 'succeeded'), node('writer', 1, 'succeeded')] as never,
      }),
    );

    expect(latestExecution(overlay.nodes.writer!)?.iteration).toBe(1);
  });

  it('returns null when a node never ran', () => {
    const overlay = buildOverlay(run());

    expect(latestExecution(overlay.nodes.writer!)).toBeNull();
  });
});

describe('redact', () => {
  it('hides secret-shaped keys anywhere in a payload', () => {
    const scrubbed = redact({
      text: 'fine',
      nested: { apiKey: 'sk-live-123', authorization: 'Bearer abc', keep: 'visible' },
      list: [{ password: 'hunter2' }],
    }) as Record<string, never>;

    expect(JSON.stringify(scrubbed)).not.toContain('sk-live-123');
    expect(JSON.stringify(scrubbed)).not.toContain('hunter2');
    expect(JSON.stringify(scrubbed)).toContain('visible');
  });

  it('leaves ordinary values untouched', () => {
    expect(redact({ text: 'hello', count: 3 })).toEqual({ text: 'hello', count: 3 });
  });

  it('does not blow up on deeply nested data', () => {
    let deep: Record<string, unknown> = { value: 1 };
    for (let index = 0; index < 20; index += 1) {
      deep = { nested: deep };
    }

    expect(() => redact(deep)).not.toThrow();
  });
});
