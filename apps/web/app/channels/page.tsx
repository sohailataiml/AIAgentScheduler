import { ChannelConsole } from '@/components/channels/ChannelConsole';
import { DeliveryQueue } from '@/components/channels/DeliveryQueue';
import { InboundLedger } from '@/components/channels/InboundLedger';
import { listAgents } from '@/lib/api/agents';
import type { ChannelConnection } from '@/lib/api/channels';
import { listChannelOutputs, listChannels, listChannelUpdates } from '@/lib/api/channels';
import { ApiError } from '@/lib/api/client';
import { listWorkflows } from '@/lib/api/workflows';

// Connection health is probed live, so this page is never prerendered.
export const dynamic = 'force-dynamic';
export const metadata = { title: 'Channels' };

export default async function ChannelsPage() {
  let channels;
  let updates;
  let outputs;
  let workflows;
  let agents;
  try {
    [channels, updates, outputs, workflows, agents] = await Promise.all([
      listChannels(),
      listChannelUpdates(),
      listChannelOutputs(),
      listWorkflows(),
      listAgents(),
    ]);
  } catch (error) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Channels unavailable</h2>
        </div>
        <div className="callout" role="alert">
          <p>{error instanceof ApiError ? error.message : 'Unexpected error.'}</p>
        </div>
      </section>
    );
  }

  const telegram =
    channels.find((channel: ChannelConnection) => channel.channel === 'telegram') ?? null;

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">Channels</p>
          <h1>External conversations</h1>
          <p className="page-lead">
            Telegram is a client of this platform, not a shortcut into it. An inbound message
            becomes a durable ledger entry and then a workflow run; a reply becomes a durable
            outbound record and then, separately, a send. Neither direction has a path that skips
            persistence, which is why a provider outage delays a conversation instead of losing one.
          </p>
        </div>
      </section>

      <ChannelConsole connection={telegram} workflows={workflows.items} agents={agents.items} />
      <InboundLedger updates={updates.items} />
      <DeliveryQueue outputs={outputs.items} />
    </>
  );
}
