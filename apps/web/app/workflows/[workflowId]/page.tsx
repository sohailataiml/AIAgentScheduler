import Link from 'next/link';
import { notFound } from 'next/navigation';

import { RunWorkflowPanel } from '@/components/workflows/RunWorkflowPanel';
import { WorkflowEditor } from '@/components/workflows/WorkflowEditor';
import { WorkflowSummary } from '@/components/workflows/WorkflowSummary';
import { listAgents } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';
import { getWorkflow } from '@/lib/api/workflows';

export const dynamic = 'force-dynamic';

export default async function WorkflowDetailPage({
  params,
}: {
  params: Promise<{ workflowId: string }>;
}) {
  const { workflowId } = await params;

  let workflow;
  try {
    workflow = await getWorkflow(workflowId);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }

  const agents = await listAgents().catch(() => ({ items: [] }));

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">
            <Link href="/workflows">Workflows</Link> / {workflow.slug}
          </p>
          <h1>{workflow.name}</h1>
          <p className="page-lead">{workflow.description || 'No description.'}</p>
        </div>
      </section>

      <RunWorkflowPanel workflow={workflow} />

      <WorkflowEditor workflow={workflow} agents={agents.items} />

      {workflow.published ? (
        <section className="panel" aria-labelledby="published-heading">
          <div className="panel-head">
            <h2 id="published-heading">Published version {workflow.published.version}</h2>
            <span className="field-hint mono">
              {workflow.published.definitionHash.slice(0, 12)}
            </span>
          </div>
          <p className="panel-note">
            This is the exact graph every run of this workflow executes. It is immutable — editing
            the draft above and publishing creates a new version, and past runs keep pointing at the
            version that produced them.
          </p>
          <WorkflowSummary definition={workflow.published.definition} />
          {(workflow.versions?.length ?? 0) > 1 ? (
            <>
              <h3 className="subheading">Version history</h3>
              <ul className="summary-list">
                {(workflow.versions ?? []).map((version) => (
                  <li key={version.id}>
                    <span className="mono">v{version.version}</span>
                    <span className="summary-meta">
                      {new Date(version.createdAt).toLocaleString()} · by {version.createdBy}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </section>
      ) : null}
    </>
  );
}
