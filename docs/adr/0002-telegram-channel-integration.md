# ADR 0002: Telegram channel integration

- **Status:** accepted
- **Date:** 2026-08-11
- **Milestone:** M5
- **Supersedes:** nothing
- **Related:** [ADR 0001 — OpenClaw runtime integration](0001-openclaw-runtime-integration.md)

## Context

Milestone 5 connects the platform to a real external conversation. The obvious
risk is that an integration with a chat provider grows tendrils: a special
ingress path that skips guardrails, a send that bypasses persistence, a second
execution engine for "simple" messages. Any of those would make the demo
misrepresent the architecture it exists to demonstrate.

The Bot API also moves. Assumptions written from memory — `reply_to_message_id`,
`disable_web_page_preview`, a `retry_after` header — are all things that were
once true and are no longer the documented form.

## Decision 1: pin to Bot API 10.2 and use the current forms

The integration is written against **Bot API 10.2 (14 July 2026)**, verified
against `core.telegram.org/bots/api` rather than recalled. Concretely:

| Concern | What the current API says | What we do |
| --- | --- | --- |
| Reply threading | `reply_parameters` object; `reply_to_message_id` deprecated | `reply_parameters` with `allow_sending_without_reply` |
| Link previews | `link_preview_options` object; `disable_web_page_preview` deprecated | `link_preview_options: {is_disabled: true}` |
| Rate limiting | `parameters.retry_after` inside the response body | Read from `parameters`, obeyed, capped at 900s |
| Message length | `text` is 1–4096 characters *after entities parsing* | Escape first, then split |
| Webhook auth | `secret_token` echoed as `X-Telegram-Bot-Api-Secret-Token` | Required, compared with `hmac.compare_digest` |
| Update shape | At most one optional field per `Update` | Normalisation searches for the populated member |

The version is asserted in `yuno/channels/telegram/protocol.py` and exercised by
`tests/unit/test_telegram_protocol.py`, which names the documented behaviour so
a future API change fails a test rather than a conversation.

**Known limitation.** The integration has never run against the live Bot API in
this environment: no bot token was available, and none was invented. Everything
is verified against the documented contract and a fake Bot API server over real
HTTP. The first live message is therefore the first live message.

## Decision 2: Telegram is a client of the platform, not a path through it

An inbound message follows exactly the same route as a console click:

```
update -> ledger row -> guardrails -> WorkflowService.start_run -> executor
```

It does not get a shortcut. In particular `ChannelIngressService` calls the same
`start_run` the REST API calls, which is why memory, policy snapshots, loops,
and the run detail all behave identically regardless of where a run came from.

Outbound is the mirror image: a `channel_outputs` row is written in the same
transaction as the node that produced it, and the send happens afterwards from
a worker. Telegram being unreachable therefore delays a reply and cannot lose
one.

## Decision 3: the deduplication key is Telegram's own `update_id`

Recorded **before** anything acts on it, via `ON CONFLICT DO NOTHING` on
`(workspace_id, channel, external_update_id)`. A key written *after* the run
exists could not prevent a retried webhook from starting a second run, so the
order is not an implementation detail — it is the guarantee.

Refused and ignored updates are recorded too. Without them an operator cannot
distinguish "nobody messaged the bot" from "everyone did and the allowlist
rejected them", which is usually the actual question.

## Decision 4: assigning an agent generates a workflow

The console lets you point a channel at an agent instead of a workflow. The
tempting implementation is a second execution path — run one agent turn, post
its answer. That would mean two places for guardrails, two places for memory,
and a demo where the graph is invisible for half the product.

Instead, assigning an agent **creates and publishes a one-agent workflow**
(`trigger → agent → channel reply → end`) and binds that. One execution path,
one run detail, and the generated graph is editable like any other.

## Decision 5: no credential ever crosses the API

`ChannelConnectRequest` has no token field, `ChannelConnectionRead` has no token
field, and the bot credential lives only in `TELEGRAM_BOT_TOKEN` in the server
environment. Telegram puts the token in the URL *path*, so `mask_token` is
applied to every string that could reach a log — including `httpx` exception
messages, which embed the full request URL.

The webhook URL's secret segment is masked separately (`mask_webhook_url`)
before it is stored or returned, so the console can confirm the host and path
without publishing the part that makes it unguessable.

## Decision 6: no credential means simulated, not disabled

With no `TELEGRAM_BOT_TOKEN`, the registry returns `SimulatedChannelAdapter`.
Every outbound message is still persisted, claimed, leased, retried, and
settled — only the socket is missing. This is the same choice as
`AGENT_RUNTIME=fake`, and for the same reason: the whole product stays
demonstrable without credentials, and the evaluator sees the real code path.

The one thing it will not do is lie about it. Every simulated send sets
`channel_outputs.simulated`, readiness reports `simulated - no bot token
configured`, and the console and the run detail both say so. A message that
never left the building can never be mistaken for one that did.

## Decision 7: the send happens outside every transaction

Agent-to-agent delivery claims, acts, and settles in one transaction because its
effect is an insert. A channel send cannot: holding a transaction open across a
socket pins a database connection for the length of someone else's outage. So
one attempt is three phases — claim, send, settle — and a crash in the middle
leaves a lease that expires into the recovery sweep, with the consumed attempt
*not* refunded so a message that reliably kills its worker still reaches the
dead-letter state.

## Consequences

- A second channel is an addition behind `ChannelAdapter`, not a refactor.
- A Bot API change surfaces as a failing protocol test naming the documented
  behaviour, rather than as a runtime error in production.
- Splitting a long reply into several `sendMessage` calls is not atomic. If the
  third of four fails, the whole output is retried and the chat sees the first
  two twice. That is the honest cost of at-least-once delivery; the segment
  count is recorded so the situation is diagnosable.
- `channel_outputs` rows written before this milestone are left untouched
  (`available_at IS NULL`), so upgrading does not retroactively queue historical
  replies.

## Known limitations

1. **Never run against the live Bot API here** (see Decision 1).
2. **Media is described, not processed.** Attachment metadata is recorded;
   files are not downloaded. A caption is used as the message text.
3. **Edits are recorded and not re-run.** Bot API 10.2 delivers an edit as a
   separate update; re-running would answer a question asked once.
4. **One connection per workspace per channel**, which is what Telegram's
   one-webhook-per-bot model supports.
5. **Webhook registration needs a public HTTPS URL.** Local development uses the
   `poller` Compose profile instead; the two are mutually exclusive because
   Telegram refuses `getUpdates` while a webhook is set.
6. **The allowlist is per connection, not per command.** A chat is either
   allowed to use the bot or it is not.
