'use client';

import { useCallback, useEffect, useState } from 'react';

import type { OperationsSnapshot } from '@/lib/api/operations';
import { fetchOperationsSnapshot } from '@/lib/api/operations';
import { publicApiBaseUrl } from '@/lib/api/config';
import { ALL_EVENT_TYPES } from '@/lib/events/types';

/**
 * Live platform state.
 *
 * Refreshed on the workspace event stream rather than a timer: the numbers move
 * when something actually happens, and a quiet system costs nothing. A short
 * debounce keeps a burst of events - a run finishing emits several at once -
 * from turning into a burst of requests.
 */
export function OperationsDashboard({ initial }: { initial: OperationsSnapshot }) {
  const [snapshot, setSnapshot] = useState(initial);
  const [live, setLive] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setSnapshot(await fetchOperationsSnapshot());
    } catch {
      // A failed refresh leaves the previous snapshot on screen. Blanking the
      // dashboard because one poll failed would be worse than showing figures
      // that are a few seconds old.
    }
  }, []);

  useEffect(() => {
    // `tail=true` starts from the current end of the log. Without it the
    // dashboard would replay every event ever written just to learn that
    // something changed.
    const source = new EventSource(`${publicApiBaseUrl()}/api/v1/events/stream?tail=true`);
    let timer: ReturnType<typeof setTimeout> | null = null;

    const schedule = () => {
      setLive(true);
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => void refresh(), 400);
    };

    source.onopen = () => setLive(true);
    source.onerror = () => setLive(false);
    source.onmessage = schedule;
    for (const type of ALL_EVENT_TYPES) {
      source.addEventListener(type, schedule as EventListener);
    }

    return () => {
      if (timer) clearTimeout(timer);
      for (const type of ALL_EVENT_TYPES) {
        source.removeEventListener(type, schedule as EventListener);
      }
      source.close();
    };
  }, [refresh]);

  // Fields carrying a server-side default are optional on the wire, so they are
  // normalised once here rather than defended against at a dozen call sites.
  const runsByStatus = snapshot.runsByStatus ?? {};
  const outputsByStatus = snapshot.channelOutputsByStatus ?? {};
  const activeRuns = snapshot.activeRuns ?? [];
  const workers = snapshot.workers ?? [];
  const queues = snapshot.queues ?? [];
  const upcoming = snapshot.upcoming ?? [];

  const running = runsByStatus.running ?? 0;
  const failedOutputs = (outputsByStatus.dead_letter ?? 0) + (outputsByStatus.failed ?? 0);
  const queuedOutputs = (outputsByStatus.pending ?? 0) + (outputsByStatus.retry_wait ?? 0);

  return (
    <>
      <section className="panel" aria-labelledby="ops-heading">
        <div className="panel-head">
          <h2 id="ops-heading">Right now</h2>
          <span className="tag" data-tone={live ? 'ok' : 'warn'} data-testid="ops-live">
            {live ? 'live' : 'reconnecting'}
          </span>
        </div>

        <div className="metric-grid" data-testid="ops-metrics">
          <Metric label="Runs in flight" value={running} testId="metric-running" />
          <Metric label="Nodes running" value={snapshot.nodesRunning} />
          <Metric label="Nodes queued" value={snapshot.nodesQueued} />
          <Metric
            label="Nodes retrying"
            value={snapshot.nodesRetrying}
            tone={snapshot.nodesRetrying > 0 ? 'warn' : undefined}
          />
          <Metric label="Messages pending" value={snapshot.messagesPending} />
          <Metric
            label="Dead letters"
            value={snapshot.deadLetters}
            tone={snapshot.deadLetters > 0 ? 'error' : undefined}
            testId="metric-dead-letters"
          />
          <Metric label="Replies queued" value={queuedOutputs} testId="metric-replies-queued" />
          <Metric
            label="Replies failed"
            value={failedOutputs}
            tone={failedOutputs > 0 ? 'error' : undefined}
          />
        </div>
      </section>

      <section className="panel" aria-labelledby="active-heading">
        <div className="panel-head">
          <h2 id="active-heading">Active workflows</h2>
        </div>
        {activeRuns.length === 0 ? (
          <p className="panel-note">
            Nothing running. Start a workflow, send the bot a message, or enable a schedule.
          </p>
        ) : (
          <ul className="memory-list" data-testid="active-runs">
            {activeRuns.map((run) => (
              <li key={run.runId} className="memory-item">
                <div className="memory-meta">
                  <span className="tag" data-tone={run.status === 'running' ? 'ok' : 'info'}>
                    {run.status}
                  </span>
                  <span className="field-hint">
                    via {run.triggerType}
                    {run.currentNode ? ` · at ${run.currentNode} (${run.currentNodeStatus})` : ''}
                    {run.agentName ? ` · ${run.agentName}` : ''}
                  </span>
                </div>
                <a className="link" href={`/runs/${run.runId}`}>
                  Open run {run.runId.slice(0, 8)}
                </a>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel" aria-labelledby="infra-heading">
        <div className="panel-head">
          <h2 id="infra-heading">Workers and queues</h2>
        </div>
        <div className="metric-grid" data-testid="ops-infra">
          {workers.map((worker) => (
            <Metric
              key={worker.name}
              label={worker.name}
              value={worker.alive ? 'alive' : 'down'}
              tone={worker.alive ? 'ok' : 'error'}
              hint={worker.alive ? undefined : worker.detail}
              testId={`worker-${worker.name}`}
            />
          ))}
          {queues.map((queue) => (
            <Metric
              key={queue.name}
              label={queue.name}
              // A queue that could not be read is reported as unknown rather
              // than zero: those look identical as a number and mean opposite
              // things.
              value={queue.available ? queue.depth : 'unknown'}
              tone={queue.available ? undefined : 'warn'}
              hint={
                queue.available && queue.oldestAgeSeconds > 5
                  ? `oldest ${Math.round(queue.oldestAgeSeconds)}s`
                  : undefined
              }
            />
          ))}
        </div>
      </section>

      <section className="panel" aria-labelledby="recent-heading">
        <div className="panel-head">
          <h2 id="recent-heading">Last 24 hours</h2>
        </div>
        <div className="metric-grid" data-testid="ops-recent">
          <Metric label="Runs started" value={snapshot.runsRecent} />
          <Metric
            label="Runs failed"
            value={snapshot.runsFailedRecent}
            tone={snapshot.runsFailedRecent > 0 ? 'warn' : undefined}
          />
          <Metric label="Input tokens" value={snapshot.inputTokensRecent.toLocaleString()} />
          <Metric label="Output tokens" value={snapshot.outputTokensRecent.toLocaleString()} />
          <Metric label="Average node latency" value={`${snapshot.avgNodeLatencyMs} ms`} />
          <Metric label="Channel messages in" value={snapshot.channelUpdatesRecent} />
          <Metric
            label="Channel messages refused"
            value={snapshot.channelUpdatesRejected}
            tone={snapshot.channelUpdatesRejected > 0 ? 'warn' : undefined}
          />
          <Metric
            label="Guardrail denials"
            value={snapshot.guardrailDenials}
            tone={snapshot.guardrailDenials > 0 ? 'warn' : undefined}
            testId="metric-guardrail-denials"
          />
          <Metric label="Guardrail redactions" value={snapshot.guardrailRedactions} />
          <Metric label="Memories held" value={snapshot.memories} />
          <Metric label="Agents active" value={snapshot.agentsActive} />
          <Metric label="Schedules enabled" value={snapshot.schedulesEnabled} />
        </div>
      </section>

      {upcoming.length > 0 ? (
        <section className="panel" aria-labelledby="upcoming-heading">
          <div className="panel-head">
            <h2 id="upcoming-heading">Firing next</h2>
          </div>
          <ul className="memory-list" data-testid="upcoming-occurrences">
            {upcoming.map((item) => (
              <li key={item.occurrenceId} className="memory-item">
                <div className="memory-meta">
                  <span className="tag" data-tone="info">
                    {new Date(item.scheduledFor).toLocaleTimeString()}
                  </span>
                  <span className="field-hint">{item.agentName || 'workflow schedule'}</span>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
}

interface MetricProps {
  label: string;
  value: string | number;
  tone?: 'ok' | 'warn' | 'error';
  hint?: string;
  testId?: string;
}

function Metric({ label, value, tone, hint, testId }: MetricProps) {
  return (
    <div className="metric" data-tone={tone} {...(testId ? { 'data-testid': testId } : {})}>
      <span className="metric-value">{value}</span>
      <span className="metric-label">{label}</span>
      {hint ? <span className="metric-hint">{hint}</span> : null}
    </div>
  );
}
