# Yuno AI Agent Orchestration Platform — Architecture

## 1. Purpose

Yuno is a small, demonstrable agent platform. A user can define persistent agents, give them personality, tools, memory, schedules, and guardrails, connect them in workflows, and interact with them from both a web UI and Telegram. OpenClaw executes agent turns; Yuno owns orchestration, durable state, policy, delivery, and observability.

The primary success criterion is an end-to-end demo, not a general-purpose automation product:

1. Create two agents in the web UI.
2. Configure personality, tools, memory, schedule, and guardrails.
3. Connect them in a workflow using the visual editor.
4. Trigger the workflow from Telegram or the UI.
5. Observe asynchronous agent-to-agent messages and live status in the UI.
6. Receive the final response in Telegram and inspect the trace, memory, and run history.

## 2. Architectural principles

- **PostgreSQL is the source of truth.** Redis is never the only copy of business state.
- **At-least-once execution, idempotent effects.** Workers may retry; handlers must not duplicate observable outcomes.
- **OpenClaw is behind a port.** No domain or API code imports OpenClaw-specific types.
- **Control plane and execution plane are separate.** HTTP requests validate and persist commands; workers perform slow work.
- **All important state transitions are events.** Persist an event before broadcasting it over SSE.
- **Guardrails surround the runtime.** Validate input, tool requests, and output independently of prompts.
- **One deployable monorepo, few services.** Optimize for assessment clarity and local operation.

## 3. System context

```mermaid
flowchart LR
    User["Web user"] --> Web["Next.js UI"]
    TelegramUser["Telegram user"] --> Telegram["Telegram Bot API"]
    Web -->|"REST + SSE"| API["FastAPI control plane"]
    Telegram -->|"webhook"| API
    API --> PG[(PostgreSQL)]
    API --> Redis[(Redis)]
    Redis --> Worker["ARQ workers"]
    Worker --> PG
    Worker --> Adapter["Runtime adapter"]
    Adapter --> OpenClaw["OpenClaw runtime"]
    Worker --> Telegram
    PG --> SSE["SSE event stream"]
    SSE --> Web
```

## 4. Deployable components

### Web application

Next.js with TypeScript and React. React Flow powers the workflow canvas. The browser uses REST for commands and queries and one authenticated SSE connection for run events. The UI must include:

- Agents: list, create, edit, enable/disable, runtime health.
- Agent editor: persona/system prompt, model/runtime settings, tool allowlist, memory policy, schedules, guardrails.
- Workflows: React Flow canvas, node/edge inspector, validation, publish.
- Runs: list, status, node timeline, message transcript, errors, retry/cancel controls.
- Inbox: messages exchanged between agents.
- Settings: Telegram connection and runtime status.

### FastAPI control plane

The API owns validation, authorization boundary, CRUD, webhook ingestion, event streaming, and enqueueing. It must not wait for an agent turn to finish.

Use SQLAlchemy 2 async, Alembic, Pydantic v2, and explicit service/repository boundaries. For the assessment, a single local admin identity is acceptable, but all records include `workspace_id` so real authentication can be added later.

### ARQ workers

Workers consume Redis jobs and execute workflow nodes, scheduled triggers, message delivery, Telegram sends, and recovery sweeps. Every job receives a stable business identifier such as `run_node_id` or `delivery_id`; the database row, not the Redis job ID, controls idempotency.

### PostgreSQL

PostgreSQL stores configuration, versioned workflow definitions, runs, messages, delivery attempts, schedules, memories, guardrail decisions, and append-only events.

### Redis

Redis is used for ARQ queues, short-lived locks, rate counters, and SSE wake-up notifications. Redis data may be deleted without losing durable business state. A database recovery sweep re-enqueues stranded work.

### OpenClaw runtime

OpenClaw is the chosen execution runtime. Yuno maps its durable agent definition and turn context into OpenClaw inputs, then normalizes runtime output, tool calls, usage, and errors. The first implementation may invoke an OpenClaw CLI or HTTP gateway, selected by configuration, but that detail stays inside `OpenClawRuntimeAdapter`.

## 5. Repository structure

