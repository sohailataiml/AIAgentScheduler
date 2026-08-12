# Yuno — AI Agent Orchestration Platform

Yuno lets you define persistent agents, give them personality, tools, memory,
schedules, and guardrails, connect them in workflows, and drive them from a web
UI and Telegram. Yuno owns orchestration, durable state, policy, delivery, and
observability; agent execution runs behind the `AgentRuntime` port.

The authoritative specifications are [ARCHITECTURE.md](ARCHITECTURE.md) (system
behaviour and boundaries) and [IMPLEMENTATION.md](IMPLEMENTATION.md) (build
order and delivery criteria).

## Current status

| Milestone | Scope | State |
|---|---|---|
| M0 | Monorepo skeleton, Compose infrastructure, health endpoints, quality gates, CI | delivered |
| M1 | Agents, persistence, fake runtime, async test turns, reconnectable SSE | delivered |
| M2 | Workflow editor, versioned graphs, and the execution engine | delivered |
| M3 | Durable messaging, scheduling, conversation memory, guardrail pipeline | delivered |
| M4 | OpenClaw runtime adapter, tool registry and bridge | delivered |
| M5 | Telegram channel, operations console, templates, demo | delivered |

**New here? Read [docs/DEMO.md](docs/DEMO.md).** It is a six-minute guided tour
that needs no credentials.

What works today, end to end: define agents, connect them on a React Flow
canvas with routers, merges, and bounded revision loops, publish an immutable
version, run it, watch every node and edge decision arrive over SSE, and reload
the finished run — including each loop iteration's own output — from
PostgreSQL. A Telegram message starts that same workflow and gets its answer
back. Agents send each other durable messages; schedules fire on cron, a fixed
interval, or a single moment; a conversation keeps a bounded rolling summary;
and five guardrail checkpoints block or redact around every turn. Duplicate job
delivery, concurrent claims, stale workers, expired leases, retry backoff, run
deadlines, cancellation, `Idempotency-Key` replay, exactly-once schedule firing,
duplicate webhook suppression, and at-least-once delivery with idempotent
effects are all covered by integration tests against a real PostgreSQL and
Redis, plus a Playwright critical path against the running stack.

**Two ports, two implementations each.** `AGENT_RUNTIME` selects `fake` (a
deterministic in-process adapter) or `openclaw` (a real gateway pinned to
`2026.6.34`). The channel adapter is selected by whether `TELEGRAM_BOT_TOKEN` is
set: with a token it talks to the Bot API, without one it *simulates* — every
reply is still persisted, claimed, leased, retried, and settled through the real
delivery worker, and marked `simulated` so it can never be mistaken for a
transmitted message. Either port being down degrades that port and nothing else;
CRUD and run history stay available.

`OPENCLAW_TRANSPORT=cli` is refused rather than silently downgraded — only the
HTTP gateway transport ships.

## Requirements

- Docker with Compose v2 (the only requirement for running the stack)
- For local development outside containers: Node.js 22+, pnpm 9, Python 3.12

## Quick start

```bash
make setup     # or: pnpm run setup   — creates .env, the Python venv, and installs deps
make up        # or: pnpm run up      — the whole stack, migrated and seeded
```

`make up` is the entire setup. It brings up PostgreSQL and Redis, waits for both
to be healthy, runs the migrations to completion in a one-shot container, seeds
a demo workspace (two agents, two published workflows, the Research Pipeline
template, and a connected Telegram channel), and only then starts the API,
worker, scheduler, and web app. There is no manual SQL and no second step.

Then open **http://localhost:3000**. No credentials are required: with
`AGENT_RUNTIME=fake` and no bot token, the whole product is demonstrable.

`make seed` re-runs the seed on demand; it is idempotent, so an agent or a
published workflow that already exists is left exactly as it is.

Then open:

