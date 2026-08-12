import type { EventRecord } from '@/lib/api/agents';

const SUMMARIES: Record<string, (payload: Record<string, unknown>) => string> = {
  'runtime.delta': (payload) => `${String(payload.text ?? '').length} characters`,
  'tool.requested': (payload) => `tool ${String(payload.tool ?? '')}`,
  'tool.result': (payload) => `tool ${String(payload.tool ?? '')} ${payload.ok ? 'ok' : 'failed'}`,
  'runtime.usage': (payload) =>
    `${String(payload.inputTokens ?? 0)} in / ${String(payload.outputTokens ?? 0)} out`,
  'edge.taken': (payload) => `${String(payload.source ?? '')} → ${String(payload.target ?? '')}`,
  'edge.skipped': (payload) =>
    `${String(payload.source ?? '')} → ${String(payload.target ?? '')} (declined)`,
  'loop.iteration': (payload) => `iteration ${String(payload.iteration ?? '')}`,
  'node.retry_scheduled': (payload) =>
    `attempt ${String(payload.attempt ?? '')} of ${String(payload.maxAttempts ?? '')} — ${String(payload.errorCode ?? '')}`,
  'node.failed': (payload) => String(payload.errorCode ?? ''),
  'run.failed': (payload) => String(payload.errorCode ?? ''),
  'memory.written': (payload) => `kind ${String(payload.kind ?? '')}`,
  'runtime.started': (payload) => `runtime ${String(payload.runtime ?? '')}`,
  'runtime.completed': (payload) => {
    const parts = [String(payload.runtime ?? '')];
    if (payload.providerVersion) parts.push(`v${String(payload.providerVersion)}`);
    if (payload.latencyMs !== undefined) parts.push(`${String(payload.latencyMs)}ms`);
    if (payload.toolCalls) parts.push(`${String(payload.toolCalls)} tool call(s)`);
    return parts.filter(Boolean).join(' · ');
  },
  'runtime.failed': (payload) =>
    `${String(payload.runtime ?? '')} — ${String(payload.code ?? '')}${
      payload.retryable ? ' (retryable)' : ''
    }`,
  // A digest rather than the artifacts: the prompt can contain memory, and the
  // timeline is not the place to re-publish it.
  'workspace.compiled': (payload) =>
    `${String(payload.totalChars ?? 0)} chars · ${String(payload.digest ?? '').slice(0, 12)}`,
  'memory.compiled': (payload) =>
    [
      `${String(payload.pinned ?? 0)} pinned`,
      `${String(payload.facts ?? 0)} facts`,
      `${String(payload.workingEntries ?? 0)} recent`,
    ].join(' · '),
  'guardrail.blocked': (payload) =>
    `${String(payload.stage ?? '')} — ${String(payload.rule ?? '')}`,
  'guardrail.redacted': (payload) =>
    `${String(payload.stage ?? '')} — ${String(payload.matchCount ?? 0)} match(es)`,
  'channel.output_recorded': (payload) =>
    `${String(payload.channel ?? '')} → ${String(payload.destination || 'unset')}`,
};

/** The durable event log, in sequence order, with no duplicates. */
export function RunTimeline({ events }: { events: EventRecord[] }) {
  if (events.length === 0) {
    return <p className="panel-note">No events yet.</p>;
  }

  return (
    <ol className="timeline-list">
      {events.map((event) => {
        const payload = (event.payload ?? {}) as Record<string, unknown>;
        const node = payload.nodeKey ? String(payload.nodeKey) : '';
        const iteration = payload.iteration;
        return (
          <li key={event.sequence} className="timeline-item" data-event={event.type}>
            <span className="timeline-seq">#{event.sequence}</span>
            <span className="timeline-type">{event.type}</span>
            <span className="timeline-detail">
              {node ? `${node}${iteration ? `#${iteration}` : ''} ` : ''}
              {SUMMARIES[event.type]?.(payload) ?? ''}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
