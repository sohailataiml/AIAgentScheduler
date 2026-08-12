'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';

import { RunGraph } from '@/components/runs/RunGraph';
import { RunStory } from '@/components/runs/RunStory';
import { RunTimeline } from '@/components/runs/RunTimeline';
import { RuntimePanel } from '@/components/runs/RuntimePanel';
import { StatusPill } from '@/components/status/StatusPill';
import type { EventRecord } from '@/lib/api/agents';
import { listRunEvents } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';
import type { RunDetail } from '@/lib/api/runs';
import { cancelRun, getRunDetail, retryRun } from '@/lib/api/runs';
import { useDemoMode } from '@/lib/hooks/useDemoMode';
import { useRunStream } from '@/lib/hooks/useRunStream';
import { buildOverlay, latestExecution, redact } from '@/lib/workflow/overlay';

const CHANNEL_STATUS_TONE: Record<string, string> = {
  sent: 'ok',
  pending: 'info',
  leased: 'info',
  retry_wait: 'warn',
  failed: 'error',
  dead_letter: 'error',
};

const RUN_STATUS_TONE: Record<string, string> = {
  pending: 'queued',
  running: 'running',
  succeeded: 'ok',
  failed: 'error',
  cancelled: 'degraded',
  timed_out: 'error',
};

const TERMINAL = new Set(['succeeded', 'failed', 'cancelled', 'timed_out']);

/**
 * Live run monitor.
 *
 * Progress arrives over SSE, keyed by durable sequence numbers so a reconnect
 * replays without duplicating. Whenever the stream reports a change the run is
 * reloaded from PostgreSQL, so what is on screen is always the durable state
 * rather than an optimistic guess.
 */