| URL | What it is |
|---|---|
| <http://localhost:3000> | Live operations dashboard and platform health |
| <http://localhost:3000/workflows> | Templates, workflow canvas, validation, publish |
| <http://localhost:3000/runs> | Run history, live graph overlay, event timeline |
| <http://localhost:3000/agents> | Agent list, editor, memory, and test console |
| <http://localhost:3000/channels> | Telegram connection, inbound ledger, delivery queue |
| <http://localhost:3000/messages> | Durable agent messages and failed deliveries |
| <http://localhost:3000/governance> | Schedules, firings, summaries, guardrail decisions |
| <http://localhost:8000/health/live> | Liveness probe |
| <http://localhost:8000/health/ready> | Readiness: database, Redis, migrations, runtime, workers, channel |
| <http://localhost:8000/docs> | OpenAPI explorer |
| <http://localhost:8000/metrics> | Prometheus exposition |

`make down` stops the stack and keeps the volumes.

## Architecture

```mermaid
flowchart TB
    subgraph clients["Clients"]
        Web["Next.js console"]
        TG["Telegram"]
    end

    subgraph plane["Control plane — FastAPI"]
        REST["REST + SSE"]
        Hook["Webhook ingress"]
    end

    subgraph durable["Durable state"]
        PG[("PostgreSQL<br/>source of truth")]
        Redis[("Redis<br/>queues + wake-ups")]
    end

    subgraph workers["ARQ workers"]
        Exec["Workflow executor"]
        Deliver["Message delivery"]
        Send["Channel delivery"]
        Cron["Scheduler + sweeps"]
    end

    subgraph ports["Ports"]
        RT["AgentRuntime"]
        CH["ChannelAdapter"]
    end

    Web -->|"REST + SSE"| REST
    TG -->|"webhook / long poll"| Hook
    REST --> PG
    Hook --> PG
    PG --> Redis
    Redis --> workers
    workers --> PG
    Exec --> RT
    Send --> CH
    RT --> Fake["fake"] & OC["openclaw"]
    CH --> Sim["simulated"] & Bot["Telegram Bot API"]
    PG -->|"replay by sequence"| REST
```

Redis is never a system of record. Deleting it loses queue latency and nothing
else: every run, message, memory, schedule occurrence, guardrail decision, and
delivery attempt lives in PostgreSQL.

### One message, end to end

```mermaid
sequenceDiagram
    autonumber
    participant TG as Telegram
    participant API as FastAPI
    participant PG as PostgreSQL
    participant W as Worker
    participant RT as Runtime

    TG->>API: POST /integrations/telegram/webhook/{secret}
    API->>API: constant-time compare of path + header secrets
    API->>PG: INSERT channel_updates ON CONFLICT DO NOTHING
    Note over API,PG: a replay loses here and creates nothing
    API->>API: ingress guardrail (allowlist, size, edits)
    API->>PG: INSERT workflow_run + trigger node (one txn)
    API-->>TG: 200 {"status":"accepted"}
    API->>W: enqueue, after commit

    loop each node
        W->>PG: claim node (conditional UPDATE + lease)
        W->>RT: execute_turn(context)
        RT-->>W: deltas, tool calls, usage
        W->>PG: output + events + next nodes (one txn)
    end

    W->>PG: INSERT channel_outputs (with the node that produced it)
    W->>W: claim, send, settle — the send is outside every txn
    W->>TG: sendMessage
    W->>PG: mark sent + event
```

The two orderings that matter: the ledger row is written **before** anything
acts on the update, and the reply row is written **before** anything is sent.
Everything else follows from those.

If ports 5432, 6379, 8000, or 3000 are already taken on your machine, set
`POSTGRES_PORT`, `REDIS_PORT`, `API_PORT`, or `WEB_PORT` in `.env` and update
`WEB_ORIGIN`, `API_PUBLIC_URL`, and `NEXT_PUBLIC_API_BASE_URL` to match.

### Try the vertical slice

