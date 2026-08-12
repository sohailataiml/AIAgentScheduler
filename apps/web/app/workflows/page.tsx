import Link from 'next/link';

import { CreateWorkflowForm } from '@/components/workflows/CreateWorkflowForm';
import { TemplateGallery } from '@/components/workflows/TemplateGallery';
import { StatusPill } from '@/components/status/StatusPill';
import { ApiError } from '@/lib/api/client';
import { listTemplates } from '@/lib/api/templates';
import { listWorkflows } from '@/lib/api/workflows';

export const dynamic = 'force-dynamic';
export const metadata = { title: 'Workflows' };

export default async function WorkflowsPage() {
  let page;
  let templates;
  try {
    [page, templates] = await Promise.all([listWorkflows(), listTemplates()]);
  } catch (error) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Workflows unavailable</h2>
        </div>
        <div className="callout" role="alert">
          <p>{error instanceof ApiError ? error.message : 'Unexpected error.'}</p>
          <p>
            Check the platform status on the <Link href="/">status page</Link>.
          </p>
        </div>
      </section>
    );
  }

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">Workflows</p>
          <h1>Visual agent workflows</h1>
          <p className="page-lead">
            Connect agents into a graph with routers, merges, and bounded revision loops. Drafts are
            freely editable; running always uses an immutable published version.
          </p>
        </div>
      </section>

      <TemplateGallery templates={templates} />

      {page.items.length === 0 ? (
        <div className="empty-state">
          <h3>No workflows yet</h3>
          <p>
            Install a template above to get a complete, runnable example, or create one below to
            open an empty canvas.
          </p>
        </div>
      ) : (
        <ul className="agent-grid">
          {page.items.map((workflow) => (
            <li key={workflow.id} className="agent-card">
              <div className="agent-card-head">
                <Link className="agent-name" href={`/workflows/${workflow.id}`}>
                  {workflow.name}
                </Link>
                <StatusPill
                  status={workflow.publishedVersionId ? 'ok' : 'degraded'}
                  label={
                    workflow.publishedVersionId
                      ? `published v${workflow.latestVersion}`
                      : 'draft only'
                  }
                />
              </div>
              <p className="agent-slug mono">{workflow.slug}</p>
              <p className="agent-description">{workflow.description || 'No description.'}</p>
              <dl className="agent-facts">
                <div>
                  <dt>Nodes</dt>
                  <dd>{workflow.draft.nodes?.length ?? 0}</dd>
                </div>
                <div>
                  <dt>Edges</dt>
                  <dd>{workflow.draft.edges?.length ?? 0}</dd>
                </div>
                <div>
                  <dt>Draft</dt>
                  <dd>{workflow.hasUnpublishedChanges ? 'ahead' : 'in sync'}</dd>
                </div>
              </dl>
            </li>
          ))}
        </ul>
      )}

      <section className="panel">
        <div className="panel-head">
          <h2>New workflow</h2>
        </div>
        <CreateWorkflowForm />
      </section>
    </>
  );
}
