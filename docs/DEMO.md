# Yuno — the 6-minute demo

The single claim this demo is making:

> **Yuno owns orchestration, memory, scheduling, guardrails, messaging, and
> persistence. OpenClaw is a replaceable reasoning runtime behind a stable
> adapter, and Telegram is a replaceable channel behind another one.**

Everything below is arranged so that claim is *visible in the product* rather
than asserted in a slide.

---

## Before you start (2 minutes, once)

```bash
git clone <repo> && cd YunoAgentOrchestrator
pnpm run setup     # writes .env from .env.example
make up            # or: pnpm run up
```

`make up` builds the images, applies the migrations, seeds a demo workspace,
installs the Research Pipeline template, and connects the Telegram channel. Wait
for the API to report healthy, then open **http://localhost:8000/health/ready**
— all seven components should be listed.

> **No credentials are required.** With `TELEGRAM_BOT_TOKEN` empty the channel
> runs its *simulated* adapter: every reply is persisted, claimed, leased, and
> settled through the real delivery worker, and marked `simulated` so it can
> never be mistaken for a transmitted message. With `AGENT_RUNTIME=fake` the
> same is true of reasoning. The demo below works exactly as written with
> neither credential.

Open the console at **http://localhost:3000** and turn on **Demo mode** in the
top-right. It highlights the active node and narrates each run; it is
presentation only and changes nothing about execution.

---

## 1 · Dashboard — the system, live (45 seconds)

Open **/**.

Point at, in order:

- **Right now** — runs in flight, node states, delivery backlog, dead letters.
- **Workers and queues** — `worker` and `scheduler` alive, both queues at zero.
  A queue Redis could not be read shows `unknown`, never `0`; those look
  identical as a number and mean opposite things.
- **Platform status** — seven components. Only `database`, `redis`, and
  `migrations` can make the platform *not ready*. The runtime, the workers, and
  the channel are reported and never blocking, because a console that goes dark
  when the runtime does is useless at the exact moment somebody needs it.

> The panel updates over SSE, not a timer. Nothing polls; the numbers move when
> something happens.

---

## 2 · Workflow builder — the graph (45 seconds)

Open **/workflows**.

- The **template gallery** ships four complete examples. Each card says how many
  agents it will create and which it will reuse — installing never overwrites a
  persona somebody has tuned.
- Open **Research Pipeline** (installed by the seed). Walk the graph:
  `Question → Research Analyst → Technical Writer → Editorial Reviewer →
  Approved? → Send answer → Done`.
- Click the **needs work** edge back into research. Show `maxIterations: 3`.

> A reviewer that cannot send work back is not a reviewer. The loop is bounded
> in the published version, so a reviewer that never approves fails the run
> instead of running forever.

---

## 3 · Agents and channel binding (45 seconds)

Open **/agents** and then one agent.

- Persona, tool allowlist, per-turn tool budget, memory budget, guardrails.
- Note the writer's `prohibitedOutputPatterns` — an *enforced* rule, not a
  request in a prompt.

Open **/channels**.

- Telegram is connected and bound to `research-and-write`.
- There is no field to type a bot token into, and that is deliberate: the
  credential is server configuration and never travels through a browser.
- The **allowlist** is empty, meaning every chat — only sensible locally.

Optionally show the binding dropdown: choosing an *agent* instead of a workflow
publishes a one-agent workflow for it, so there is only ever one execution path.

---

## 4 · Send a message (90 seconds)

With no bot connected, post the update Telegram would post. In a terminal:

```bash
curl -s -X POST \
  "http://localhost:8000/integrations/telegram/webhook/$TELEGRAM_WEBHOOK_SECRET" \
  -H "Content-Type: application/json" \
  -H "X-Telegram-Bot-Api-Secret-Token: $TELEGRAM_WEBHOOK_SECRET" \
  -d '{"update_id":5001,"message":{"message_id":9001,"date":1770000000,
       "chat":{"id":424242,"type":"private"},
       "from":{"id":7,"is_bot":false,"first_name":"Ada","username":"ada"},
       "text":"Explain why durable queues matter"}}'
```

It answers `{"ok":true,"status":"accepted","runId":"..."}`.

**Now run the identical command again.** It answers:

```json
{"ok":true,"status":"duplicate","reason":"already_processed"}
```

> This is the property most worth pausing on. The deduplication key is
> Telegram's own `update_id`, and it is written **before** anything acts on the
> update. A key written after the run exists could not stop a retried webhook
> from starting a second run.

Switch to the dashboard and watch the run appear, move through its nodes, and
finish. Then open it.

