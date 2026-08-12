import Link from 'next/link';

import { StatusPill } from '@/components/status/StatusPill';
import { ApiError } from '@/lib/api/client';
import { listRuns } from '@/lib/api/runs';

export const dynamic = 'force-dynamic';
export const metadata = { title: 'Runs' };

const STATUSES = ['pending', 'running', 'succeeded', 'failed', 'cancelled', 'timed_out'];

const RUN_STATUS_TONE: Record<string, string> = {
  pending: 'queued',
  running: 'running',
  succeeded: 'ok',
  failed: 'error',
  cancelled: 'degraded',
  timed_out: 'error',
};

export default async function RunsPage({
  searchParams,
}: {
  searchParams: Promise<{ status?: string; workflowId?: string }>;
}) {
  const filters = await searchParams;

  let page;
  try {
    page = await listRuns({
      ...(filters.status ? { status: filters.status } : {}),
      ...(filters.workflowId ? { workflowId: filters.workflowId } : {}),
    });
  } catch (error) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Runs unavailable</h2>
        </div>
        <div className="callout" role="alert">
          <p>{error instanceof ApiError ? error.message : 'Unexpected error.'}</p>
        </div>
      </section>
    );
  }

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">Runs</p>
          <h1>Run history</h1>
          <p className="page-lead">
            Every run is durable: its node executions, edge decisions, loop counters, and events are
            all reloadable long after the stream has closed.
          </p>
        </div>
      </section>

      <nav className="filter-bar" aria-label="Filter runs by status">
        <Link
          className="filter-chip"
          href="/runs"
          aria-current={!filters.status ? 'page' : undefined}
        >
          All
        </Link>
        {STATUSES.map((status) => (
          <Link
            key={status}
            className="filter-chip"
            href={`/runs?status=${status}`}
            aria-current={filters.status === status ? 'page' : undefined}
          >
            {status.replace(/_/g, ' ')}
          </Link>
        ))}
      </nav>

      {page.items.length === 0 ? (
        <div className="empty-state">
          <h3>No runs yet</h3>
          <p>
            Start one from a published workflow, or run a single turn from an agent’s test console.
          </p>
          <Link className="button primary" href="/workflows">
            Go to workflows
          </Link>
        </div>
      ) : (
        <ul className="summary-list run-list">
          {page.items.map((run) => (
            <li key={run.id}>
              <Link className="summary-button" href={`/runs/${run.id}`}>
                <span className="mono">{run.triggerRef || run.id.slice(0, 8)}</span>
                <span className="summary-meta">
                  {new Date(run.createdAt).toLocaleString()} · {run.triggerType}
                  {run.retryOfRunId ? ' · retry' : ''}
                  {run.errorCode ? ` · ${run.errorCode}` : ''}
                </span>
              </Link>
              <StatusPill status={RUN_STATUS_TONE[run.status] ?? 'running'} label={run.status} />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
