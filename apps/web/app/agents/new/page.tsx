import Link from 'next/link';

import { AgentForm } from '@/components/agents/AgentForm';

export const metadata = { title: 'New agent' };

export default function NewAgentPage() {
  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">
            <Link href="/agents">Agents</Link> / new
          </p>
          <h1>Create an agent</h1>
          <p className="page-lead">
            Everything here is validated server-side before it is stored. Guardrails and the tool
            allowlist are enforced outside the prompt.
          </p>
        </div>
      </section>

      <section className="panel">
        <AgentForm />
      </section>
    </>
  );
}
