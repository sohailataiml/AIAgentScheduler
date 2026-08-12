# Yuno AI Agent Orchestration Platform — Implementation Plan

## 1. Implementation contract

Implement the architecture in `ARCHITECTURE.md` as a runnable monorepo. Favor a complete vertical slice over broad but disconnected screens. Each milestone must leave the repository bootable, tested, and documented.

Required stack:

- Node.js 22, pnpm, Next.js, React, TypeScript, React Flow.
- Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 async, Alembic.
- PostgreSQL 16, Redis 7, ARQ.
- OpenClaw through `AgentRuntime`; deterministic fake adapter for CI/local fallback.
- SSE for realtime updates and Telegram Bot API for the external channel.

Do not silently substitute a different runtime, database, queue, realtime transport, or external channel.

## 2. Local developer experience

Provide these top-level commands (Make targets may wrap platform-specific scripts):

```text
make setup       # install dependencies and copy .env.example if needed
make up          # start postgres, redis, api, worker, scheduler, web
make migrate     # apply migrations
make seed        # create demo agents, workflow, and local workspace
make test        # backend + frontend unit/integration tests
make e2e         # browser/API end-to-end tests
make lint        # Python and TypeScript lint/type checks
make down        # stop local services without deleting volumes
```

`docker compose -f infra/compose.yaml up --build` must be sufficient after `.env` is configured. Services:

- `postgres` with healthcheck and persistent volume.
- `redis` with healthcheck.
- `api` on `8000`, migration dependency, live/readiness checks.
- `worker` using the same API image and ARQ worker entry point.
- `scheduler` using the same image and schedule/recovery cron tasks.
- `web` on `3000`.
- Optional `telegram-poller` profile for local development.
- Optional `jaeger`/`prometheus` observability profile.

The API container must not run migrations concurrently in every replica. For local Compose, a one-shot `migrate` service runs before API/worker startup.

Minimum `.env.example`:

```dotenv
DATABASE_URL=postgresql+asyncpg://yuno:yuno@postgres:5432/yuno
REDIS_URL=redis://redis:6379/0
WEB_ORIGIN=http://localhost:3000
API_PUBLIC_URL=http://localhost:8000
LOCAL_WORKSPACE_ID=00000000-0000-0000-0000-000000000001
AGENT_RUNTIME=fake
OPENCLAW_TRANSPORT=cli
OPENCLAW_COMMAND=openclaw
OPENCLAW_BASE_URL=
OPENCLAW_TIMEOUT_SECONDS=120
TELEGRAM_BOT_TOKEN=
TELEGRAM_WEBHOOK_SECRET=
TELEGRAM_ALLOWED_CHAT_IDS=
LOG_LEVEL=INFO
OTEL_EXPORTER_OTLP_ENDPOINT=
```

## 3. Build order and milestones

### Milestone 0 — Skeleton and quality gates

Deliver:

- Monorepo structure from the architecture.
- Compose infrastructure, environment validation, API/web health pages.
- Python tooling with Ruff, mypy or Pyright, pytest; TypeScript strict mode, ESLint, Vitest.
- CI workflow running lint, types, tests, and build.
- Generated OpenAPI client pipeline.

Exit criteria:

- One command starts the web, API, PostgreSQL, Redis, worker, and scheduler.
- `/health/live`, `/health/ready`, and web landing page work.
- CI is green from a clean checkout.

### Milestone 1 — Agents, persistence, and fake runtime

Deliver:

- Initial Alembic schema for workspace, agents, memories, events, idempotency, and a minimal run/node model.
- Agent CRUD and validated policy/config schemas.
- `AgentRuntime` contracts, registry/factory, and `FakeRuntimeAdapter`.
- A test-turn command that persists a run, enqueues it, streams events, and stores output.
- Agents UI and test console.

Exit criteria:

- Create an agent, invoke a fake turn asynchronously, watch it progress over SSE, and reload the completed result from PostgreSQL.
- Duplicate job delivery does not execute a terminal node twice.

### Milestone 2 — Workflow editor and execution engine

Deliver:

- Workflow/draft/version/run tables and APIs.
- React Flow editor with trigger, agent, router, merge, Telegram output, and end nodes.
- Server-side graph validator and immutable publish operation.
- Directed-graph executor with bounded feedback/rejection loops, leases, retry/backoff, cancellation, timeout, recovery sweeper, and events.
- Run list and timeline/detail UI.