```text
yuno/
├── apps/
│   ├── web/
│   │   ├── app/
│   │   ├── components/
│   │   │   ├── agents/
│   │   │   ├── workflows/
│   │   │   └── runs/
│   │   ├── lib/api/
│   │   └── tests/
│   └── api/
│       ├── yuno/
│       │   ├── api/routes/
│       │   ├── core/
│       │   ├── db/models/
│       │   ├── db/repositories/
│       │   ├── domain/
│       │   ├── services/
│       │   ├── runtimes/
│       │   ├── guardrails/
│       │   ├── workers/
│       │   ├── integrations/telegram/
│       │   └── main.py
│       ├── alembic/
│       └── tests/
├── packages/
│   └── contracts/              # generated OpenAPI TypeScript client/types
├── infra/
│   ├── docker/
│   └── compose.yaml
├── scripts/
├── .env.example
├── Makefile
├── ARCHITECTURE.md
└── IMPLEMENTATION.md
```

The Python package is layered: routes call application services; services use repositories and ports; adapters implement external ports. Workers call the same services as routes. Database models must not leak into API contracts.

## 6. Domain model

All IDs are UUIDv7 (UUIDv4 is acceptable if the selected library lacks UUIDv7). All mutable tables have `created_at`, `updated_at`, and optimistic `version` where concurrent editing matters.

| Aggregate/table | Important fields and invariants |
|---|---|
| `workspaces` | `id`, `name`; seed one local workspace. |
| `agents` | `id`, `workspace_id`, unique `slug`, `name`, `description`, `status`, `runtime_type=openclaw`, `runtime_config_json`, `persona_prompt`, `model`, `temperature`, `tool_allowlist_json`, `memory_policy_json`, `guardrail_policy_json`; secrets are references, never raw values. |
| `agent_schedules` | `id`, `agent_id`, `cron`, `timezone`, `input_template_json`, `enabled`, `next_fire_at`, `last_fire_at`; unique fire occurrence prevents double triggers. |
| `workflows` | Stable identity and draft metadata. |
| `workflow_versions` | Immutable published graph: `version`, `definition_json`, `status`, `created_by`; runs always reference a version. |
| `workflow_runs` | `id`, `workflow_version_id`, `trigger_type`, `trigger_ref`, `input_json`, `status`, timestamps, `correlation_id`, `cancel_requested_at`. |
| `run_nodes` | One row per node execution: `node_key`, `iteration`, `agent_id`, `status`, `input_json`, `output_json`, `attempt`, lease fields, timestamps; unique `(run_id,node_key,iteration)`. Retries update `attempt`; workflow feedback creates a new `iteration`. |
| `messages` | Durable envelope: sender/recipient agent IDs, run/node IDs, `kind`, `subject`, `content_json`, `status`, `correlation_id`, `causation_id`, timestamps. |
| `message_deliveries` | `message_id`, destination, `status`, `attempt_count`, `available_at`, `dedupe_key`, last error; unique dedupe key. |
| `memories` | `agent_id`, `scope` (`agent`,`conversation`,`workflow`), `scope_ref`, `kind` (`fact`,`summary`,`instruction`), `content`, optional `embedding`, `importance`, `source_message_id`, expiry. |
| `telegram_connections` | Chat/user mapping, encrypted or referenced bot secret, allowed chat IDs, status. |
| `telegram_updates` | Raw update metadata and unique Telegram `update_id` for webhook deduplication. |
| `guardrail_decisions` | Stage, policy snapshot, decision (`allow`,`block`,`redact`,`require_approval`), reasons, redacted payload/hash. |
| `events` | Append-only event log: `sequence` bigint, workspace/run IDs, `type`, `payload_json`, `occurred_at`; source for SSE replay. |
| `idempotency_keys` | Scope/key, request hash, response/status, expiry. |

Do not store full secrets, authorization headers, or unredacted sensitive values in events or logs.

## 7. Workflow definition and semantics

The versioned `definition_json` contract is:

