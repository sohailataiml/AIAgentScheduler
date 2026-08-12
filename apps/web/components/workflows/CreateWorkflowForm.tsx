'use client';

import { useRouter } from 'next/navigation';
import { useState } from 'react';

import { ApiError } from '@/lib/api/client';
import { createWorkflow, saveDraft } from '@/lib/api/workflows';
import { starterDefinition } from '@/lib/workflow/graph';

/**
 * Creates the workflow, then immediately saves a starter graph so the canvas is
 * never an empty void the operator has to guess their way out of.
 */
export function CreateWorkflowForm() {
  const router = useRouter();
  const [name, setName] = useState('');
  const [slug, setSlug] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const created = await createWorkflow({ slug: slug || slugify(name), name });
      await saveDraft(created.id, {
        definition: starterDefinition(),
        version: created.version,
      });
      router.push(`/workflows/${created.id}`);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : 'Could not create this workflow.');
      setSubmitting(false);
    }
  }

  return (
    <form className="form" onSubmit={handleSubmit}>
      {error ? (
        <div className="callout" role="alert">
          <p>{error}</p>
        </div>
      ) : null}

      <div className="field-row">
        <label className="field">
          <span className="field-label">Name</span>
          <input
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              if (!slug) {
                setSlug('');
              }
            }}
            required
          />
        </label>
        <label className="field">
          <span className="field-label">Slug</span>
          <span className="field-hint">
            Lowercase and hyphenated. Derived from the name if blank.
          </span>
          <input
            value={slug}
            onChange={(event) => setSlug(event.target.value)}
            placeholder={slugify(name)}
            pattern="[a-z0-9]+(-[a-z0-9]+)*"
          />
        </label>
      </div>

      <div className="form-actions">
        <button type="submit" className="button primary" disabled={submitting || !name}>
          {submitting ? 'Creating…' : 'Create workflow'}
        </button>
      </div>
    </form>
  );
}

export function slugify(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64);
}
