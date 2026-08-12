'use client';

import { useRouter } from 'next/navigation';
import { useState, useTransition } from 'react';

import { ApiError } from '@/lib/api/client';
import type { WorkflowTemplate } from '@/lib/api/templates';
import { installTemplate } from '@/lib/api/templates';

/**
 * Ready-to-run examples.
 *
 * Installing one publishes it, so the Run button works immediately - there is
 * no second step for an evaluator to discover. The card says up front which
 * agents will be created and which already exist, because "install" quietly
 * overwriting a persona somebody tuned would be the worst possible surprise.
 */
export function TemplateGallery({ templates }: { templates: WorkflowTemplate[] }) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [installing, setInstalling] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  function handleInstall(slug: string) {
    setError(null);
    setNotice(null);
    setInstalling(slug);
    startTransition(() => {
      installTemplate(slug)
        .then((result) => {
          const created = result.agentsCreated ?? [];
          const reused = result.agentsReused ?? [];
          setNotice(
            `Published ${result.workflowSlug} v${result.version}. ` +
              `${created.length} agent(s) created` +
              (reused.length ? `, ${reused.length} reused unchanged.` : '.'),
          );
          router.refresh();
        })
        .catch((caught: unknown) =>
          setError(
            caught instanceof ApiError ? caught.message : 'Could not install that template.',
          ),
        )
        .finally(() => setInstalling(null));
    });
  }

  return (
    <section className="panel" aria-labelledby="templates-heading">
      <div className="panel-head">
        <h2 id="templates-heading">Templates</h2>
        <span className="field-hint">Installed and published in one step</span>
      </div>

      {error ? (
        <div className="callout" role="alert">
          <p>{error}</p>
        </div>
      ) : null}
      {notice ? (
        <div className="callout" role="status">
          <p>{notice}</p>
        </div>
      ) : null}

      <ul className="template-grid" data-testid="template-gallery">
        {templates.map((template) => (
          <li key={template.slug} className="template-card">
            <div className="template-head">
              <h3>{template.name}</h3>
              <span className="tag" data-tone={template.published ? 'ok' : 'info'}>
                {template.published ? 'installed' : template.category}
              </span>
            </div>
            <p className="template-summary">{template.summary}</p>

            <ul className="template-highlights">
              {(template.highlights ?? []).map((highlight) => (
                <li key={highlight}>{highlight}</li>
              ))}
            </ul>

            <p className="field-hint">
              {template.nodeCount} nodes · {(template.agentSlugs ?? []).length} agents
              {(template.agentsToCreate ?? []).length > 0
                ? ` · will create ${(template.agentsToCreate ?? []).join(', ')}`
                : ' · all agents already exist and will be reused'}
            </p>

            <div className="button-row">
              <button
                type="button"
                className="button"
                onClick={() => handleInstall(template.slug)}
                disabled={pending}
                data-testid={`install-${template.slug}`}
              >
                {installing === template.slug
                  ? 'Installing…'
                  : template.published
                    ? 'Reinstall'
                    : 'Install'}
              </button>
              {template.published && template.workflowId ? (
                <a className="button subtle" href={`/workflows/${template.workflowId}`}>
                  Open
                </a>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