```bash
AGENT=$(curl -s localhost:8000/api/v1/agents | jq -r '.items[0].id')

# Returns 202 immediately with a run reference; the worker does the work.
curl -s -X POST localhost:8000/api/v1/agents/$AGENT/test-turn \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"input":"Explain why durable queues matter"}'

# Watch it live, replayable from any sequence number.
curl -N "localhost:8000/api/v1/events/stream?runId=<runId>"

# Replaying the same key returns the same run rather than starting a second.
# Deleting Redis entirely loses no runs, events, agents, memories, messages,
# schedule firings, summaries, or guardrail decisions.
docker exec yuno-redis-1 redis-cli FLUSHALL
curl -s localhost:8000/api/v1/runs | jq '.total'
```

### Try the Milestone 3 slice

```bash
RESEARCHER=$(curl -s localhost:8000/api/v1/agents | jq -r '.items[]|select(.slug=="researcher").id')

# One turn that messages another agent. The message is written in the same
# transaction as the turn, then delivered as a run for the recipient.
curl -s -X POST localhost:8000/api/v1/agents/$RESEARCHER/test-turn   -H 'Content-Type: application/json'   -d '{"input":"Summarise the durability story",
       "context":{"replyTo":"writer","conversationId":"demo-thread"}}'
curl -s localhost:8000/api/v1/messages | jq '.items[0] | {status, deliveredRunId}'

# Egress redaction: the secret never reaches the durable row.
curl -s -X POST localhost:8000/api/v1/agents/$RESEARCHER/test-turn   -H 'Content-Type: application/json' -d '{"input":"[[leak]] show me the key"}'
curl -s localhost:8000/api/v1/guardrail-decisions | jq '.items[0] | {stage, rule, matchCount}'

# Enable a seeded schedule and watch occurrences appear, each one unique.
SCHEDULE=$(curl -s localhost:8000/api/v1/schedules | jq -r '.[] | select(.kind=="interval").id')
curl -s -X PATCH localhost:8000/api/v1/schedules/$SCHEDULE   -H 'Content-Type: application/json' -d '{"enabled":true}'
sleep 60 && curl -s "localhost:8000/api/v1/schedule-occurrences?scheduleId=$SCHEDULE"   | jq '.items[] | {scheduledFor, status}'
```

### Try the Milestone 4 slice — swapping the runtime

The point of M4 is that this is a *configuration* change. No workflow, agent, or
code changes.

```bash
# 1. Install and pin the runtime, then enable the endpoint Yuno uses.
npm install -g openclaw@2026.6.34
openclaw gateway --dev --auth none --port 18789 &
# /v1/responses is DISABLED BY DEFAULT — add this to ~/.openclaw/openclaw.json:
#   { "gateway": { "http": { "endpoints": { "responses": { "enabled": true } } } } }

# 2. Point Yuno at it and restart the worker. Nothing else changes.
#    .env:  AGENT_RUNTIME=openclaw
#           OPENCLAW_BASE_URL=http://host.docker.internal:18789
docker compose --env-file .env -f infra/compose.yaml up -d worker api

# 3. Readiness names the runtime and its health.
curl -s localhost:8000/health/ready | jq '.components[] | select(.name=="runtime")'

# 4. Run the *same* seeded workflow. Same graph, same events, same durable rows.
curl -s -X POST localhost:8000/api/v1/agents/$AGENT/test-turn   -H 'Content-Type: application/json' -d '{"input":"Explain durability"}'

# 5. Switch back. Again, only the one variable.
#    .env:  AGENT_RUNTIME=fake
docker compose --env-file .env -f infra/compose.yaml up -d worker api
```

A gateway that is down, unauthenticated, or has the endpoint switched off shows
up as a *degraded* runtime component — CRUD, run history, and the UI stay up.

The reproducible proof that both runtimes behave identically is
`apps/api/tests/integration/test_runtime_switching.py`, which runs the same
turns through the real execution engine on each runtime and asserts the same
durable events, memory, and guardrail behaviour.

