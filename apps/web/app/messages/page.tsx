import { DeadLetterList } from '@/components/messaging/DeadLetterList';
import { MessageInbox } from '@/components/messaging/MessageInbox';
import { listAgents } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';
import { listDeadLetters, listMessages } from '@/lib/api/messaging';

export const dynamic = 'force-dynamic';
export const metadata = { title: 'Messages' };

export default async function MessagesPage() {
  let messages;
  let deadLetters;
  let agents;
  try {
    [messages, deadLetters, agents] = await Promise.all([
      listMessages(),
      listDeadLetters(),
      listAgents(),
    ]);
  } catch (error) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Messaging unavailable</h2>
        </div>
        <div className="callout" role="alert">
          <p>{error instanceof ApiError ? error.message : 'Unexpected error.'}</p>
        </div>
      </section>
    );
  }

  const agentNames = Object.fromEntries(agents.items.map((agent) => [agent.id, agent.slug]));

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">Messaging</p>
          <h1>Durable messages</h1>
          <p className="page-lead">
            A message is written in the same transaction as the turn that sent it, so a turn can
            never succeed without its messages existing. Delivery is at least once and its effect is
            idempotent: the recipient’s run is keyed by the message, so a redelivery converges on
            the same run rather than starting a second one.
          </p>
        </div>
      </section>

      <MessageInbox messages={messages.items} agentNames={agentNames} />
      <DeadLetterList deadLetters={deadLetters.items} />
    </>
  );
}
