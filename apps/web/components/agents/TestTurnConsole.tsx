'use client';

import { useEffect, useState } from 'react';

import { StatusPill } from '@/components/status/StatusPill';
import type { Agent, EventRecord, RunDetail } from '@/lib/api/agents';
import { getRun, startTestTurn } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';
import { useRunStream } from '@/lib/hooks/useRunStream';

const RUN_STATUS_TONE: Record<string, string> = {
  pending: 'queued',
  running: 'running',
  succeeded: 'ok',
  failed: 'error',
  cancelled: 'degraded',
  timed_out: 'error',
};

/**
 * Send one turn and watch it progress.
 *
 * The command returns a run reference immediately; everything after that
 * arrives over SSE, replayed from PostgreSQL by sequence number, so a
 * reconnect never duplicates or loses a line.
 */
export function TestTurnConsole({ agent }: { agent: Agent }) {
  const [input, setInput] = useState('Explain why durable queues matter.');
  const [runId, setRunId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [finalRun, setFinalRun] = useState<RunDetail | null>(null);

  const stream = useRunStream(runId);

  // When the run reaches a terminal event, reload it from PostgreSQL. That
  // proves the result is durable rather than only streamed.
  useEffect(() => {
    if (!runId || !stream.terminalEvent) {
      return;
    }
    let cancelled = false;
    getRun(runId)
      .then((run) => {
        if (!cancelled) {
          setFinalRun(run);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [runId, stream.terminalEvent]);

  async function handleSubmit(formEvent: React.FormEvent) {
    formEvent.preventDefault();
    setSubmitting(true);
    setError(null);
    setFinalRun(null);
    stream.reset();
    setRunId(null);

    try {
      const accepted = await startTestTurn(agent.id, input);
      setRunId(accepted.runId);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : 'Could not start this turn.');
    } finally {
      setSubmitting(false);
    }
  }

  const status = finalRun?.status ?? (runId ? 'running' : 'idle');

  return (
    <section className="panel" aria-labelledby="console-heading">
      <div className="panel-head">
        <h2 id="console-heading">Test console</h2>
        {runId ? <StatusPill status={RUN_STATUS_TONE[status] ?? 'running'} label={status} /> : null}
      </div>

      <form className="form" onSubmit={handleSubmit}>
        <label className="field">
          <span className="field-label">Input</span>
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            rows={3}
            required
          />
        </label>
        <div className="form-actions">
          <button type="submit" className="button primary" disabled={submitting}>
            {submitting ? 'Queueing…' : 'Run one turn'}
          </button>
          {agent.status !== 'active' ? (
            <span className="field-hint">This agent must be active to run a turn.</span>
          ) : null}
        </div>
      </form>

      {error ? (
        <div className="callout" role="alert">
          <h3>Could not start the turn</h3>
          <p>{error}</p>
        </div>
      ) : null}

      {runId ? (
        <>
          <ConnectionBanner state={stream.connection} />

          <div className="transcript" aria-live="polite" aria-atomic="false">
            <h3 className="subheading">Streamed answer</h3>
            <p className="transcript-text">
              {stream.streamedText || <span className="muted">Waiting for the runtime…</span>}
            </p>
          </div>

          <Timeline events={stream.events} />

          {finalRun ? <DurableResult run={finalRun} /> : null}
        </>
      ) : null}
    </section>
  );
}

function ConnectionBanner({ state }: { state: string }) {
  if (state === 'open' || state === 'idle') {
    return null;
  }
  const message =
    state === 'reconnecting'
      ? 'Connection lost. Reconnecting and replaying missed events…'
      : state === 'closed'
        ? 'Stream closed. The run has finished.'
        : 'Connecting to the event stream…';
  return (
    <p className="banner" role="status">
      {message}
    </p>
  );
}

function Timeline({ events }: { events: EventRecord[] }) {
  if (events.length === 0) {
    return null;
  }
  return (
    <div className="timeline">
      <h3 className="subheading">Event timeline</h3>
      <ol>
        {events.map((event) => (
          <li key={event.sequence} className="timeline-item" data-event={event.type}>
            <span className="timeline-seq">#{event.sequence}</span>
            <span className="timeline-type">{event.type}</span>
            <span className="timeline-detail">{summarise(event)}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function DurableResult({ run }: { run: RunDetail }) {
  const node = run.nodes[0];
  return (
    <div className="durable-result">
      <h3 className="subheading">Reloaded from PostgreSQL</h3>
      <dl className="detail-grid">
        <dt>Run</dt>
        <dd className="mono">{run.id}</dd>
        <dt>Status</dt>
        <dd>{run.status}</dd>
        <dt>Attempts</dt>
        <dd>{node ? `${node.attempt} of ${node.maxAttempts}` : '—'}</dd>
        <dt>Tokens</dt>
        <dd>{node ? `${node.inputTokens} in / ${node.outputTokens} out` : '—'}</dd>
        {run.errorCode ? (
          <>
            <dt>Error</dt>
            <dd className="mono">
              {run.errorCode}: {run.errorMessage}
            </dd>
          </>
        ) : null}
      </dl>
      {node && typeof node.output?.text === 'string' ? (
        <p className="transcript-text">{node.output.text}</p>
      ) : null}
    </div>
  );
}

function summarise(event: EventRecord): string {
  const payload = event.payload ?? {};
  switch (event.type) {
    case 'runtime.delta':
      return `${String(payload.text ?? '').length} characters`;
    case 'tool.requested':
      return `tool ${String(payload.tool ?? '')}`;
    case 'tool.result':
      return `tool ${String(payload.tool ?? '')} ${payload.ok ? 'ok' : 'failed'}`;
    case 'runtime.usage':
      return `${String(payload.inputTokens ?? 0)} in / ${String(payload.outputTokens ?? 0)} out`;
    case 'node.retry_scheduled':
      return `attempt ${String(payload.attempt ?? '')} — ${String(payload.errorCode ?? '')}`;
    case 'node.failed':
      return String(payload.errorCode ?? '');
    case 'memory.written':
      return `kind ${String(payload.kind ?? '')}`;
    default:
      return '';
  }
}