### Windows

`make` is usually unavailable on Windows. Every target has an identical pnpm
script — use `pnpm run setup`, `pnpm run up`, `pnpm run test`, and so on. The
Makefile lists the matching script next to each target.

## Commands

| Make | pnpm | Purpose |
|---|---|---|
| `make setup` | `pnpm run setup` | Create `.env`, the API virtualenv, and install dependencies |
| `make up` | `pnpm run up` | Build and start the full stack |
| `make down` | `pnpm run down` | Stop services, keep volumes |
| `make migrate` | `pnpm run migrate` | Apply Alembic migrations |
| `make test` | `pnpm run test` | Backend and frontend tests |
| `make lint` | `pnpm run lint` | Ruff, ESLint, Prettier |
| `make typecheck` | `pnpm run typecheck` | mypy and tsc |
| `make build` | `pnpm run build` | Production builds |
| `make contracts` | `pnpm run contracts` | Regenerate the TypeScript API contract |
| `make e2e` | `pnpm run e2e` | Playwright critical path (needs a running stack) |

## Repository layout

```text
apps/
  api/          FastAPI control plane, ARQ workers, Alembic migrations, tests
    yuno/
      api/      routes, middleware, problem-details errors
      core/     configuration, logging, ids, errors, Redis
      db/       declarative base, session/unit-of-work, models, repositories
      runtimes/ AgentRuntime port, registry, adapters (fake now, OpenClaw at M4)
      domain/   enums, state machines, policies, workflow graph and validation
      services/ application services, graph advancement, node handlers
      workers/  ARQ entry points and job functions
  web/          Next.js console (App Router, TypeScript strict, Vitest)
packages/
  contracts/    OpenAPI document plus generated TypeScript types
infra/
  compose.yaml  local stack
  docker/       API and web images
scripts/        cross-platform developer scripts
```

## Workflow semantics

A published version is an immutable directed graph of six node types: `trigger`,
`agent`, `router`, `merge`, `telegram_output`, and `end`. Publishing validates
it; a draft may be saved in any state but only a valid graph becomes a version.

* **Routing.** A router picks outgoing edges by evaluating deterministic
  restricted-JSON-path conditions (`$.output.data.decision eq reject`) against
  the source node's result. `otherwise` is the default branch.
* **Parallel branches and merges.** A node with several outgoing edges fans out.
  A `merge` waits for every inbound branch it can still hear from, then combines
  outputs by source node.
* **Dead paths.** A branch a router declined is recorded as `skipped` and
  propagated, so a downstream merge stops waiting instead of hanging. A branch a
  bounded loop can still revive is *not* eliminated.
* **Bounded feedback loops.** A cycle is legal only when a feedback edge inside
  it declares `maxIterations` (platform ceiling 10), the edge is conditional,
  and the loop has an exit. Re-entering increments a durable per-loop counter;
  exceeding it fails the run with `workflow_iteration_limit`.
* **Iterations are not retries.** Re-entering a node through a feedback edge
  creates a *new* immutable execution at `(run, nodeKey, iteration + 1)`; the
  rejected draft is preserved. A runtime failure retries the *same* execution,
  incrementing `attempt` and leaving `iteration` alone.
* **Global bounds.** `maxNodeExecutions` is a counter decremented atomically as
  executions are created; `maxRunSeconds` becomes the run deadline, enforced
  both when a node starts and by a sweeper.

## How one turn actually runs

