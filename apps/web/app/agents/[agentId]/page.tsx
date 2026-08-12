import Link from 'next/link';
import { notFound } from 'next/navigation';

import { AgentForm } from '@/components/agents/AgentForm';
import { MemoryPanel } from '@/components/agents/MemoryPanel';
import { TestTurnConsole } from '@/components/agents/TestTurnConsole';
import { StatusPill } from '@/components/status/StatusPill';
import { getAgent, listMemories } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';

export const dynamic = 'force-dynamic';

const AGENT_STATUS_TONE: Record<string, string> = {
  active: 'ok',
  disabled: 'degraded',
  archived: 'error',
};

export default async function AgentDetailPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;

  let agent;
  try {
    agent = await getAgent(agentId);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }

  const memories = await listMemories(agentId).catch(() => ({ items: [] }));

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">
            <Link href="/agents">Agents</Link> / {agent.slug}
          </p>
          <h1>{agent.name}</h1>
          <p className="page-lead">{agent.description || 'No description.'}</p>
        </div>
        <StatusPill status={AGENT_STATUS_TONE[agent.status] ?? 'degraded'} label={agent.status} />
      </section>

      <TestTurnConsole agent={agent} />

      <MemoryPanel memories={memories.items} />

      <section className="panel">
        <div className="panel-head">
          <h2>Configuration</h2>
          <span className="field-hint mono">version {agent.version}</span>
        </div>
        <AgentForm agent={agent} />
      </section>
    </>
  );
}