Exit criteria:

- Publish and run a two-agent workflow.
- Agent B consumes Agent A's durable output, and a rejection condition can route work back to Agent A for a bounded revision iteration.
- Retry, terminal failure, cancellation, and worker restart are covered by integration tests.

### Milestone 3 — Messages, memory, schedules, and guardrails

Deliver:

- Durable messages/deliveries with deduplication, retries, and dead-letter replay.
- Memory CRUD, bounded retrieval, rolling conversation summary, provenance.
- Cron/timezone schedules, unique occurrences, misfire behavior.
- Guardrail pipeline with ingress, pre-runtime, tool/message, and egress decisions.
- UI panels for inbox, memories, schedules, guardrail decisions, and failed deliveries.

Exit criteria:

- Agents exchange an asynchronous message without relying on Redis as durable storage.
- A scheduled occurrence creates exactly one run.
- A configured prohibited output is blocked or redacted and visibly audited.
- Relevant prior memory is included in a later turn and can be deleted.

### Milestone 4 — OpenClaw adapter

Before coding the adapter, inspect the installed/pinned OpenClaw version and record its exact CLI or Gateway contract in `apps/api/yuno/runtimes/openclaw/README.md`. Pin that version or container image. Do not guess commands or response fields.

Deliver:

- CLI or HTTP transport implementation with streaming parser, deadline, cancellation, and safe workspace mapping.
- Translation between Yuno agents/turns and OpenClaw configuration/session concepts.
- Normalization of text, tool, message, usage, completion, and failure events.
- Runtime health/degraded state.
- Contract tests using captured, sanitized fixtures plus an opt-in live smoke test.

Exit criteria:

- The same orchestration test suite passes against fake and real adapters where applicable.
- OpenClaw unavailability fails a node clearly and does not make CRUD/history unavailable.
- No OpenClaw-specific type crosses the runtime package boundary.

### Milestone 5 — Telegram and complete demo

Deliver:

- Secure webhook plus optional local poller.
- Update deduplication, chat allowlist, commands, default workflow routing, response splitting, retry handling.
- Origin metadata carried through the run so the final result returns to the correct chat.
- Seeded demonstration and `docs/DEMO.md` with a 5–7 minute script.
- Final observability dashboards/queries and failure diagnostics.

Exit criteria:

- Telegram triggers the published workflow, the UI updates live, two agents participate, and Telegram receives the final answer.
- Replaying the same Telegram update does not create a second run.
- The demo works after a clean setup using documented commands.

## 4. Backend implementation details

### Application services

Implement cohesive services rather than putting orchestration in route handlers:

- `AgentService`: CRUD, archive, policy validation, test turn.
- `WorkflowService`: draft editing, validation, publish, start/cancel/retry.
- `ExecutionService`: claim/heartbeat/complete/fail nodes, determine readiness and run state.
- `MessageService`: create, claim, deliver, retry, dead-letter, replay.
- `MemoryService`: select context, persist approved writes, summarize, delete.
- `ScheduleService`: calculate next fire, claim due occurrences, start runs.
- `GuardrailService`: evaluate stage-specific policies and record decisions.
- `EventService`: append events and emit post-commit Redis notifications.
- `TelegramService`: ingest updates, map commands, enqueue outbound messages.

Use a unit-of-work transaction around each state transition. Events belong to the same transaction as the state they describe. Enqueue only after commit. If enqueue fails, a sweeper discovers `queued` rows lacking active jobs and re-enqueues them.

### State transitions

Enforce transitions centrally:

```text
run: pending -> running -> succeeded|failed|cancelled|timed_out
node: pending -> queued -> running -> succeeded
                              |-> retry_wait -> queued
                              |-> failed|cancelled|timed_out
delivery: pending -> delivering -> delivered
                               |-> retry_wait -> pending
                               |-> dead_letter
```

Reject illegal transitions with a domain error. Use conditional updates containing current status and lease token to prevent stale workers from committing.

### Job functions

Keep ARQ payloads small and durable-ID based:

```text
execute_run_node(run_node_id)
deliver_message(delivery_id)
send_telegram(delivery_id)
fire_due_schedules()
recover_expired_leases()
recover_unenqueued_work()
compact_runtime_events()
```