```text
POST /workflows/{id}/runs      (or /agents/{id}/test-turn)
  └─ one transaction: workflow_runs + run_nodes + run.created + node.queued
  └─ commit, then enqueue execute_run_node(run_node_id)      ← never before commit
  └─ 202 Accepted

worker: execute_run_node
  1. claim   UPDATE run_nodes SET status='running', lease_token=… 
             WHERE id=… AND status IN ('queued','retry_wait') AND available_at<=now()
             → 0 rows means terminal, claimed, or backing off: the job is a no-op
  2. run     stream the turn from AgentRuntime, no transaction held open,
             coalesced runtime.delta events, lease renewed by heartbeat
  3. settle  UPDATE … WHERE status='running' AND lease_token=<mine>
             output + memory writes + node.succeeded + edge resolutions +
             the node executions that just became ready + derived run status,
             all in one transaction. A lost lease matches 0 rows and is
             discarded, so a stale worker can never commit late.
```

Committing the node's output together with the downstream readiness decision is
what makes a crash between them impossible: either the node succeeded and its
successors exist, or neither happened.

Recovery closes what at-least-once cannot: `recover_expired_leases` returns
abandoned nodes to the queue, `recover_unenqueued_work` finds rows the enqueue
never reached, `requeue_due_retries` releases nodes whose backoff elapsed, and
`enforce_run_deadlines` times out runs past `maxRunSeconds`.

## The runtime port

Yuno owns orchestration; a runtime owns reasoning. Everything above the port —
the workflow engine, scheduler, messaging, memory, guardrails — is written
against one interface and has no idea which runtime is behind it.

```python
class AgentRuntime(Protocol):
    async def health(self) -> RuntimeHealth: ...
    def execute_turn(self, request: RuntimeContext) -> AsyncIterator[RuntimeEvent]: ...
    async def cancel(self, execution_id: str) -> None: ...
```

`RuntimeContext` is the immutable, complete description of one turn: identity,
persona, the memory the platform selected, the tools it permits, the guardrail
limits, the cost budget, and the trace. A runtime receives that and returns
normalised events. It never writes to the database, never schedules work, never
delivers a message, and never decides whether it may use a tool.

Two runtimes ship, selected by `AGENT_RUNTIME` alone:

| | `fake` | `openclaw` |
|---|---|---|
| What it is | deterministic in-process adapter | a real OpenClaw gateway, pinned `2026.6.34` |
| Streaming | yes | yes, over SSE |
| Used for | tests, CI, and a demo with no credentials | real reasoning |

Both are held to the same `AgentRuntimeContract` test suite, so "interchangeable"
is an assertion the build checks rather than a claim in a document.

### OpenClaw integration

The adapter speaks OpenClaw's `POST /v1/responses` endpoint. Per-turn, it:

1. **compiles a workspace** — `SOUL.md` (persona and limits), `AGENTS.md` (how
   to conduct *this* turn), `MEMORY.md` (what the platform chose to recall), and
   `TOOLS.md` — deterministically, from the context alone. Same context in,
   byte-identical artifacts and the same SHA-256 digest out.
2. **sends them as `instructions`**, which OpenClaw merges into the system
   prompt. They are *not* written into an OpenClaw workspace directory: the
   platform owns memory, and a file on the gateway's disk would be a second
   place for it to live. See
   [ADR 0001](docs/adr/0001-openclaw-runtime-integration.md).
3. **streams the answer back** as `text_delta` events, so the run monitor is
   live exactly as it is with the fake runtime.
4. **runs tools through the platform**, never itself.

The exact wire contract — request fields, SSE event names, error codes, and the
limitations of this build — is recorded in
[`apps/api/yuno/runtimes/openclaw/README.md`](apps/api/yuno/runtimes/openclaw/README.md),
read out of the installed package rather than from the web.

> **The `/v1/responses` endpoint is disabled by default in OpenClaw.** Set
> `gateway.http.endpoints.responses.enabled = true` in `~/.openclaw/openclaw.json`
> or a healthy gateway will still answer `404`. Yuno reports that distinctly, with
> the setting named in the error.

### Tools

A tool is a platform capability. The runtime may ask; only the platform decides.

```text
runtime → ToolBridge → tool registry → tool
```

