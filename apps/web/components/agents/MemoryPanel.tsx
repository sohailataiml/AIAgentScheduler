'use client';

import { useState, useTransition } from 'react';

import type { Memory } from '@/lib/api/agents';
import { deleteMemory } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';

/**
 * Memory must be inspectable and deletable, with provenance shown: an operator
 * needs to know whether a fact came from them or from a runtime turn.
 *
 * Working memory is shown alongside durable memory but labelled, because the
 * two behave differently: working entries belong to one conversation and are
 * folded away into its rolling summary as the thread grows.
 */
export function MemoryPanel({ memories }: { memories: Memory[] }) {
  const [rows, setRows] = useState(memories);
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  function handleDelete(memoryId: string) {
    setError(null);
    startTransition(() => {
      deleteMemory(memoryId)
        .then(() => setRows((current) => current.filter((row) => row.id !== memoryId)))
        .catch((caught: unknown) =>
          setError(caught instanceof ApiError ? caught.message : 'Could not delete this memory.'),
        );
    });
  }

  return (
    <section className="panel" aria-labelledby="memory-heading">
      <div className="panel-head">
        <h2 id="memory-heading">Memory</h2>
        <span className="field-hint">{rows.length} stored</span>
      </div>

      {error ? (
        <div className="callout" role="alert">
          <p>{error}</p>
        </div>
      ) : null}

      {rows.length === 0 ? (
        <p className="panel-note">
          Nothing stored yet. A successful turn may write a memory, and everything written is listed
          here with its provenance. Pinned memories are selected first and survive budget
          truncation, so they cannot be crowded out by conversation chatter.
        </p>
      ) : (
        <ul className="memory-list">
          {rows.map((memory) => (
            <li key={memory.id} className="memory-item">
              <div className="memory-meta">
                <span className="tag" data-kind={memory.kind}>
                  {memory.kind}
                </span>
                <span className="tag">{memory.scope}</span>
                <span className="tag" data-source={memory.source}>
                  {memory.source}
                </span>
                {memory.pinned ? (
                  <span className="tag" data-tone="pinned">
                    pinned
                  </span>
                ) : null}
                {memory.conversationId ? (
                  <span className="tag">thread {memory.conversationId}</span>
                ) : null}
                <span className="field-hint">importance {memory.importance}</span>
              </div>
              <p className="memory-content">{memory.content}</p>
              <button
                type="button"
                className="button subtle"
                onClick={() => handleDelete(memory.id)}
                disabled={pending}
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
