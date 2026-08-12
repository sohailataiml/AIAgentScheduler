/**
 * Every durable event type the platform emits.
 *
 * This list is load-bearing, not documentation. The SSE endpoint sets
 * `event: <type>` on every frame, so the browser dispatches to a *named*
 * listener and `onmessage` never fires. A type missing from here does not
 * degrade gracefully - it simply never appears in the live timeline, and only
 * shows up once the page is reloaded and the durable history is fetched. That
 * failure looks like a flaky UI rather than a missing subscription, which is
 * exactly the kind of bug that survives for months.
 *
 * `apps/api/tests/unit/test_event_contract.py` parses this file and asserts it
 * matches `yuno.domain.event_types.ALL_EVENT_TYPES` exactly, so adding an event
 * type on the server without adding it here fails the backend test suite.
 */
export const ALL_EVENT_TYPES = [
  'run.created',
  'run.started',
  'run.succeeded',
  'run.failed',
  'run.cancelled',
  'run.timed_out',
  'node.queued',
  'node.started',
  'node.succeeded',
  'node.failed',
  'node.retry_scheduled',
  'node.cancelled',
  'node.timed_out',
  'edge.taken',
  'edge.skipped',
  'loop.iteration',
  'runtime.delta',
  'runtime.usage',
  'runtime.started',
  'runtime.completed',
  'runtime.failed',
  'workspace.compiled',
  'memory.compiled',
  'tool.requested',
  'tool.result',
  'message.requested',
  'message.enqueued',
  'message.delivered',
  'message.delivery_failed',
  'message.dead_lettered',
  'message.replayed',
  'memory.written',
  'memory.summarised',
  'schedule.fired',
  'schedule.skipped',
  'schedule.failed',
  'guardrail.blocked',
  'guardrail.redacted',
  'channel.output_recorded',
  'channel.message_received',
  'channel.message_rejected',
  'channel.message_duplicate',
  'channel.output_sent',
  'channel.output_failed',
  'channel.output_dead_lettered',
  'channel.output_replayed',
  'channel.connected',
  'channel.updated',
] as const;

export type EventType = (typeof ALL_EVENT_TYPES)[number];

export const TERMINAL_RUN_EVENTS: readonly EventType[] = [
  'run.succeeded',
  'run.failed',
  'run.cancelled',
  'run.timed_out',
];