The bridge re-checks the agent's allowlist and per-turn budget through the
existing guardrail pipeline *before* the registry is reached, so a runtime that
asks for a tool it was never offered is refused rather than obeyed. Refusals are
distinguishable from failures, so a model retries the second and not the first.

Three tools ship, and all three are real — there is deliberately no stub that
pretends to search the web:

| Tool | What it does |
|---|---|
| `memory_search` | searches the agent's own durable memory |
| `current_time` | the current instant, optionally in an IANA timezone |
| `calculator` | exact arithmetic, evaluated by AST walk rather than `eval` |

## The channel port

The same shape as the runtime port, for the same reason: the platform depends on
`yuno.channels.base`, never on Telegram.

```python
class ChannelAdapter(Protocol):
    @property
    def channel(self) -> str: ...
    async def health(self) -> ChannelHealth: ...
    async def send(self, message: OutboundMessage) -> SendResult: ...
    async def signal_activity(self, chat_id: str) -> None: ...
```

Which implementation runs is decided by one thing — whether `TELEGRAM_BOT_TOKEN`
is set. There is no third setting to get wrong and no way to ask for the
simulator while a real bot is configured.

**Telegram is a client of the platform, not a path through it.** An inbound
message takes exactly the route a console click takes:

```
Telegram update
   -> recorded in `channel_updates`, keyed by Telegram's own `update_id`
   -> ingress guardrail: allowlist, size, edit and empty-message handling
   -> WorkflowService.start_run   <- the same call the REST API makes
   -> the executor, unchanged
```

Recording comes *first*, with `ON CONFLICT DO NOTHING`. That ordering is the
deduplication guarantee: a key written after the run exists could not stop a
retried webhook from starting a second run. Refused updates are recorded too, so
"nobody messaged the bot" and "everybody did and the allowlist refused them" are
distinguishable.

Outbound is the mirror image. A `channel_outputs` row is written in the same
transaction as the node that produced it; the send happens afterwards, from a
worker, in three phases:

```
txn: claim (conditional UPDATE, take a lease, count the attempt)
---- no transaction: the network call ----
txn: settle (sent | retry_wait | dead_letter) + event
```

The seam is deliberate. Agent-to-agent delivery can claim, act, and settle in one
transaction because its effect is an insert; a channel send cannot, because
holding a transaction open across a socket pins a database connection for the
length of someone else's outage. A crash between phases leaves a lease that
expires into the recovery sweep, and the consumed attempt is *not* refunded — so
a message that reliably kills its worker reaches the dead-letter state where an
operator can see it, rather than cycling forever.

Telegram's own `retry_after` beats the platform's backoff curve when it is
given, capped at 900 seconds. Undercutting a stated rate-limit delay only earns
a longer one.

Assigning an *agent* to a channel rather than a workflow publishes a one-agent
workflow (`trigger → agent → reply → end`) and binds that, so there is exactly
one execution path and the graph stays visible in the editor.

The pinned wire contract is
[`apps/api/yuno/channels/telegram/README.md`](apps/api/yuno/channels/telegram/README.md);
the decisions are [ADR 0002](docs/adr/0002-telegram-channel-integration.md).

## Durable messaging

An agent message is written in the *same transaction* as the node execution that
sent it. There is no instant at which a turn has succeeded but its messages do
not exist, and none at which a message exists for a turn that rolled back.

```text
turn settles      one transaction: node output + agent_messages + outbox_messages
                  + node.succeeded + graph advancement
  └─ commit, then enqueue deliver_message(outbox_id)   ← never before commit

worker: deliver_message
  1. claim    UPDATE outbox_messages SET status='leased', lease_owner=…
              WHERE id=… AND status IN ('pending','retry_wait') AND available_at<=now()
  2. deliver  UPDATE agent_messages SET status='delivered'
              WHERE id=… AND status='pending'          ← takes the row lock first
              0 rows means someone else delivered it: create nothing
              otherwise insert the recipient's run + node in the same transaction
  3. settle   status='delivered', or 'retry_wait' with a backoff, or 'dead_letter'
```

