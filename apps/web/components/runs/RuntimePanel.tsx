import type { EventRecord } from '@/lib/api/agents';

interface RuntimeFacts {
  runtime: string;
  providerVersion: string;
  latencyMs: number | null;
  workspaceDigest: string;
  workspaceChars: number | null;
  memory: { pinned: number; facts: number; summaries: number; recent: number } | null;
  toolCalls: { name: string; ok: boolean | null; error: string }[];
  failure: { code: string; retryable: boolean } | null;
}

function read(payload: Record<string, unknown>, key: string): string {
  const value = payload[key];
  return value === undefined || value === null ? '' : String(value);
}

function readNumber(payload: Record<string, unknown>, key: string): number | null {
  const value = payload[key];
  return typeof value === 'number' ? value : null;
}

/**
 * Fold the durable event log into what actually ran this turn.
 *
 * Derived from events rather than stored separately, so it cannot drift from
 * the timeline beside it and needs no schema change to exist.
 */
export function readRuntimeFacts(events: EventRecord[]): RuntimeFacts {
  const facts: RuntimeFacts = {
    runtime: '',
    providerVersion: '',
    latencyMs: null,
    workspaceDigest: '',
    workspaceChars: null,
    memory: null,
    toolCalls: [],
    failure: null,
  };

  const pending = new Map<string, { name: string }>();

  for (const event of events) {
    const payload = (event.payload ?? {}) as Record<string, unknown>;
    switch (event.type) {
      case 'runtime.started':
        facts.runtime = read(payload, 'runtime') || facts.runtime;
        break;
      case 'runtime.completed':
        facts.runtime = read(payload, 'runtime') || facts.runtime;
        facts.providerVersion = read(payload, 'providerVersion');
        facts.latencyMs = readNumber(payload, 'latencyMs');
        break;
      case 'runtime.failed':
        facts.runtime = read(payload, 'runtime') || facts.runtime;
        facts.failure = {
          code: read(payload, 'code'),
          retryable: payload.retryable === true,
        };
        break;
      case 'workspace.compiled':
        facts.workspaceDigest = read(payload, 'digest');
        facts.workspaceChars = readNumber(payload, 'totalChars');
        break;
      case 'memory.compiled':
        facts.memory = {
          pinned: readNumber(payload, 'pinned') ?? 0,
          facts: readNumber(payload, 'facts') ?? 0,
          summaries: readNumber(payload, 'summaries') ?? 0,
          recent: readNumber(payload, 'workingEntries') ?? 0,
        };
        break;
      case 'tool.requested':
        pending.set(read(payload, 'callId'), { name: read(payload, 'tool') });
        break;
      case 'tool.result': {
        const callId = read(payload, 'callId');
        facts.toolCalls.push({
          name: read(payload, 'tool') || pending.get(callId)?.name || 'unknown',
          ok: payload.ok === undefined ? null : payload.ok === true,
          error: read(payload, 'error'),
        });
        pending.delete(callId);
        break;
      }
      default:
        break;
    }
  }

  // A request with no result is a tool still in flight, not a missing one.
  for (const [, call] of pending) {
    facts.toolCalls.push({ name: call.name, ok: null, error: '' });
  }
  return facts;
}

/**
 * Which runtime executed this turn, what it was given, and what it called.
 *
 * The point of the panel is interchangeability: the same run page reads the
 * same way whichever runtime produced it, and the only difference is the name.
 */
export function RuntimePanel({ events }: { events: EventRecord[] }) {
  const facts = readRuntimeFacts(events);

  if (!facts.runtime && facts.toolCalls.length === 0) {
    return (
      <section className="panel" aria-labelledby="runtime-heading">
        <div className="panel-head">
          <h2 id="runtime-heading">Runtime</h2>
        </div>
        <p className="panel-note">
          No runtime activity recorded for this run yet. Pure nodes — routers, merges — do not reach
          a runtime at all.
        </p>
      </section>
    );
  }

  return (
    <section className="panel" aria-labelledby="runtime-heading">
      <div className="panel-head">
        <h2 id="runtime-heading">Runtime</h2>
        <span className="field-hint" data-testid="runtime-kind">
          {facts.runtime || 'unknown'}
          {facts.providerVersion ? ` · v${facts.providerVersion}` : ''}
        </span>
      </div>

      <dl className="detail-grid" data-testid="runtime-facts">
        <dt>Runtime</dt>
        <dd data-testid="runtime-name">{facts.runtime || '—'}</dd>

        <dt>Latency</dt>
        <dd>{facts.latencyMs === null ? '—' : `${facts.latencyMs} ms`}</dd>

        <dt>Workspace</dt>
        <dd className="mono" data-testid="workspace-digest">
          {facts.workspaceDigest
            ? `${facts.workspaceDigest.slice(0, 12)}… (${facts.workspaceChars ?? 0} chars)`
            : '—'}
        </dd>

        <dt>Memory compiled</dt>
        <dd>
          {facts.memory
            ? `${facts.memory.pinned} pinned · ${facts.memory.summaries} summary · ` +
              `${facts.memory.facts} facts · ${facts.memory.recent} recent`
            : '—'}
        </dd>
      </dl>

      {facts.failure ? (
        <div className="callout" role="alert">
          <p>
            The runtime failed with <code>{facts.failure.code}</code>
            {facts.failure.retryable ? ' — the platform may retry it.' : ' — not retryable.'}
          </p>
        </div>
      ) : null}

      <h3 className="panel-subhead">Tool calls</h3>
      {facts.toolCalls.length === 0 ? (
        <p className="panel-note">No tools were called during this run.</p>
      ) : (
        <ul className="summary-list" data-testid="tool-timeline">
          {facts.toolCalls.map((call, index) => (
            <li key={`${call.name}-${index}`}>
              <div className="summary-button">
                <span className="mono">{call.name}</span>
                <span className="summary-meta">
                  {call.ok === null
                    ? 'in flight'
                    : call.ok
                      ? 'succeeded'
                      : `failed — ${call.error || 'no detail'}`}
                </span>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
