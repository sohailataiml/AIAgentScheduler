'use client';

import { useRouter } from 'next/navigation';
import { useState } from 'react';

import { ApiError } from '@/lib/api/client';
import type { WorkflowDetail } from '@/lib/api/workflows';
import { startWorkflowRun } from '@/lib/api/workflows';

/** Starts a run of the published version and navigates to its live monitor. */
export function RunWorkflowPanel({ workflow }: { workflow: WorkflowDetail }) {
  const router = useRouter();
  const [input, setInput] = useState('Explain why durable queues matter.');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canRun = Boolean(workflow.publishedVersionId);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const accepted = await startWorkflowRun(workflow.id, input);
      router.push(`/runs/${accepted.runId}`);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : 'Could not start this run.');
      setSubmitting(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="run-heading">
      <div className="panel-head">
        <h2 id="run-heading">Run this workflow</h2>
        {canRun ? (
          <span className="field-hint">
            Runs published version {workflow.published?.version}
            {workflow.hasUnpublishedChanges ? ' — the draft has newer changes' : ''}
          </span>
        ) : null}
      </div>

      {canRun ? (
        <form className="form" onSubmit={handleSubmit}>
          <label className="field">
            <span className="field-label">Trigger input</span>
            <textarea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              rows={2}
              required
            />
          </label>
          <div className="form-actions">
            <button type="submit" className="button primary" disabled={submitting}>
              {submitting ? 'Starting…' : 'Start run'}
            </button>
          </div>
        </form>
      ) : (
        <p className="panel-note">
          Publish this workflow before running it. Runs always execute an immutable version, never
          the draft.
        </p>
      )}

      {error ? (
        <div className="callout" role="alert">
          <p>{error}</p>
        </div>
      ) : null}
    </section>
  );
}