```json
{
  "schemaVersion": 1,
  "nodes": [
    {"id": "start", "type": "trigger", "config": {}},
    {"id": "research", "type": "agent", "config": {"agentId": "uuid", "timeoutSeconds": 120, "maxAttempts": 3}},
    {"id": "send", "type": "telegram_output", "config": {"chatSource": "trigger"}}
  ],
  "edges": [
    {"id": "e1", "source": "start", "target": "research", "condition": {"type": "always"}}
  ],
  "limits": {"maxNodeExecutions": 50, "maxRunSeconds": 900}
}
```

V1 supports a directed graph, including bounded feedback/rejection loops, with these node types:

- `trigger`: UI, Telegram, manual API, or schedule input.
- `agent`: one OpenClaw turn for a configured agent.
- `router`: select outgoing edges using deterministic JSON-path comparisons.
- `merge`: wait for all active inbound branches, then combine their outputs by source key.
- `telegram_output`: enqueue a final Telegram delivery.
- `end`: mark the branch complete.

Publish-time validation rejects dangling edges, missing agents, unreachable nodes, invalid router conditions, multiple trigger nodes, absent terminal paths, and limits outside allowed bounds. Cycles are allowed only when every strongly connected component has an explicit `maxIterations` bound (default maximum 3, platform maximum 10) and at least one conditional exit path. Drafts may be incomplete; only published versions can run.

Execution semantics:

1. Starting a run creates the run and all static `run_nodes` in one transaction and appends `run.created`.
2. Ready node executions transition `pending -> queued`; enqueue happens after commit. Re-entering a node through a feedback edge creates a new immutable node execution keyed by `(run_id, node_key, iteration)` rather than overwriting prior output.
3. A worker atomically claims a node using a database lease. Terminal nodes are no-ops on redelivery.
4. Node output and `node.succeeded` are committed together. Downstream readiness is evaluated in the same transaction.
5. A failed attempt becomes `retry_wait` with exponential backoff and jitter. After `maxAttempts`, it becomes `failed` and the run fails unless its node policy says `continue`.
6. Run status is derived from its nodes: `pending`, `running`, `succeeded`, `failed`, `cancelled`, or `timed_out`.
7. Cancellation is cooperative: do not start new nodes; ask the adapter to cancel active work if supported; disregard late output from a lost lease.
8. Before traversing a feedback edge, increment its loop/SCC iteration counter. Exceeding `maxIterations` fails the run with `workflow_iteration_limit`; `maxNodeExecutions` remains a second global safety bound.

Unbounded loops, arbitrary code nodes, and runtime-generated graph mutation are non-goals for V1.

## 8. Agent-to-agent message delivery

Messages use a durable inbox/outbox pattern. An agent node may emit a normalized `send_message` request. The worker validates the recipient and guardrails, inserts `messages` plus `message_deliveries` and an event in one transaction, then enqueues delivery after commit.

Delivery is at least once:

- Claim the delivery with a lease and increment attempt count.
- Create or wake the recipient node with a stable `dedupe_key`.
- Mark delivered only after the recipient input is durably recorded.
- Retry transient failures with bounded exponential backoff.
- Move exhausted attempts to `dead_letter`; expose replay in the UI/API.
- Preserve `correlation_id` and `causation_id` for the complete chain.

Agent-to-agent communication is asynchronous. A sender does not block waiting for a recipient unless the workflow graph explicitly joins on the recipient node.

## 9. Runtime adapter

Define the domain port before implementing OpenClaw:

```python
class AgentRuntime(Protocol):
    async def health(self) -> RuntimeHealth: ...
    async def execute_turn(self, request: TurnRequest) -> AsyncIterator[RuntimeEvent]: ...
    async def cancel(self, execution_id: str) -> None: ...
```

`TurnRequest` contains stable execution ID, agent identity/persona, model settings, user/task input, selected memories, tool specifications, message history, deadline, and trace context. `RuntimeEvent` is one of `started`, `text_delta`, `tool_requested`, `tool_result`, `message_requested`, `usage`, `completed`, or `failed`.

`OpenClawRuntimeAdapter` responsibilities:

