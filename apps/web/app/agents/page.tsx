import Link from 'next/link';

import { AgentList } from '@/components/agents/AgentList';
import { listAgents } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';

export const dynamic = 'force-dynamic';

export const metadata = { title: 'Agents' };

export default async function AgentsPage() {
  try {
    const page = await listAgents();
    return (
      <>
        <section className="page-head">
          <div>
            <p className="eyebrow">Agents</p>
            <h1>Persistent agents</h1>
            <p className="page-lead">
              Each agent owns a persona, model settings, a tool allowlist, a memory policy, and
              guardrails. Configuration is versioned and snapshotted onto every run.
            </p>
          </div>
          <Link className="button primary" href="/agents/new">
            New agent
          </Link>
        </section>

        <AgentList agents={page.items} />
      </>
    );
  } catch (error) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Agents unavailable</h2>
        </div>
        <div className="callout" role="alert">
          <h3>Could not load agents</h3>
          <p>{error instanceof ApiError ? error.message : 'Unexpected error.'}</p>
          <p>
            Check the platform status on the <Link href="/">status page</Link>.
          </p>
        </div>
      </section>
    );
  }
}