ARQ's retry count is not the business attempt count. Persist attempts and next availability in PostgreSQL.

### Idempotency

- API run creation: scope `start_workflow`, key from `Idempotency-Key`, hash request body, return the prior response on an identical replay and conflict on a different body.
- Telegram: unique `update_id`.
- Schedule: unique `(schedule_id, scheduled_for)`.
- Node execution: unique run/node plus status/lease conditional update.
- Delivery: unique dedupe key derived from message and destination.
- Runtime execution: stable `execution_id`; ignore completion after terminal commit.

## 5. Frontend implementation details

Use server components for initial query pages where convenient and client components for React Flow, forms, and SSE-driven timelines. Centralize API access in the generated client and a thin error-normalizing wrapper.

Workflow editor requirements:

- Palette, canvas, minimap, zoom controls, connect/delete, node inspector.
- Stable node IDs generated client-side.
- Autosave draft with visible saving/error state and optimistic version check.
- Server validation results mapped to affected nodes/edges.
- Publish confirmation creates an immutable version.
- Prevent accidental navigation with unsaved changes.

Run view requirements:

- Status badge and elapsed time.
- Graph overlay showing pending/running/succeeded/failed nodes.
- Ordered event timeline and agent/message transcript.
- Expandable input/output, guardrail, retry, and error details with sensitive values redacted.
- Reconnect banner and SSE replay without duplicate events.

Accessibility baseline: keyboard-reachable controls, labels, focus visibility, status not conveyed by color alone, and a list-based workflow summary alongside the canvas.

## 6. OpenClaw integration checklist

Claude Code must resolve each item against the pinned OpenClaw version:

- How an isolated persistent agent/workspace is created or referenced.
- How persona/system instructions and model settings are supplied.
- How a session/turn is started and correlated.
- Whether output is JSONL, SSE, or another stream and how completion is signaled.
- How tools/skills are allowlisted and tool requests/results appear.
- How memory is supplied or synchronized; Yuno remains authoritative for assessed memory behavior.
- How cancellation and deadlines work.
- Which errors are retryable.
- How credentials and workspace paths are configured safely.

If OpenClaw cannot express a Yuno feature natively, implement it in the control plane rather than leaking a runtime-specific compromise into the domain model. Document any limitation and keep the fake adapter/demo path functional.

## 7. Testing strategy

### Backend unit tests

- Workflow graph validation, router conditions, strongly connected component bounds, feedback iteration limits, and merge readiness.
- State machines and illegal transitions.
- Cron/timezone/DST and misfire calculation.
- Memory selection budget and provenance.
- Guardrail allow/block/redact outcomes.
- Runtime event normalization and error classification.
- Telegram parsing, escaping, and message splitting.

### Backend integration tests

Use real PostgreSQL and Redis containers:

- CRUD constraints and immutable workflow versions.
- API -> database -> queue -> worker -> event -> result vertical slice.
- Duplicate job/update/idempotency handling.
- Worker crash after runtime completion but before commit.
- Enqueue failure followed by recovery sweep.
- Lease expiry and stale-worker rejection.
- Retry exhaustion and dead-letter replay.
- SSE replay using `Last-Event-ID`.
- Concurrent schedule pollers create one occurrence.

### Runtime contract tests

- A shared suite checks health, successful streaming turn, tool request, message request, timeout, cancellation, malformed response, and unavailable runtime.
- Fake adapter tests always run.
- OpenClaw fixture tests run in CI; live tests are tagged and opt-in.

### Frontend tests

- Component tests for agent forms, graph inspector, validation errors, timeline reducer, reconnect/deduplication behavior.
- Playwright critical path: create agents, build/publish workflow, run it, observe SSE completion, inspect trace.

### End-to-end Telegram test

Use a fake Telegram HTTP server in CI. Verify webhook dedupe, allowed-chat enforcement, workflow trigger, and outbound final response. Keep one manual real-bot smoke test in `docs/DEMO.md`.

Target meaningful coverage, not a vanity number: 80% line coverage for domain/services and complete coverage of state transitions and idempotency cases.

## 8. Seeded demonstration

`make seed` creates:

- `researcher`: concise fact-finding persona with a mock/search-like safe tool and long-term memory enabled.
- `writer`: turns research into a short answer, with an egress guardrail that redacts a seeded marker.
- `research-and-write`: trigger -> researcher -> writer -> Telegram output -> end.
- A disabled example schedule and a few safe memories.