*(With a real bot: message it directly instead. See
[Connecting a real bot](#connecting-a-real-bot) below.)*

---

## 5 · Run detail — the whole story (2 minutes)

Open the run from the dashboard.

With **Demo mode on**, the page reads top to bottom as a narrative:

| Panel | What to say |
| --- | --- |
| **Graph** | The active node pulses; every traversed edge animates. Note `researcher#1` and `writer#1` — the reviewer rejected the first draft and the bounded loop sent it back. |
| **Node executions** | Each is immutable. Click one for its exact input, output, attempts, and tokens. |
| **Channel output** | Written in the same transaction as the node that produced it, then sent separately by a worker. Attempt count, segment count, and `simulated` are all visible. |
| **Runtime** | Which runtime executed the turn, its version, latency, and the workspace digest — never the prompt itself. |
| **What happened** | The narrated reading. Every beat cites the sequence number of the event it came from. |
| **Event timeline** | The full durable log those beats were read from. Nothing in the narration is unverifiable. |

Reload the page. Everything is still there — the timeline is replayed from
PostgreSQL by sequence number, not held in the browser.

---

## 6 · Swap the runtime (60 seconds)

This is the architectural point, and it is one line of configuration.

```bash
# .env
AGENT_RUNTIME=openclaw
```

```bash
docker compose --env-file .env -f infra/compose.yaml up -d api worker
```

Run the *same* workflow with the *same* input. Then:

- **/health/ready** now reports `runtime: {"kind":"openclaw", ...}`.
- The run detail's **Runtime** panel names `openclaw`, its version, and the
  compiled workspace digest.
- Everything else is identical: the same graph, the same loop, the same memory,
  the same guardrails, the same delivery.

> No workflow, agent, or policy changed. The runtime is a port; OpenClaw is one
> implementation of it and the deterministic fake is another. The same is true
> of the channel — `SimulatedChannelAdapter` and `TelegramAdapter` sit behind
> one `ChannelAdapter`.

Set it back to `fake` and the platform returns to running without credentials.

---

## If you have 60 seconds more

**Guardrails are enforcement.** Send the writer something containing
`YUNO-SECRET-1234`. The run succeeds, the output is redacted, and
**/governance** records the decision with a content *hash* and a match count —
never the offending value.

**Failures are recoverable, not lost.** On **/channels**, a failed delivery
shows its attempt count and error. Replay it. Replay it again — the second says
`nothing was sent twice`, because the operation is idempotent on the server.

**PostgreSQL is the source of truth.** `docker compose restart redis`, or flush
it entirely. Agents, workflows, runs, messages, memories, schedules, and
deliveries are all still there; only queue latency is affected.

---

## Connecting a real bot

1. Message [@BotFather](https://t.me/BotFather), `/newbot`, copy the token.
2. In `.env`:
   ```
   TELEGRAM_BOT_TOKEN=<the token>
   TELEGRAM_WEBHOOK_SECRET=<any 1-256 chars from A-Za-z0-9_->
   TELEGRAM_ALLOWED_CHAT_IDS=<your chat id>     # strongly recommended
   ```
3. Restart: `docker compose --env-file .env -f infra/compose.yaml up -d`.

Then choose **one** of:

**Webhook** — needs a public HTTPS URL. With a tunnel:

```bash
cloudflared tunnel --url http://localhost:8000     # or: ngrok http 8000
# put the https URL in API_PUBLIC_URL, restart, then press
# "Register webhook" on /channels
```

**Long polling** — no public URL needed:

```bash
docker compose --env-file .env -f infra/compose.yaml --profile poller up -d
```

> Never both. Telegram refuses `getUpdates` while a webhook is registered; the
> poller deletes the webhook at startup for exactly this reason.

Message your bot. Try `/help`, `/workflows`, `/status`, and
`/run research-pipeline Explain why durable queues matter`.

---

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| Webhook answers `{"status":"ignored"}` | Path segment or header token did not match | Check `TELEGRAM_WEBHOOK_SECRET`; the endpoint deliberately does not say which |
| `{"status":"rejected","reason":"not_connected"}` | No channel connection | Press **Connect Telegram** on `/channels` |
| `{"reason":"chat_not_allowed"}` | Chat outside the allowlist | Add the chat id on `/channels`, or clear the list |
| Run stays `pending` | Worker not running | `/` shows `worker: down`; check `docker compose logs worker` |
| Replies stay `pending` | Delivery worker not running, or the sweep has not fired | Same as above; the sweep runs every 20s |
| Reply is `dead_letter` with "no destination" | Run started from the console, so there is no chat to answer | Expected — start it from Telegram |
| `/health/ready` is 503 | PostgreSQL, Redis, or the schema | The failing component is named in the response |
| Bot API errors after a Telegram release | Contract drift | See the re-verification steps in `apps/api/yuno/channels/telegram/README.md` |

---

## Known limitations

Stated plainly, because a demo that hides them is worse than one that does not.

- **The Telegram integration has never run against the live Bot API here.** No
  token was available and none was invented. It is verified against the pinned
  documented contract and a fake Bot API server over real HTTP.
- **The OpenClaw adapter has never executed a turn against a real model.** Same
  reason; `tests/runtimes/test_openclaw_live.py` exists for when a credentialed
  gateway is available.
- **Splitting a long reply is not atomic.** A four-part message that fails on
  part three is retried whole, and the chat sees the first two twice.
- **Media is described, not processed.** Attachment metadata is recorded;
  nothing is downloaded.
- **Edits are recorded and not re-run**, so an edit does not produce a second
  answer to a question asked once.
- **Auth is local-admin.** Every request resolves to one seeded workspace. The
  data model is scoped throughout; only the resolver would change.
