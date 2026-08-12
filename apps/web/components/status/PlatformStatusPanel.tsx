import type { PlatformStatus } from '@/lib/api/health';

import { StatusPill } from './StatusPill';

const COMPONENT_DESCRIPTIONS: Record<string, string> = {
  database: 'PostgreSQL — the source of truth for agents, runs, and events.',
  redis: 'Redis — ARQ queues, leases, and SSE wake-ups. Never a system of record.',
  migrations: 'Alembic schema revision applied to the database.',
  runtime: 'Agent runtime adapter behind the AgentRuntime port.',
  channel: 'External channel adapter behind the ChannelAdapter port.',
  worker: 'ARQ worker — executes queued nodes, deliveries, and sends.',
  scheduler: 'ARQ scheduler — cron sweeps, schedule planning, lease recovery.',
};

export function PlatformStatusPanel({ status }: { status: PlatformStatus }) {
  if (status.kind === 'unreachable') {
    return (
      <section className="panel" aria-labelledby="status-heading">
        <div className="panel-head">
          <h2 id="status-heading">Platform status</h2>
          <StatusPill status="unreachable" label="API unreachable" />
        </div>
        <div className="callout">
          <h3>The web app could not reach the control plane</h3>
          <p>{status.message}</p>
          <ol>
            <li>
              Start the stack with <code>make up</code> (or <code>pnpm run up</code>).
            </li>
            <li>
              Confirm the API answers on <code>/health/live</code>.
            </li>
            <li>
              Check <code>API_INTERNAL_URL</code> and <code>NEXT_PUBLIC_API_BASE_URL</code> in{' '}
              <code>.env</code>.
            </li>
          </ol>
        </div>
      </section>
    );
  }

  const { readiness } = status;

  return (
    <section className="panel" aria-labelledby="status-heading">
      <div className="panel-head">
        <h2 id="status-heading">Platform status</h2>
        <StatusPill
          status={readiness.status}
          label={readiness.status === 'ready' ? 'ready' : 'not ready'}
        />
      </div>

      <ul className="component-grid">
        {readiness.components.map((component) => (
          <li key={component.name} className="component-card">
            <h3>{component.name}</h3>
            <StatusPill status={component.status} />
            <p className="component-detail">
              {component.detail ?? COMPONENT_DESCRIPTIONS[component.name] ?? 'No detail reported.'}
            </p>
            {renderData(component.data)}
          </li>
        ))}
      </ul>

      <p className="panel-note">
        Readiness fails only when PostgreSQL, Redis, or the schema revision is unavailable.
        Everything below that line — the agent runtime, the workers, the external channel — is
        reported and never blocking, because a console that goes dark when the runtime does is
        useless at exactly the moment somebody needs to look at it.
      </p>
    </section>
  );
}

function renderData(data: Record<string, unknown> | undefined) {
  if (!data || Object.keys(data).length === 0) {
    return null;
  }
  return (
    <p className="component-detail">
      {Object.entries(data)
        .map(([key, value]) => `${key}=${formatValue(value)}`)
        .join(' · ')}
    </p>
  );
}

function formatValue(value: unknown): string {
  if (Array.isArray(value)) {
    return value.length ? value.join(',') : '—';
  }
  if (value === null || value === undefined || value === '') {
    return '—';
  }
  return String(value);
}
