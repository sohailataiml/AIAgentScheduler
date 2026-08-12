import { StatusPill } from '@/components/status/StatusPill';
import type { Message } from '@/lib/api/messaging';

const MESSAGE_TONE: Record<string, string> = {
  pending: 'queued',
  delivered: 'ok',
  dead_letter: 'error',
  cancelled: 'degraded',
};

/**
 * Every durable message with its delivery state.
 *
 * The attempt count and next-availability come from the outbox rather than the
 * message, so an operator can see a struggling delivery before it dead-letters.
 */
export function MessageInbox({
  messages,
  agentNames,
}: {
  messages: Message[];
  agentNames: Record<string, string>;
}) {
  return (
    <section className="panel" aria-labelledby="inbox-heading">
      <div className="panel-head">
        <h2 id="inbox-heading">Agent messages</h2>
        <span className="field-hint" data-testid="message-count">
          {messages.length} shown
        </span>
      </div>

      {messages.length === 0 ? (
        <p className="panel-note">
          No agent-to-agent messages yet. A turn that asks to message another agent writes the
          message in the same transaction that commits the turn, so one will appear here the moment
          it happens.
        </p>
      ) : (
        <ul className="summary-list" data-testid="messages">
          {messages.map((message) => (
            <li key={message.id}>
              <div className="summary-button" data-message-id={message.id}>
                <span className="mono">
                  {agentNames[message.fromAgentId ?? ''] ?? 'unknown'} →{' '}
                  {agentNames[message.toAgentId] ?? 'unknown'}
                </span>
                <span className="summary-meta">
                  {message.subject || message.messageType} ·{' '}
                  {new Date(message.createdAt).toLocaleString()}
                  {message.delivery
                    ? ` · attempt ${message.delivery.attempt}/${message.delivery.maxAttempts}`
                    : ''}
                  {message.lastError ? ` · ${message.lastError}` : ''}
                </span>
              </div>
              <StatusPill
                status={MESSAGE_TONE[message.status] ?? 'running'}
                label={message.status.replace(/_/g, ' ')}
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
