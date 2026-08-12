# Telegram Bot API — the pinned wire contract

**Pinned to Bot API 10.2, released 14 July 2026.**

Everything here was read from `https://core.telegram.org/bots/api`, not recalled.
The distinction matters: several of the forms this integration uses replaced
older ones that still appear in most examples on the internet.

If you are changing this integration, re-verify the tables below first. The
[re-verification procedure](#re-verifying-against-a-newer-bot-api) at the end
says how.

---

## Layers

| Module | Owns | Knows about |
| --- | --- | --- |
| `protocol.py` | Payload shapes, escaping, splitting, error classification | Telegram's JSON. No sockets. |
| `client.py` | HTTP, timeouts, status codes | `httpx`, and the token |
| `adapter.py` | The `ChannelAdapter` the platform depends on | The two above |
| `poller.py` | Long polling for local development | The adapter and the shared ingress |

Nothing outside `yuno/channels/telegram/` imports any of this. The platform
depends on `yuno.channels.base`.

---

## Outbound: `sendMessage`

| Field | Value we send | Why |
| --- | --- | --- |
| `chat_id` | `channel_outputs.destination` | Resolved by the workflow's channel node |
| `text` | HTML-escaped, then split | 1–4096 chars **after entities parsing** |
| `parse_mode` | `HTML` | Three characters to escape (`& < >`) rather than eighteen |
| `link_preview_options` | `{"is_disabled": true}` | Replaces `disable_web_page_preview` |
| `reply_parameters` | `{message_id, allow_sending_without_reply: true}` | Replaces `reply_to_message_id`. The original may have been deleted by the time the agent answers |

**Escape before splitting.** The 4096 limit applies after parsing, so splitting
first can produce a segment that fits as source and overflows once every `&` has
become `&amp;`. `tests/unit/test_telegram_adapter.py` covers exactly this.

**Splitting is not atomic.** A four-part reply is four API calls. If the third
fails the whole output is retried and the chat sees the first two twice. That is
the cost of at-least-once delivery; `channel_outputs.segments` records what
happened.

---

## Inbound: the `Update` object

Telegram guarantees **at most one** optional field is present per update, so
normalisation is a search for the populated member rather than a merge.

Subscribed (via `allowed_updates` on `setWebhook`):

- `message`
- `edited_message`

Recorded as `ignored` if they arrive anyway: everything else — reactions, member
changes, poll answers, channel posts, chat boosts.

| Source | Mapped to |
| --- | --- |
| `message.text` or `message.caption` | `InboundMessage.text` |
| `message.chat.id` | `chat_id` (string: Telegram ids exceed 32 bits) |
| `message.from.username`, else first/last name, else chat title | `sender` |
| `message.document` / `photo` / `voice` / `audio` / `video` / … | `attachments` (metadata only, never downloaded) |
| Leading `/command@botname args` | `command`, `arguments` |

The `@botname` suffix is how Telegram addresses one bot in a group containing
several. It is stripped, so `/run@yuno_bot x` and `/run x` behave identically.

---

## Errors

Every failure is `{"ok": false, "error_code": N, "description": "...",
"parameters": {...}}`. Telegram answers a refused request with an HTTP 4xx *and*
`ok: false`, so **the envelope is the authority** and the status code only breaks
ties.

| Condition | Mapped to | Retryable |
| --- | --- | --- |
| `429` | `ChannelUnavailable` | yes, honouring `parameters.retry_after` |
| `5xx` | `ChannelUnavailable` | yes |
| `401`/`403` mentioning the bot token | `ChannelRejected` | no — a configuration fault |
| "bot was blocked by the user" | `ChannelRejected` | no |
| "chat not found", "bot was kicked", "user is deactivated" | `ChannelRejected` | no |
| "message is too long" | `ChannelRejected` | no |
| other `400`/`403`/`404` | `ChannelRejected` | no |
| transport failure, timeout | `ChannelUnavailable` | yes |

`retry_after` lives **inside `parameters`** — not at the top level, and not in
an HTTP header. Obeying it is the difference between recovering from a rate
limit and being throttled harder.

---

## Webhook

```
POST /integrations/telegram/webhook/{path_secret}
X-Telegram-Bot-Api-Secret-Token: <TELEGRAM_WEBHOOK_SECRET>
```

- Registered with `setWebhook(url, secret_token, allowed_updates,
  drop_pending_updates)`.
- `secret_token` is 1–256 characters from `A-Z a-z 0-9 _ -`.
- Telegram accepts **HTTPS only**, on ports 443, 80, 88, or 8443.
- Both secrets are compared with `hmac.compare_digest`. A plain `==` returns as
  soon as it finds a difference, and how long that takes leaks how much of the
  secret was right.
- The endpoint **always answers 200**. Telegram retries anything else, and
  retrying is precisely wrong for every failure it can produce: a malformed
  update will be malformed next time, and a duplicate has already been handled.
- An unauthorised call is recorded nowhere and answered identically to a
  malformed one. Reporting *why* it was refused would turn the endpoint into an
  oracle for guessing the secret.

## Long polling

`getUpdates` **will not work while a webhook is registered** — Telegram returns
409. The poller therefore deletes the webhook at startup as a deliberate action
rather than discovering the conflict one failed poll at a time.

The cursor lives in `channel_connections.poll_offset` in PostgreSQL and only
advances after the batch has been committed, so a crash mid-batch re-reads
updates the ledger discards.

---

## Secrets

Telegram puts the bot token in the **URL path**:

```
https://api.telegram.org/bot<TOKEN>/sendMessage
```

So logging a request URL leaks the credential. `mask_token()` is applied to
every string that could reach a log, including `httpx` exception messages, which
embed the full URL. `tests/unit/test_telegram_adapter.py` asserts a transport
failure never carries the token.

`mask_webhook_url()` separately masks the secret path segment before it is
stored on the connection or returned by the API.

---

## Re-verifying against a newer Bot API

1. Read the changelog at `https://core.telegram.org/bots/api-changelog`.
2. Check the six rows in the table in
   [ADR 0002](../../../../../docs/adr/0002-telegram-channel-integration.md)
   under "Decision 1" — those are the forms most likely to move.
3. Update `BOT_API_VERSION` in `protocol.py`.
4. Run `pytest tests/unit/test_telegram_protocol.py tests/unit/test_telegram_adapter.py`.
   Those tests assert the *documented* behaviour, so a genuine API change fails
   them rather than passing silently.
5. Update the tables above and the ADR.
