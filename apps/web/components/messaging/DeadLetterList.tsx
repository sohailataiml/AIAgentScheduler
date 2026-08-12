'use client';

import { useState, useTransition } from 'react';

import { ApiError } from '@/lib/api/client';
import type { DeadLetter } from '@/lib/api/messaging';
import { replayDeadLetter } from '@/lib/api/messaging';

/**
 * Failed deliveries and the one action that resolves them.
 *
 * Replay is idempotent on the server, so the button does not have to guard
 * against a second click - it reports what actually happened instead.
 */
export function DeadLetterList({ deadLetters }: { deadLetters: DeadLetter[] }) {
  const [rows, setRows] = useState(deadLetters);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  function handleReplay(deadLetterId: string) {
    setError(null);
    setNotice(null);
    startTransition(() => {
      replayDeadLetter(deadLetterId)
        .then((result) => {
          if (result.replayed) {
            setRows((current) => current.filter((row) => row.id !== deadLetterId));
            setNotice('Queued for delivery again.');
          } else {
            setNotice('This message had already been replayed; nothing was sent twice.');
          }
        })
        .catch((caught: unknown) =>
          setError(caught instanceof ApiError ? caught.message : 'Could not replay this message.'),
        );
    });
  }

  return (
    <section className="panel" aria-labelledby="dead-letter-heading">
      <div className="panel-head">
        <h2 id="dead-letter-heading">Failed deliveries</h2>
        <span className="field-hint" data-testid="dead-letter-count">
          {rows.length} awaiting action
        </span>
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

      {rows.length === 0 ? (
        <p className="panel-note">
          Nothing here. A message only reaches this queue after exhausting every delivery attempt,
          and it keeps a snapshot of what failed so it can be replayed.
        </p>
      ) : (
        <ul className="memory-list" data-testid="dead-letters">
          {rows.map((dead) => (
            <li key={dead.id} className="memory-item">
              <div className="memory-meta">
                <span className="tag" data-tone="error">
                  {dead.reason}
                </span>
                <span className="field-hint">
                  {dead.attempts} attempt{dead.attempts === 1 ? '' : 's'} ·{' '}
                  {new Date(dead.failedAt).toLocaleString()}
                </span>
              </div>
              <p className="memory-content">{dead.detail}</p>
              <button
                type="button"
                className="button subtle"
                onClick={() => handleReplay(dead.id)}
                disabled={pending}
              >
                Replay
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
