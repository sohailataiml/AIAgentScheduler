'use client';

import type { EventRecord } from '@/lib/api/agents';
import { buildStory } from '@/lib/runs/story';

const KIND_LABEL: Record<string, string> = {
  ingress: 'in',
  run: 'run',
  node: 'node',
  runtime: 'runtime',
  tool: 'tool',
  memory: 'memory',
  message: 'message',
  guardrail: 'policy',
  egress: 'out',
};

/**
 * The narrated reading of a run, shown in demo mode.
 *
 * Every beat carries the sequence number of the event it came from, so nothing
 * here is unverifiable: the full timeline is directly below, and the two can be
 * lined up. Demo mode summarises the log - it does not replace it.
 */
export function RunStory({ events }: { events: EventRecord[] }) {
  const beats = buildStory(events);

  return (
    <section className="panel" aria-labelledby="story-heading">
      <div className="panel-head">
        <h2 id="story-heading">What happened</h2>
        <span className="field-hint">
          {beats.length} of {events.length} events · the rest are in the timeline below
        </span>
      </div>

      {beats.length === 0 ? (
        <p className="panel-note">
          Nothing to narrate yet. Beats appear as the run produces durable events.
        </p>
      ) : (
        <ol className="story" data-testid="run-story">
          {beats.map((beat) => (
            <li key={beat.sequence} className="story-beat" data-kind={beat.kind}>
              <span className="tag" data-tone={beat.tone}>
                {KIND_LABEL[beat.kind] ?? beat.kind}
              </span>
              <div className="story-body">
                <p className="story-title">{beat.title}</p>
                <p className="story-detail">{beat.detail}</p>
              </div>
              <span className="story-seq mono">#{beat.sequence}</span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