When `AGENT_RUNTIME=fake`, the fake adapter emits deterministic streamed events, an agent-to-agent message, a memory write, and a final answer so the complete product can be evaluated without credentials. When OpenClaw is configured, the same workflow uses the real adapter.

Suggested live demo:

1. Show both agents and their persona/tool/memory/guardrail settings.
2. Open the published workflow graph.
3. Send `/run research-and-write Explain why durable queues matter` in Telegram.
4. Watch nodes and messages update live in the browser.
5. Open the trace to show runtime, delivery, guardrail, and memory events.
6. Show the final Telegram response.
7. Re-send the captured update or retry a worker job to demonstrate deduplication.
8. Enable the example schedule or manually fire it and show one occurrence.

## 9. Acceptance criteria

The implementation is complete only when all are true:

- Agents have editable identity/personality, runtime/model config, tool allowlist, memory policy, schedule, and guardrails.
- At least two agents execute in one published, visual workflow.
- Agent-to-agent communication is asynchronous, durable, traceable, retryable, and deduplicated.
- PostgreSQL is authoritative; deleting Redis does not erase configuration, runs, messages, or memories.
- UI commands return promptly and progress arrives over reconnectable SSE.
- A Telegram message can initiate the workflow and receive its final output.
- OpenClaw is the selected production runtime and is isolated behind a tested adapter.
- Fake runtime supports deterministic CI and evaluator fallback.
- Schedules are timezone-aware and do not double-fire under concurrent pollers.
- Memory is bounded, scoped, attributable, inspectable, and deletable.
- Guardrails enforce tool/message/output policies outside the prompt and record decisions.
- Retries, timeouts, cancellation, dead letters, lease recovery, and idempotency are tested.
- Logs and traces correlate Telegram update -> run -> nodes -> messages -> runtime -> final delivery without exposing secrets.
- Clean Docker Compose setup and the documented demo succeed from a fresh checkout.

## 10. Definition of done per change

For every feature:

1. Add or update API/domain contracts first.
2. Add migration and constraints when persistence changes.
3. Implement service logic and state transitions.
4. Add focused unit and integration tests, including failure/retry behavior.
5. Expose API and regenerate TypeScript contracts.
6. Implement UI and accessible loading/empty/error states.
7. Add structured events/log fields and redact sensitive data.
8. Update documentation and seed/demo behavior if user-visible.
9. Run formatting, lint, types, tests, production builds, and migration-from-empty.

Do not mark a milestone complete with placeholder routes, mock-only UI disconnected from the API, untested retries, or undocumented manual database steps.

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| OpenClaw interface/version uncertainty | Pin and inspect the real version; isolate it behind the adapter; maintain fixtures and fake runtime. |
| Queue/database dual-write gap | Persist desired work first, enqueue after commit, recover with sweepers. |
| Duplicate side effects | Stable dedupe keys, conditional transitions, unique constraints, persisted attempts. |
| Long runtime calls outlive workers | Deadlines, renewable leases, cancellation, stale-token rejection. |
| SSE disconnect loses UI updates | Persist events, sequence IDs, `Last-Event-ID` replay, Redis only for wake-up. |
| Workflow scope grows uncontrollably | Fixed node set, bounded feedback loops, per-loop and global execution limits, and explicit non-goals. |
| Sensitive data leaks through prompts/logs | Scoped context, external guardrails, structured redaction, no secrets in events. |
| Telegram makes local demo difficult | Poller profile, fake Telegram server for CI, deterministic fake runtime. |

## 12. Instructions to Claude Code

- Read `ARCHITECTURE.md` completely before implementing.
- Implement milestones in order and keep a checked task list in the pull request or issue, not as fake completion markers in source files.
- Inspect existing code and preserve established conventions when this plan is applied to a non-empty repository.
- Do not invent OpenClaw commands; inspect and pin the installed version before writing the real adapter.
- Prefer database constraints plus explicit state machines over convention-only correctness.
- Never make a network call or runtime invocation inside a database transaction.
- Never use Redis as the only record of a run, message, schedule occurrence, or delivery attempt.
- Keep the end-to-end Telegram demo operational after every milestone that touches execution.
- When forced to trade scope, preserve the complete vertical slice and cut items listed as non-goals first.
