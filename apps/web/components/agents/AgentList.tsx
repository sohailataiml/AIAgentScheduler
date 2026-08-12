import Link from 'next/link';

import { StatusPill } from '@/components/status/StatusPill';
import type { Agent } from '@/lib/api/agents';

const AGENT_STATUS_TONE: Record<string, string> = {
  active: 'ok',
  disabled: 'degraded',
  archived: 'error',
};

export function AgentList({ agents }: { agents: Agent[] }) {
  if (agents.length === 0) {
    return (
      <div className="empty-state">
        <h3>No agents yet</h3>
        <p>
          An agent carries a persona, a model, a tool allowlist, a memory policy, and guardrails.
          Create one to run your first turn.
        </p>
        <Link className="button primary" href="/agents/new">
          Create an agent
        </Link>
      </div>
    );
  }

  return (
    <ul className="agent-grid">
      {agents.map((agent) => (
        <li key={agent.id} className="agent-card">
          <div className="agent-card-head">
            <Link className="agent-name" href={`/agents/${agent.id}`}>
              {agent.name}
            </Link>
            <StatusPill
              status={AGENT_STATUS_TONE[agent.status] ?? 'degraded'}
              label={agent.status}
            />
          </div>
          <p className="agent-slug mono">{agent.slug}</p>
          <p className="agent-description">{agent.description || 'No description.'}</p>
          <dl className="agent-facts">
            <div>
              <dt>Model</dt>
              <dd className="mono">{agent.persona.model}</dd>
            </div>
            <div>
              <dt>Tools</dt>
              <dd>{agent.tools.allowed?.length ? agent.tools.allowed.join(', ') : 'none'}</dd>
            </div>
            <div>
              <dt>Memory</dt>
              <dd>{agent.memory.enabled ? `${agent.memory.maxItems} items` : 'off'}</dd>
            </div>
          </dl>
        </li>
      ))}
    </ul>
  );
}