The lease reduces duplicate *work*; the conditional `pending -> delivered`
transition is what makes duplicate work *harmless*. A second worker blocks on
the row lock, then matches zero rows and creates nothing.

Attempts are counted in PostgreSQL, not in the queue. When they are exhausted
the message is dead-lettered with a snapshot of what failed, and `POST
/dead-letters/{id}/replay` returns it to the outbox with a fresh attempt count.
Replay is itself idempotent: the dead letter is claimed conditionally, so a
second replay reports `replayed: false` rather than delivering twice.

## Scheduling

Firing is split so that neither half has to be clever.

* **Planning** decides which instants a schedule owes and writes one
  `schedule_occurrences` row per instant. The unique constraint on
  `(schedule_id, scheduled_for)` is the exactly-once guarantee: two pollers
  computing the same minute produce one row, and a restarted scheduler that
  replans the same window inserts nothing.
* **Firing** claims one occurrence with a conditional UPDATE — which also names
  `scheduled_for <= now()`, so a lookahead occurrence cannot fire early — and
  starts the run in the same transaction as the settle.

Three kinds are supported: `cron` (five fields plus an IANA timezone),
`interval` (floored at 30s), and `one_shot` (which disables itself once it has
produced its occurrence). A schedule targets either an agent test turn or a
published workflow.

One overdue instant is not a misfire: a poller that runs every fifteen seconds
always picks a firing up slightly late, and that must still fire. A *missed
window* is two or more overdue instants, which can only mean the platform was
down. Then the misfire policy decides — `fire_once` runs the most recent and
drops the rest, `skip` runs none — and the dropped instants are still recorded
as `skipped`, because "we deliberately did not run this" is only answerable if
it was written down.

## Memory and rolling summaries

A turn's memory comes from three places with separate budgets, so a chatty
conversation cannot crowd out a pinned instruction and a large fact base cannot
crowd out what was just said:

1. the conversation's rolling summary;
2. durable memories — facts, instructions, operator notes — ranked pinned,
   important, recent;
3. the recent working-memory window of this conversation, in the order it
   happened.

A conversation is identified by `conversationId` in a run's input context, so a
workflow run, an agent test turn, and a delivered message all say it the same
way. Each turn appends both sides to the thread as `working` memory.

Summarisation is a **platform** concern, not a runtime one: a long conversation
must cost a bounded amount of context, and that guarantee cannot depend on
whether an agent runtime is reachable. The summariser is therefore deterministic
and extractive — it keeps the newest entries verbatim, states how many older
ones it stands for, and deletes what it folded, all in one transaction. Nothing
in a summary was invented. An agent that wants a written recap can still store
one as a `summary` memory; this is the floor, not the ceiling.

## Guardrails

Five checkpoints, each the last place a particular class of problem can be
caught:

| Stage | What it protects |
|---|---|
| `ingress` | untrusted input, bounded before it becomes a row |
| `pre_runtime` | the *assembled* prompt — retrieval can push a legal input over the limit |
| `tool_request` | the allowlist and the per-turn call budget, re-checked at call time |
| `message_request` | the recipient, before anything reaches the outbox |
| `egress` | prohibited patterns and secret shapes, before the text is persisted |

Guardrails are enforcement, not prompting. Secret shapes are always redacted
rather than blocked — destroying a useful answer helps nobody and the secret is
gone either way — while operator-configured patterns honour `onProhibitedOutput`.

A `guardrail_decisions` row records the stage, the rule, a match count, and a
SHA-256 of the content. It never stores the offending value, so the audit trail
cannot become the leak. Only non-permitted outcomes are recorded: writing a row
for every allowed turn would bury the handful that matter.

## Architectural rules that the code enforces

- **PostgreSQL is the source of truth.** Redis carries queues, leases, rate
  counters, and SSE wake-ups only; deleting it loses no business state.
