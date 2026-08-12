import type { EventRecord } from '@/lib/api/agents';

/**
 * The narrative reading of a run's event log.
 *
 * A run emits a lot of events, and most of them are bookkeeping: token deltas,
 * edges resolving, nodes being queued. Demo mode keeps the handful that tell
 * the story - a message arrived, an agent thought, a tool ran, a guardrail
 * fired, a reply went out - and folds the rest away.
 *
 * This is a *reading* of the durable log, not a second source of truth. Every
 * beat points back at the event that produced it, so anything claimed here can
 * be checked against the full timeline sitting directly underneath it.
 */

export type BeatKind =
  'ingress' | 'run' | 'node' | 'runtime' | 'tool' | 'memory' | 'message' | 'guardrail' | 'egress';

export interface StoryBeat {
  sequence: number;
  kind: BeatKind;
  title: string;
  detail: string;
  tone: 'ok' | 'warn' | 'error' | 'info';
  occurredAt: string;
}

function text(payload: Record<string, unknown> | undefined, key: string): string {
  const value = payload?.[key];
  return value === undefined || value === null ? '' : String(value);
}

function count(payload: Record<string, unknown> | undefined, key: string): number {
  const value = payload?.[key];
  return typeof value === 'number' ? value : 0;
}

/** One beat per interesting event, or null for the ones demo mode hides. */
export function toBeat(event: EventRecord): StoryBeat | null {
  const payload = (event.payload ?? {}) as Record<string, unknown>;
  const base = { sequence: event.sequence, occurredAt: event.occurredAt };

  switch (event.type) {
    case 'channel.message_received':
      return {
        ...base,
        kind: 'ingress',
        tone: 'info',
        title: 'Message received',
        detail: `${text(payload, 'sender') || 'someone'} in chat ${text(payload, 'chatId')} · ${count(payload, 'inputChars')} characters`,
      };
    case 'channel.message_rejected':
      return {
        ...base,
        kind: 'ingress',
        tone: 'warn',
        title: 'Message refused',
        detail: `${text(payload, 'reason')} — recorded in the ledger rather than dropped`,
      };
    case 'channel.message_duplicate':
      return {
        ...base,
        kind: 'ingress',
        tone: 'info',
        title: 'Duplicate ignored',
        detail: `Update ${text(payload, 'updateId')} had already been handled, so nothing ran twice`,
      };
    case 'run.created':
      return {
        ...base,
        kind: 'run',
        tone: 'info',
        title: 'Run created',
        detail: `${text(payload, 'workflowSlug') || 'workflow'} v${text(payload, 'workflowVersion')} via ${text(payload, 'triggerType')}`,
      };
    case 'node.started':
      return {
        ...base,
        kind: 'node',
        tone: 'info',
        title: `${text(payload, 'nodeKey')} started`,
        detail: `${text(payload, 'nodeType')} · iteration ${text(payload, 'iteration')}`,
      };
    case 'runtime.started':
      return {
        ...base,
        kind: 'runtime',
        tone: 'info',
        title: 'Runtime invoked',
        detail: `${text(payload, 'runtime')} received the compiled turn`,
      };
    case 'memory.compiled':
      return {
        ...base,
        kind: 'memory',
        tone: 'info',
        title: 'Memory retrieved',
        detail: `${count(payload, 'pinned')} pinned · ${count(payload, 'summaries')} summary · ${count(payload, 'facts')} facts · ${count(payload, 'workingEntries')} recent`,
      };
    case 'tool.requested':
      return {
        ...base,
        kind: 'tool',
        tone: 'info',
        title: `Tool requested: ${text(payload, 'tool')}`,
        detail: 'Screened against the agent allowlist and per-turn budget before it runs',
      };
    case 'tool.result':
      return {
        ...base,
        kind: 'tool',
        tone: payload.ok === false ? 'warn' : 'ok',
        title: `Tool ${payload.ok === false ? 'refused' : 'returned'}: ${text(payload, 'tool')}`,
        detail: text(payload, 'error') || 'Executed by the platform, not by the runtime',
      };
    case 'memory.written':
      return {
        ...base,
        kind: 'memory',
        tone: 'ok',
        title: 'Memory written',
        detail: `${text(payload, 'kind') || 'fact'} · ${text(payload, 'scope') || 'agent'} scope`,
      };
    case 'memory.summarised':
      return {
        ...base,
        kind: 'memory',
        tone: 'ok',
        title: 'Conversation summarised',
        detail: `${count(payload, 'messageCount')} entries folded into a rolling summary`,
      };
    case 'message.requested':
    case 'message.enqueued':
      return {
        ...base,
        kind: 'message',
        tone: 'info',
        title: 'Agent-to-agent message',
        detail: `${text(payload, 'messageType') || 'task'} → ${text(payload, 'toAgentSlug') || text(payload, 'toAgentId').slice(0, 8)}`,
      };
    case 'message.delivered':
      return {
        ...base,
        kind: 'message',
        tone: 'ok',
        title: 'Message delivered',
        detail: `Started run ${text(payload, 'runId').slice(0, 8)} for the recipient`,
      };
    case 'guardrail.blocked':
      return {
        ...base,
        kind: 'guardrail',
        tone: 'error',
        title: 'Guardrail blocked',
        detail: `${text(payload, 'stage')} · ${text(payload, 'rule')}`,
      };
    case 'guardrail.redacted':
      return {
        ...base,
        kind: 'guardrail',
        tone: 'warn',
        title: 'Guardrail redacted',
        detail: `${text(payload, 'stage')} · ${text(payload, 'rule')} · ${count(payload, 'matchCount')} match(es)`,
      };
    case 'channel.output_recorded':
      return {
        ...base,
        kind: 'egress',
        tone: 'info',
        title: 'Reply recorded',
        detail: `Written durably before any send, so an outage delays it rather than losing it`,
      };
    case 'channel.output_sent':
      return {
        ...base,
        kind: 'egress',
        tone: 'ok',
        title: payload.simulated ? 'Reply simulated' : 'Reply sent',
        detail: payload.simulated
          ? 'No bot token configured, so it was recorded rather than transmitted'
          : `Delivered to chat ${text(payload, 'destination')} on attempt ${count(payload, 'attempt')}`,
      };
    case 'channel.output_failed':
      return {
        ...base,
        kind: 'egress',
        tone: 'warn',
        title: 'Reply failed, retrying',
        detail: `${text(payload, 'reason')} · attempt ${count(payload, 'attempt')} of ${count(payload, 'maxAttempts')}`,
      };
    case 'channel.output_dead_lettered':
      return {
        ...base,
        kind: 'egress',
        tone: 'error',
        title: 'Reply gave up',
        detail: `${text(payload, 'reason')} after ${count(payload, 'attempts')} attempts — replayable from the Channels console`,
      };
    case 'run.succeeded':
      return { ...base, kind: 'run', tone: 'ok', title: 'Run finished', detail: 'Succeeded' };
    case 'run.failed':
      return {
        ...base,
        kind: 'run',
        tone: 'error',
        title: 'Run failed',
        detail: text(payload, 'errorCode') || 'see the timeline for the failing node',
      };
    case 'loop.iteration':
      return {
        ...base,
        kind: 'node',
        tone: 'warn',
        title: 'Sent back for revision',
        detail: `Iteration ${text(payload, 'iteration')} of ${text(payload, 'maxIterations')} — the loop is bounded, so it cannot run forever`,
      };
    default:
      // Token deltas, node queueing, edge resolution. Real, durable, and in the
      // full timeline - just not part of the story.
      return null;
  }
}

export function buildStory(events: EventRecord[]): StoryBeat[] {
  return events
    .map(toBeat)
    .filter((beat): beat is StoryBeat => beat !== null)
    .sort((a, b) => a.sequence - b.sequence);
}
