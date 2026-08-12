import type { ChannelUpdateRecord } from '@/lib/api/channels';

const TONE_BY_STATUS: Record<string, string> = {
  accepted: 'ok',
  ignored: 'info',
  rejected: 'error',
};

/**
 * Every inbound update, including the ones that were refused.
 *
 * The refusals are the reason this panel exists. Without them an operator
 * cannot tell "nobody messaged the bot" from "everybody did and the allowlist
 * rejected them", and that is almost always the question being asked.
 */
export function InboundLedger({ updates }: { updates: ChannelUpdateRecord[] }) {
  return (
    <section className="panel" aria-labelledby="ledger-heading">
      <div className="panel-head">
        <h2 id="ledger-heading">Inbound ledger</h2>
        <span className="field-hint" data-testid="ledger-count">
          {updates.length} recorded
        </span>
      </div>

      {updates.length === 0 ? (
        <p className="panel-note">
          No updates yet. Every message is recorded here before anything acts on it, keyed by
          Telegram&rsquo;s own update id - which is what stops a retried webhook starting a second
          run.
        </p>
      ) : (
        <ul className="memory-list" data-testid="inbound-ledger">
          {updates.map((update) => (
            <li key={update.id} className="memory-item">
              <div className="memory-meta">
                <span className="tag" data-tone={TONE_BY_STATUS[update.status] ?? 'info'}>
                  {update.status}
                </span>
                <span className="field-hint">
                  #{update.externalUpdateId} · {update.sender || 'unknown'} · chat {update.chatId} ·{' '}
                  {new Date(update.receivedAt).toLocaleTimeString()}
                </span>
              </div>
              <p className="memory-content">
                {update.command ? `/${update.command}` : `${update.textChars} characters`}
                {update.attachments > 0
                  ? ` · ${update.attachments} attachment${update.attachments === 1 ? '' : 's'}`
                  : ''}
                {update.reason ? ` · ${update.reason}` : ''}
              </p>
              {update.runId ? (
                <a className="link" href={`/runs/${update.runId}`}>
                  View the run it started
                </a>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