- **The runtime is behind a port.** Nothing outside `yuno/runtimes/` imports a
  runtime-specific type. Adapters raise only `RuntimeUnavailable`,
  `RuntimeTimeout`, `RuntimeRejected`, or `RuntimeProtocolError`.
- **Events are persisted before they are broadcast.** SSE replay is served from
  PostgreSQL sequence numbers; Redis only wakes stream handlers.
- **Effects are guarded independently of leases.** A lease reduces duplicate
  work; the conditional state transition beneath it is what makes duplicate work
  harmless. Every at-least-once path has both.
- **No secrets in source, events, logs, or fixtures.** The log pipeline redacts
  secret-shaped fields, and `.env` is never committed.

## Generated API contract

`packages/contracts/openapi.json` and `packages/contracts/src/generated/api.ts`
are produced from the FastAPI schema and committed, so a clean checkout
type-checks without Python. Regenerate with `make contracts`; CI runs
`node scripts/generate-contracts.mjs --check` and fails on drift.

## Testing

- Unit tests never touch infrastructure.
- Integration tests are marked `@pytest.mark.integration` and need
  `TEST_DATABASE_URL` and `TEST_REDIS_URL`. CI always sets both, so they never
  silently skip. They build the schema by running the real migrations, so
  "migrations apply to an empty database" is checked on every run.
- Run them locally with:

  ```bash
  docker exec yuno-postgres-1 psql -U yuno -d postgres -c 'CREATE DATABASE yuno_test OWNER yuno;'
  TEST_DATABASE_URL=postgresql+asyncpg://yuno:yuno@localhost:5432/yuno_test \
  TEST_REDIS_URL=redis://localhost:6379/15 \
    node scripts/py.mjs -m pytest
  ```

- The `AgentRuntime` contract suite in `apps/api/tests/runtimes/contract.py` is
  shared, and **both** adapters run it: `test_fake_runtime.py` and
  `test_openclaw_contract.py`. One set of expectations, two runtimes.
- The OpenClaw adapter is tested against an `httpx.MockTransport` double
  speaking the pinned wire contract, which buys deterministic failure paths in
  CI with no credentials and no model spend. A live gateway is covered by an
  opt-in smoke test:

  ```bash
  OPENCLAW_LIVE_BASE_URL=http://127.0.0.1:18789     node scripts/py.mjs -m pytest tests/runtimes/test_openclaw_live.py -v
  ```
- Playwright drives the real stack rather than mocks. Start it first, then:

  ```bash
  make up && make seed
  pnpm run e2e
  ```

### Windows and OneDrive

If this repository lives inside a OneDrive folder, files can exist as
cloud-only placeholders (a `ReparsePoint` attribute). Docker's BuildKit cannot
stream those and fails with `invalid file request <path>`, and `next build` can
fail with `EINVAL: readlink`. Materialise them once with:

`-LiteralPath` matters: several routes are dynamic segments such as
`app/runs/[runId]/page.tsx`, and without it PowerShell reads the brackets as a
wildcard and silently skips exactly the files most likely to be new.

```powershell
Get-ChildItem -Recurse -Force -File . |
  Where-Object {
    $_.FullName -notmatch '\\(\.git|node_modules|\.venv|\.next|__pycache__)\\' -and
    ($_.Attributes -band 0x400)
  } |
  ForEach-Object {
    $b = [IO.File]::ReadAllBytes($_.FullName); $t = [IO.Path]::GetTempFileName()
    [IO.File]::WriteAllBytes($t, $b)
    Remove-Item -LiteralPath $_.FullName -Force
    Move-Item -LiteralPath $t -Destination $_.FullName
  }
```

A build that fails with `Can't locate revision identified by '000N_...'` is the
same problem: the migration exists on disk but never reached the build context.

## Configuration

Copy `.env.example` to `.env` (done by `make setup`). Secrets stay empty in the
example file, and Telegram is disabled until a bot token is configured.