- Materialize or map a Yuno agent to an isolated OpenClaw workspace/session.
- Pass only approved tools and scoped context.
- Translate CLI/Gateway streaming output into normalized events.
- Enforce deadline, output-size limits, and process cleanup.
- Convert runtime-specific errors to `RuntimeUnavailable`, `RuntimeTimeout`, `RuntimeRejected`, or `RuntimeProtocolError`.
- Never write Yuno domain tables directly.

Also implement `FakeRuntimeAdapter`, selected by `AGENT_RUNTIME=fake`, for deterministic tests and a demo fallback. The application must boot and all orchestration tests must pass without OpenClaw installed. The real adapter has a contract test suite that can be enabled when OpenClaw is available.

## 10. Memory

Memory has three layers:

- **Run context:** immutable workflow inputs and prior node outputs.
- **Conversation memory:** recent Telegram/UI messages plus rolling summary.
- **Long-term agent memory:** curated facts, instructions, and summaries.

Before a turn, `MemoryService` selects bounded context by scope, recency, importance, and token/character budget. V1 uses PostgreSQL full-text search; `pgvector` is optional behind a repository interface. After a successful turn, the worker may persist explicit runtime memory writes and update a rolling summary. Memory writes pass guardrails, carry provenance, and are visible/deletable in the UI/API. Never treat retrieved memory as higher priority than the configured system policy.

## 11. Scheduling

Schedules use five-field cron plus IANA timezone. Store `next_fire_at` in UTC. An ARQ cron task runs every minute, locks due rows with `FOR UPDATE SKIP LOCKED`, creates a unique occurrence `(schedule_id, scheduled_for)`, advances `next_fire_at`, and enqueues a run. Misfires use `fire_once` by default; do not replay every missed minute. Disabling an agent disables new scheduled runs without deleting schedule history.

## 12. Guardrails and tool execution

Apply guardrails at four stages:

1. **Ingress:** allowed Telegram chats, payload size, rate limits, command validation, prompt-injection warning signals.
2. **Pre-runtime:** memory/context size, prohibited content patterns, tenant/workspace isolation.
3. **Tool/message request:** exact tool allowlist, argument schema, destination allowlist, rate/budget limits, path and network restrictions.
4. **Egress:** secret/PII patterns, maximum length, channel-safe formatting, optional block/redaction.

Policies are versioned snapshots on the agent/run. Every block or redaction creates a `guardrail_decisions` record and event. High-risk tools are excluded from V1; human approval is represented in the model but is not required for the demo. Prompts are defense in depth, not enforcement.

## 13. API surface

All endpoints are under `/api/v1`. Use problem-details-style errors with `code`, `message`, `details`, and `correlationId`.

### Agents and memory

- `GET/POST /agents`
- `GET/PATCH/DELETE /agents/{agent_id}` (delete is soft/archive)
- `POST /agents/{agent_id}/test-turn` returns `202` and a run reference
- `GET/POST /agents/{agent_id}/schedules`
- `PATCH/DELETE /schedules/{schedule_id}`
- `GET/POST /agents/{agent_id}/memories`
- `DELETE /memories/{memory_id}`

### Workflows and runs

- `GET/POST /workflows`
- `GET/PATCH /workflows/{workflow_id}` updates draft
- `POST /workflows/{workflow_id}/validate`
- `POST /workflows/{workflow_id}/publish`
- `POST /workflows/{workflow_id}/runs` with optional `Idempotency-Key`
- `GET /runs?status=&workflowId=&cursor=`
- `GET /runs/{run_id}`
- `GET /runs/{run_id}/messages`
- `POST /runs/{run_id}/cancel`
- `POST /runs/{run_id}/retry` creates a new run linked to the old run
- `POST /deliveries/{delivery_id}/replay`

### Integrations, events, and health

- `POST /integrations/telegram/webhook/{secret_path}`
- `POST /integrations/telegram/test`
- `GET /events/stream?runId=&after=` (SSE)
- `GET /health/live`
- `GET /health/ready` checks database, Redis, migrations, and reports runtime separately

Return `202 Accepted` for asynchronous commands. Generate the frontend client from OpenAPI; do not hand-maintain duplicate request types.

