import { describe, expect, it } from 'vitest';

import type { EventRecord } from '@/lib/api/agents';
import { buildStory, toBeat } from '@/lib/runs/story';

let sequence = 0;

function event(type: string, payload: Record<string, unknown> = {}): EventRecord {
  sequence += 1;
  return {
    id: `event-${sequence}`,
    sequence,
    type,
    payload,
    occurredAt: '2026-08-11T00:00:00Z',
  } as EventRecord;
}

describe('toBeat', () => {
  it('hides the bookkeeping events', () => {
    // Token deltas and edge resolution are real and durable, but narrating
    // every one of them buries the events that matter.
    expect(toBeat(event('runtime.delta', { text: 'hel' }))).toBeNull();
    expect(toBeat(event('edge.taken', { edgeId: 'e1' }))).toBeNull();
    expect(toBeat(event('node.queued', { nodeKey: 'writer' }))).toBeNull();
  });

  it('narrates an inbound channel message', () => {
    const beat = toBeat(
      event('channel.message_received', { sender: '@ada', chatId: '555', inputChars: 12 }),
    );

    expect(beat?.kind).toBe('ingress');
    expect(beat?.detail).toContain('@ada');
    expect(beat?.detail).toContain('555');
  });

  it('says a duplicate produced nothing', () => {
    const beat = toBeat(event('channel.message_duplicate', { updateId: 42 }));

    expect(beat?.title).toBe('Duplicate ignored');
    expect(beat?.detail).toContain('nothing ran twice');
  });

  it('distinguishes a refused tool call from a successful one', () => {
    const ok = toBeat(event('tool.result', { tool: 'calculator', ok: true }));
    const refused = toBeat(event('tool.result', { tool: 'calculator', ok: false, error: 'nope' }));

    expect(ok?.tone).toBe('ok');
    expect(refused?.tone).toBe('warn');
    expect(refused?.detail).toBe('nope');
  });

  it('marks a guardrail block as an error and a redaction as a warning', () => {
    expect(toBeat(event('guardrail.blocked', { stage: 'egress', rule: 'x' }))?.tone).toBe('error');
    expect(toBeat(event('guardrail.redacted', { stage: 'egress', rule: 'x' }))?.tone).toBe('warn');
  });

  it('will not call a simulated reply a sent one', () => {
    // The whole credibility of the demo rests on this distinction.
    const simulated = toBeat(event('channel.output_sent', { simulated: true, destination: '1' }));
    const real = toBeat(
      event('channel.output_sent', { simulated: false, destination: '1', attempt: 1 }),
    );

    expect(simulated?.title).toBe('Reply simulated');
    expect(simulated?.detail).toContain('recorded rather than transmitted');
    expect(real?.title).toBe('Reply sent');
  });

  it('explains that a revision loop is bounded', () => {
    const beat = toBeat(event('loop.iteration', { iteration: 2, maxIterations: 3 }));

    expect(beat?.detail).toContain('bounded');
  });

  it('points a dead-lettered reply at where it can be replayed', () => {
    const beat = toBeat(event('channel.output_dead_lettered', { reason: 'blocked', attempts: 5 }));

    expect(beat?.tone).toBe('error');
    expect(beat?.detail).toContain('Channels console');
  });
});

describe('buildStory', () => {
  it('keeps the beats in sequence order', () => {
    const events = [
      event('run.created', { workflowSlug: 'research' }),
      event('runtime.delta', { text: 'x' }),
      event('tool.requested', { tool: 'calculator' }),
      event('run.succeeded'),
    ];

    const story = buildStory([...events].reverse());

    expect(story.map((beat) => beat.title)).toEqual([
      'Run created',
      'Tool requested: calculator',
      'Run finished',
    ]);
    expect(story.map((beat) => beat.sequence)).toEqual(
      [...story].map((beat) => beat.sequence).sort((a, b) => a - b),
    );
  });

  it('every beat cites the event it came from', () => {
    // Nothing in the narration should be unverifiable against the full
    // timeline shown underneath it.
    const events = [event('run.created', {}), event('run.succeeded', {})];

    const story = buildStory(events);

    for (const beat of story) {
      expect(events.some((candidate) => candidate.sequence === beat.sequence)).toBe(true);
    }
  });

  it('is empty rather than throwing on an empty log', () => {
    expect(buildStory([])).toEqual([]);
  });
});
