'use client';

import { useState, useTransition } from 'react';

import type { ChannelOutput } from '@/lib/api/channels';
import { replayChannelOutput } from '@/lib/api/channels';
import { ApiError } from '@/lib/api/client';

const TONE_BY_STATUS: Record<string, string> = {
  sent: 'ok',
  pending: 'info',
  leased: 'info',
  retry_wait: 'warn',
  failed: 'error',
  dead_letter: 'error',
};

/**
 * The outbound delivery queue, and the one action that resolves a failure.
 *
 * Shows the attempt counter rather than just a status, because "failed" and
 * "failed four times and is about to give up" are different situations and the
 * second is the one worth interrupting someone for.
 */
export function DeliveryQueue({ outputs }: { outputs: ChannelOutput[] }) {
  const [rows, setRows] = useState(outputs);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  function handleReplay(outputId: string) {
    setError(null);
    setNotice(null);
    startTransition(() => {
      replayChannelOutput(outputId)
        .then((result) => {
          if (result.replayed) {
            setRows((current) =>
              current.map((row) =>
                row.id === outputId ? { ...row, status: 'pending', attempt: 0 } : row,
              ),
            );
            setNotice('Queued again with a fresh attempt count.');
          } else {
            setNotice('That message was not in a replayable state; nothing was sent twice.');
          }
        })
        .catch((caught: unknown) =>
          setError(caught instanceof ApiError ? caught.message : 'Could not replay that message.'),
        );
    });
  }

  return (
    <section className="panel" aria-labelledby="delivery-heading">
      <div className="panel-head">
        <h2 id="delivery-heading">Outbound queue</h2>
        <span className="field-hint" data-testid="delivery-count">
          {rows.length} recorded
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
          Nothing sent yet. Every reply is written here before it is transmitted, so a provider
          outage delays a message rather than losing it.
        </p>
      ) : (
        <ul className="memory-list" data-testid="delivery-queue">
          {rows.map((output) => (
            <li key={output.id} className="memory-item">
              <div className="memory-meta">
                <span className="tag" data-tone={TONE_BY_STATUS[output.status] ?? 'info'}>
                  {output.status}
                </span>
                <span className="field-hint">
                  chat {output.destination || 'unresolved'} · attempt {output.attempt}/
                  {output.maxAttempts}
                  {output.segments > 1 ? ` · ${output.segments} parts` : ''}
                  {output.simulated ? ' · simulated' : ''}
                  {/* A pending row with no availability predates the delivery
                      worker. It is a durable record, not something queued. */}
                  {output.status === 'pending' && !output.availableAt
                    ? ' · recorded before delivery existed, never queued'
                    : ''}
                </span>
              </div>
              <p className="memory-content">{output.body.slice(0, 240)}</p>
              {output.errorMessage ? (
                <p className="field-hint" data-testid="delivery-error">
                  {output.errorMessage}
                </p>
              ) : null}
              {output.status === 'dead_letter' || output.status === 'failed' ? (
                <button
                  type="button"
                  className="button subtle"
                  onClick={() => handleReplay(output.id)}
                  disabled={pending}
                >
                  Replay
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