## 14. SSE realtime model

Every UI-relevant transition appends an event with a monotonically increasing sequence. SSE frames use `id: <sequence>`, `event: <type>`, and JSON `data`. Clients reconnect using `Last-Event-ID`; the endpoint queries missed events before listening for wake-ups. Send a heartbeat comment every 15 seconds. Redis pub/sub may wake stream handlers, but PostgreSQL replay guarantees correctness.

Representative events: `run.created`, `run.started`, `node.queued`, `node.started`, `runtime.delta`, `tool.requested`, `message.created`, `delivery.failed`, `guardrail.blocked`, `node.succeeded`, and `run.succeeded`. Do not persist every token forever: coalesce text deltas into bounded chunks and apply retention.

## 15. Telegram integration

Production mode uses a webhook with a secret URL segment and Telegram secret-token validation when configured. Local development may use polling in a separate process, never both simultaneously. Persist and deduplicate every `update_id` before responding.

Supported demo interactions:

- `/start` and `/help`
- `/agents` lists enabled agents/workflows
- `/run <workflow-slug> <input>` starts a workflow
- A normal message uses the configured default workflow
- Final success/failure is sent back to the originating chat

Escape Telegram formatting, split oversized messages, retry 429/5xx responses using Telegram's retry hint, and never log bot tokens.

## 16. Observability and operations

Use structured JSON logs with `timestamp`, `level`, `service`, `correlation_id`, `run_id`, `node_id`, `agent_id`, `event`, and safe error fields. Propagate W3C trace context through HTTP, jobs, runtime calls, and Telegram deliveries. OpenTelemetry instrumentation is preferred; local Jaeger is an optional Compose profile.

Expose Prometheus metrics:

- HTTP request count/duration/errors.
- Queue depth and oldest-job age.
- Runs and nodes by status.
- Node/runtime duration and failure rate.
- Delivery attempts/dead letters.
- Schedule lag.
- Runtime token/usage counters where available.

Readiness fails when PostgreSQL or Redis is unavailable. OpenClaw health is shown as degraded so CRUD and historical inspection remain available.

## 17. Reliability and security

- Transactions protect aggregate changes and event insertion.
- Workers use short leases renewed during long turns; a sweeper recovers expired leases.
- All external calls have deadlines, bounded retries, and classified errors.
- Validate all JSON bodies and runtime events; cap input, output, memory, and event sizes.
- Parameterized ORM queries only; protect SSE and webhook resources from unbounded connections.
- Secrets come from environment variables or secret references and are redacted from logs.
- Run OpenClaw with an unprivileged user, isolated workspace, and explicit tool/network policy.
- CORS is an allowlist. Webhook paths are unguessable and validated. Local admin mode binds safely and is documented as non-production authentication.

## 18. Explicit non-goals

- A hosted multi-tenant SaaS, billing, RBAC, or SSO.
- A custom LLM inference engine or replacement for OpenClaw.
- A general BPMN engine, cycles, arbitrary code execution, or distributed transactions.
- Guaranteed exactly-once execution.
- A marketplace for tools/agents.
- Full human-approval UI, collaborative workflow editing, or mobile apps.
- More external channels than Telegram.
- Semantic vector search as a prerequisite.
- Kubernetes or production cloud infrastructure.

## 19. Key architecture decisions

| Decision | Choice | Reason |
|---|---|---|
| Agent runtime | OpenClaw behind `AgentRuntime` | Best match for persistent agents, memory, schedules, tools, and messaging; isolates version-specific integration. |
| Durable store | PostgreSQL | Transactions, constraints, queryability, and recovery. |
| Async execution | Redis + ARQ | Small Python-native operational footprint with retries and cron support. |
| Realtime UI | SSE | One-way event updates are sufficient and simpler than WebSockets. |
| Workflow UI | React Flow | Direct graph editing and node inspectors. |
| Delivery guarantee | At least once + idempotency | Realistic across database, queue, runtime, and Telegram boundaries. |
| Workflow scope | Versioned directed graph with bounded feedback loops | Supports rejection/revision flows while retaining deterministic safety limits. |
