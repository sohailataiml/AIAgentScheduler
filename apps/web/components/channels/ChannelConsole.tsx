'use client';

import { useState, useTransition } from 'react';

import type { Agent } from '@/lib/api/agents';
import type { ChannelConnection } from '@/lib/api/channels';
import {
  connectChannel,
  registerWebhook,
  sendTestMessage,
  unregisterWebhook,
  updateChannel,
} from '@/lib/api/channels';
import { ApiError } from '@/lib/api/client';
import type { Workflow } from '@/lib/api/workflows';

interface ChannelConsoleProps {
  connection: ChannelConnection | null;
  workflows: Workflow[];
  agents: Agent[];
}

/**
 * The admin console for one external channel.
 *
 * There is no field for a bot token anywhere in here, and that is deliberate
 * rather than an omission: the credential is server configuration, so it never
 * travels through a browser. What this screen edits is *routing* - which
 * workflow answers, which chats are allowed, and whether the channel is on.
 */
export function ChannelConsole({ connection, workflows, agents }: ChannelConsoleProps) {
  const [current, setCurrent] = useState(connection);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  const publishable = workflows.filter((workflow) => workflow.publishedVersionId != null);

  function run<T>(action: () => Promise<T>, onDone: (result: T) => void) {
    setError(null);
    setNotice(null);
    startTransition(() => {
      action()
        .then(onDone)
        .catch((caught: unknown) =>
          setError(caught instanceof ApiError ? caught.message : 'That did not work.'),
        );
    });
  }

  function handleConnect() {
    run(
      () => connectChannel({}),
      (created) => {
        setCurrent(created);
        setNotice('Telegram is connected. Assign a workflow to decide what answers a message.');
      },
    );
  }

  function handleBind(value: string) {
    if (!current) return;
    const [kind, id] = value.split(':');
    run(
      () =>
        updateChannel(
          current.id,
          kind === 'agent'
            ? { defaultAgentId: id, defaultWorkflowId: null }
            : { defaultWorkflowId: id || null, defaultAgentId: null },
        ),
      (updated) => {
        setCurrent(updated);
        setNotice(
          kind === 'agent'
            ? 'Published a single-agent workflow for that agent and bound it. Open Workflows to see the graph.'
            : 'Workflow bound.',
        );
      },
    );
  }

  function handleToggle() {
    if (!current) return;
    const next = current.status === 'active' ? 'disabled' : 'active';
    run(
      () => updateChannel(current.id, { status: next }),
      (updated) => {
        setCurrent(updated);
        setNotice(
          next === 'disabled'
            ? 'Disabled. Inbound messages are still recorded in the ledger, and refused.'
            : 'Enabled.',
        );
      },
    );
  }

  function handleAllowlist(raw: string) {
    if (!current) return;
    const ids = raw
      .split(',')
      .map((value) => value.trim())
      .filter(Boolean);
    run(
      () => updateChannel(current.id, { allowedChatIds: ids }),
      (updated) => {
        setCurrent(updated);
        setNotice(
          ids.length === 0
            ? 'Allowlist cleared. Every chat is accepted, which is only sensible locally.'
            : `Only ${ids.length} chat${ids.length === 1 ? '' : 's'} will be accepted.`,
        );
      },
    );
  }

  function handleWebhook(register: boolean) {
    if (!current) return;
    run(
      () => (register ? registerWebhook(current.id) : unregisterWebhook(current.id)),
      (result) => {
        setCurrent({ ...current, webhookRegistered: result.registered });
        if (result.registered) {
          setNotice(`${result.detail} ${result.webhookUrl}`);
        } else {
          setError(result.detail);
        }
      },
    );
  }

  function handleTest(chatId: string) {
    if (!current || !chatId) return;
    run(
      () => sendTestMessage(current.id, chatId, 'Yuno is connected.'),
      () =>
        setNotice(
          'Queued. It goes through the ordinary delivery worker, so watch it in the queue below.',
        ),
    );
  }

  if (!current) {
    return (
      <section className="panel" aria-labelledby="connect-heading">
        <div className="panel-head">
          <h2 id="connect-heading">Telegram</h2>
        </div>
        <p className="panel-note">
          Not connected yet. The bot credential comes from <code>TELEGRAM_BOT_TOKEN</code> in the
          server environment - it is never entered here. With no token configured the channel still
          works end to end, but every outbound message is recorded rather than sent, and marked as
          simulated.
        </p>
        <button
          type="button"
          className="button"
          onClick={handleConnect}
          disabled={pending}
          data-testid="connect-channel"
        >
          Connect Telegram
        </button>
        {error ? (
          <div className="callout" role="alert">
            <p>{error}</p>
          </div>
        ) : null}
      </section>
    );
  }

  const health = current.health;
  const bound = current.defaultAgentId
    ? `agent:${current.defaultAgentId}`
    : current.defaultWorkflowId
      ? `workflow:${current.defaultWorkflowId}`
      : '';

  return (
    <section className="panel" aria-labelledby="channel-heading">
      <div className="panel-head">
        <h2 id="channel-heading">Telegram</h2>
        <span
          className="tag"
          data-tone={current.status === 'active' ? 'ok' : 'warn'}
          data-testid="channel-status"
        >
          {current.status}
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

      <dl className="detail-grid" data-testid="channel-facts">
        <dt>Provider</dt>
        <dd data-testid="channel-health">
          {health?.simulated
            ? 'simulated — no bot token configured'
            : (health?.detail ?? 'unknown')}
        </dd>

        <dt>Bot API</dt>
        <dd>{health?.apiVersion || '—'}</dd>

        <dt>Mode</dt>
        <dd>{current.mode}</dd>

        <dt>Webhook</dt>
        <dd>{current.webhookRegistered ? current.webhookUrl || 'registered' : 'not registered'}</dd>

        <dt>Last inbound</dt>
        <dd>
          {current.lastInboundAt ? new Date(current.lastInboundAt).toLocaleString() : 'never'}
        </dd>

        <dt>Last outbound</dt>
        <dd>
          {current.lastOutboundAt ? new Date(current.lastOutboundAt).toLocaleString() : 'never'}
        </dd>

        <dt>Queued</dt>
        <dd data-testid="channel-pending">{current.pendingDeliveries}</dd>

        <dt>Failed</dt>
        <dd data-testid="channel-failed">{current.failedDeliveries}</dd>
      </dl>

      {health?.webhookLastError ? (
        <div className="callout" role="alert">
          <p>Telegram last reported: {health.webhookLastError}</p>
        </div>
      ) : null}

      <div className="field">
        <label htmlFor="channel-binding">What answers a message</label>
        <select
          id="channel-binding"
          value={bound}
          disabled={pending}
          onChange={(event) => handleBind(event.target.value)}
        >
          <option value="">Nothing yet</option>
          <optgroup label="Published workflows">
            {publishable.map((workflow) => (
              <option key={workflow.id} value={`workflow:${workflow.id}`}>
                {workflow.name}
              </option>
            ))}
          </optgroup>
          <optgroup label="Agents">
            {agents.map((agent) => (
              <option key={agent.id} value={`agent:${agent.id}`}>
                {agent.name}
              </option>
            ))}
          </optgroup>
        </select>
        <p className="field-hint">
          Choosing an agent publishes a single-agent workflow for it. There is only one execution
          path, so the run detail looks the same either way.
        </p>
      </div>

      <div className="field">
        <label htmlFor="channel-allowlist">Allowed chat IDs</label>
        <input
          id="channel-allowlist"
          type="text"
          defaultValue={(current.allowedChatIds ?? []).join(', ')}
          placeholder="Empty means every chat"
          disabled={pending}
          onBlur={(event) => handleAllowlist(event.target.value)}
        />
        <p className="field-hint">
          Comma separated. A chat outside the list is recorded in the ledger and refused without a
          reply, so the bot cannot be used to test whether it exists.
        </p>
      </div>

      <div className="field">
        <label htmlFor="channel-test-chat">Send a test message</label>
        <div className="inline-form">
          <input
            id="channel-test-chat"
            type="text"
            placeholder="chat id"
            disabled={pending}
            onKeyDown={(event) => {
              if (event.key === 'Enter') handleTest(event.currentTarget.value.trim());
            }}
          />
          <button
            type="button"
            className="button subtle"
            disabled={pending}
            onClick={() => {
              const input = document.getElementById('channel-test-chat') as HTMLInputElement | null;
              handleTest(input?.value.trim() ?? '');
            }}
          >
            Queue test
          </button>
        </div>
      </div>

      <div className="button-row">
        <button type="button" className="button subtle" onClick={handleToggle} disabled={pending}>
          {current.status === 'active' ? 'Disable channel' : 'Enable channel'}
        </button>
        <button
          type="button"
          className="button subtle"
          onClick={() => handleWebhook(!current.webhookRegistered)}
          disabled={pending}
        >
          {current.webhookRegistered ? 'Remove webhook' : 'Register webhook'}
        </button>
      </div>
    </section>
  );
}