export function RunMonitor({ initialRun }: { initialRun: RunDetail }) {
  const [run, setRun] = useState(initialRun);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedNodeKey, setSelectedNodeKey] = useState<string | null>(null);
  const [demo] = useDemoMode();

  const isTerminal = TERMINAL.has(run.status);
  const stream = useRunStream(isTerminal && run.nodes.length > 0 ? null : run.id);

  // A finished run has no live stream to subscribe to, so its history is read
  // from PostgreSQL once. Without this the timeline and the runtime panel are
  // empty for exactly the runs an operator is most likely to be inspecting -
  // the ones that already finished.
  const [history, setHistory] = useState<EventRecord[]>([]);
  useEffect(() => {
    let cancelled = false;
    listRunEvents(initialRun.id)
      .then((events) => {
        if (!cancelled) setHistory(events);
      })
      .catch(() => {
        // The live stream still covers an in-flight run; a failed history load
        // is not worth an error banner over.
      });
    return () => {
      cancelled = true;
    };
  }, [initialRun.id, run.status]);

  // Durable history first, then anything that arrived live, deduplicated by the
  // sequence number PostgreSQL assigned.
  const events = useMemo(() => {
    const bySequence = new Map<number, EventRecord>();
    for (const event of [...history, ...stream.events]) {
      bySequence.set(event.sequence, event);
    }
    return [...bySequence.values()].sort((a, b) => a.sequence - b.sequence);
  }, [history, stream.events]);

  const reload = useCallback(async () => {
    try {
      setRun(await getRunDetail(initialRun.id));
    } catch {
      // A transient reload failure is not worth interrupting the operator; the
      // next event, or the reload button, will pick it up.
    }
  }, [initialRun.id]);

  // Every meaningful transition reloads the durable record behind the stream.
  useEffect(() => {
    if (stream.events.length === 0) {
      return;
    }
    const last = stream.events[stream.events.length - 1];
    if (!last || last.type === 'runtime.delta') {
      return;
    }
    void reload();
  }, [stream.events, reload]);

  const overlay = useMemo(() => buildOverlay(run), [run]);
  const selected = selectedNodeKey ? overlay.nodes[selectedNodeKey] : undefined;
  const selectedExecution = selected ? latestExecution(selected) : null;

  async function handleCancel() {
    setBusy(true);
    setError(null);
    try {
      await cancelRun(run.id);
      await reload();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : 'Could not cancel this run.');
    } finally {
      setBusy(false);
    }
  }

  async function handleRetry() {
    setBusy(true);
    setError(null);
    try {
      const accepted = await retryRun(run.id);
      window.location.href = `/runs/${accepted.runId}`;
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : 'Could not retry this run.');
      setBusy(false);
    }
  }

  return (
    <>
      <section className="panel" aria-labelledby="run-status-heading">
        <div className="panel-head">
          <h2 id="run-status-heading">Run status</h2>
          <div className="run-actions">
            <span data-testid="run-status" data-status={run.status}>
              <StatusPill status={RUN_STATUS_TONE[run.status] ?? 'running'} label={run.status} />
            </span>
            {!isTerminal ? (
              <button type="button" className="button" onClick={handleCancel} disabled={busy}>
                Cancel
              </button>
            ) : null}
            {isTerminal && run.workflowId ? (
              <button
                type="button"
                className="button primary"
                onClick={handleRetry}
                disabled={busy}
              >
                Retry
              </button>
            ) : null}
          </div>
        </div>

        {error ? (
          <div className="callout" role="alert">
            <p>{error}</p>
          </div>
        ) : null}

        {!isTerminal && stream.connection === 'reconnecting' ? (
          <p className="banner" role="status">
            Connection lost. Reconnecting and replaying missed events…
          </p>
        ) : null}

        <dl className="detail-grid">
          <dt>Run</dt>
          <dd className="mono">{run.id}</dd>
          <dt>Workflow</dt>
          <dd>
            {run.workflowSlug ?? 'agent test turn'}
            {run.workflowVersion ? ` · v${run.workflowVersion}` : ''}
          </dd>
          <dt>Trigger</dt>
          <dd>{run.triggerType}</dd>
          <dt>Node executions</dt>
          <dd>{run.nodes.length}</dd>
          {run.loops?.length ? (
            <>
              <dt>Loops</dt>
              <dd>
                {(run.loops ?? [])
                  .map((loop) => `${loop.iteration} of ${loop.maxIterations}`)
                  .join(', ')}
              </dd>
            </>
          ) : null}
          {run.errorCode ? (
            <>
              <dt>Error</dt>
              <dd className="mono">
                {run.errorCode}: {run.errorMessage}
              </dd>
            </>
          ) : null}
        </dl>
      </section>

      <section className="panel" aria-labelledby="graph-heading">
        <div className="panel-head">
          <h2 id="graph-heading">Graph</h2>
          <span className="field-hint">Select a node to inspect its input and output.</span>
        </div>
        <RunGraph
          run={run}
          overlay={overlay}
          onSelectNode={setSelectedNodeKey}
          highlightActive={demo}
        />

        <h3 className="subheading">Node executions</h3>
        <ul className="summary-list" data-testid="node-executions">
          {run.nodes.map((node) => (
            <li key={node.id} data-selected={node.nodeKey === selectedNodeKey || undefined}>
              <button
                type="button"
                className="summary-button"
                onClick={() => setSelectedNodeKey(node.nodeKey)}
              >
                <span className="mono">
                  {node.nodeKey}#{node.iteration}
                </span>
                <span className="summary-meta">
                  {node.nodeType} · {node.status} · attempt {node.attempt} of {node.maxAttempts}
                  {node.errorCode ? ` · ${node.errorCode}` : ''}
                </span>
              </button>
            </li>
          ))}
        </ul>

        {selectedExecution ? (
          <div className="durable-result">
            <h3 className="subheading">
              {selectedExecution.nodeKey}#{selectedExecution.iteration}
            </h3>
            <dl className="detail-grid">
              <dt>Status</dt>
              <dd>{selectedExecution.status}</dd>
              <dt>Attempts</dt>
              <dd>
                {selectedExecution.attempt} of {selectedExecution.maxAttempts}
              </dd>
              <dt>Tokens</dt>
              <dd>
                {selectedExecution.inputTokens} in / {selectedExecution.outputTokens} out
              </dd>
              {selectedExecution.errorCode ? (
                <>
                  <dt>Error</dt>
                  <dd className="mono">
                    {selectedExecution.errorCode}: {selectedExecution.errorMessage}
                  </dd>
                </>
              ) : null}
            </dl>
            <h4 className="subheading">Input</h4>
            <pre className="payload">
              {JSON.stringify(redact(selectedExecution.input), null, 2)}
            </pre>
            <h4 className="subheading">Output</h4>
            <pre className="payload">
              {JSON.stringify(redact(selectedExecution.output), null, 2)}
            </pre>
          </div>
        ) : null}
      </section>

      {run.channelOutputs?.length ? (
        <section className="panel" aria-labelledby="outputs-heading">
          <div className="panel-head">
            <h2 id="outputs-heading">Channel output</h2>
            <span className="field-hint">
              Written with the node that produced it, then sent by a worker.
            </span>
          </div>
          <ul className="summary-list" data-testid="run-channel-outputs">
            {(run.channelOutputs ?? []).map((output) => (
              <li key={output.id}>
                <span className="mono">
                  {output.channel} → {output.destination || 'unresolved'}
                </span>
                <span className="summary-meta">
                  <span className="tag" data-tone={CHANNEL_STATUS_TONE[output.status] ?? 'info'}>
                    {output.status}
                  </span>{' '}
                  attempt {output.attempt} of {output.maxAttempts}
                  {output.segments > 1 ? ` · ${output.segments} parts` : ''}
                  {output.simulated ? ' · simulated, not transmitted' : ''}
                  {output.externalMessageId ? ` · provider id ${output.externalMessageId}` : ''}
                </span>
                <p className="transcript-text">{output.body}</p>
                {output.errorMessage ? (
                  <p className="field-hint" data-testid="run-output-error">
                    {output.errorMessage}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <RuntimePanel events={events} />

      {demo ? <RunStory events={events} /> : null}

      <section className="panel" aria-labelledby="timeline-heading">
        <div className="panel-head">
          <h2 id="timeline-heading">Event timeline</h2>
          <span className="field-hint">
            {events.length} events · replayed from PostgreSQL by sequence
          </span>
        </div>
        <RunTimeline events={events} />
      </section>
    </>
  );
}
