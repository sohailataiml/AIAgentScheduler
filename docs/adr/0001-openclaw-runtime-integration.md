# ADR 0001 — OpenClaw runtime integration

- **Status:** accepted
- **Date:** 2026-08-11
- **Milestone:** M4
- **Supersedes:** nothing
- **Context version:** `openclaw@2026.6.34` (`extended-stable`), commit `5c38f99`

## Context

Milestones 1–3 delivered orchestration, workflow execution, durable messaging,
scheduling, memory, and guardrails against a deterministic `FakeRuntimeAdapter`.
M4 replaces that adapter with the real OpenClaw runtime **without changing
anything above the runtime port**.

`ARCHITECTURE.md` §9 and `IMPLEMENTATION.md` M4 both require the adapter to be
written against a pinned, inspected version rather than a guessed API. This ADR
records what was inspected and the four decisions that followed.

## What was inspected

The package was installed and read directly rather than trusted from the web:

```bash
npm install openclaw@2026.6.34
node node_modules/openclaw/openclaw.mjs --version
# OpenClaw 2026.6.34 (5c38f99)
```

`openclaw` ships its own documentation inside the package. The contract below
comes from `node_modules/openclaw/docs/`, which is the authoritative description
of *this build* rather than of whatever `main` happens to be:

- `docs/gateway/openresponses-http-api.md`
- `docs/gateway/health.md`
- `docs/concepts/agent-workspace.md`
- `docs/cli/agent.md`

The full extracted contract lives in
[`apps/api/yuno/runtimes/openclaw/README.md`](../../apps/api/yuno/runtimes/openclaw/README.md).

## Decision 1 — Pin `2026.6.34` (`extended-stable`), not `latest`

npm publishes four channels:

| Tag | Version at time of writing |
|---|---|
| `alpha` | `2026.5.19-alpha.1` |
| `latest` | `2026.7.1-2` |
| `beta` | `2026.8.1-beta.1` |
| `extended-stable` | `2026.6.34` |

`extended-stable` is the project's own stability channel. The brief said not to
rely on the latest branch where it introduces instability, and 245 published
versions in this version line is a fast-moving target. We pin the exact version,
not the tag, so a re-run of `npm install` cannot silently move us.

**Consequence:** upgrading is a deliberate, reviewed change with a fixture
re-capture, not a side effect of rebuilding an image.

## Decision 2 — Keep the streaming `AgentRuntime` port; do not replace it with `run() -> RuntimeResult`

The M4 brief proposed a new port:

```python
class RuntimeAdapter(Protocol):
    async def run(self, context: RuntimeContext) -> RuntimeResult: ...
```

The platform already has, and `ARCHITECTURE.md` §9 already specifies:

```python
class AgentRuntime(Protocol):
    async def health(self) -> RuntimeHealth: ...
    def execute_turn(self, request: TurnRequest) -> AsyncIterator[RuntimeEvent]: ...
    async def cancel(self, execution_id: str) -> None: ...
```

We keep the streaming port. Four reasons, in order of weight:

1. **A non-streaming port deletes a delivered feature.** `runtime.delta` events
   are what make a turn watchable over SSE in the run monitor. A `run()` that
   returns only when the turn is over cannot produce them.
2. **It would require rewriting the execution engine**, which the brief
   explicitly forbids ("DO NOT rewrite workflow execution", "If OpenClaw
   integration requires changing the Workflow Engine … STOP and redesign the
   adapter instead"). `AgentTurnRunner` consumes an async iterator; so does lease
   heartbeating, which renews mid-turn between chunks.
3. **Nothing about OpenClaw forces the change.** Its `/v1/responses` endpoint
   supports `stream: true` with SSE, so the richer port is also the more faithful
   one. Choosing the weaker interface would discard capability on both sides.
4. **The brief's own escape clause covers this**: "adapt the RuntimeAdapter …
   to the actual OpenClaw API rather than forcing OpenClaw to fit this document."

The named concepts the brief asked for are still delivered:

- **`RuntimeContext`** is the immutable per-turn input. Rather than introduce a
  second object duplicating `TurnRequest`, `TurnRequest` was extended additively
  with the missing fields and `RuntimeContext` is its canonical name.
  `TurnRequest` remains as an alias so no existing adapter or test breaks.
- **`RuntimeResult`** is the aggregate a finished turn produces. It is what the
  adapter's event stream folds down to, and what non-streaming transports return
  directly.

**Consequence:** an adapter implements one method returning events. A
non-streaming response still emits one `text_delta` before `completed`, so a
caller never branches on how the answer arrived.

## Decision 3 — Compile the workspace per turn into the request, not onto a shared disk

OpenClaw's workspace is real and matches the brief closely: `SOUL.md` (persona),
`AGENTS.md` (operating instructions), `MEMORY.md` (curated long-term memory),
`TOOLS.md` (tool conventions), `skills/`, all loaded at session start from
`~/.openclaw/workspace`.

We nonetheless send compiled artifacts **per turn** via the documented
`instructions` field of `POST /v1/responses`, instead of writing them into a
workspace directory. Reasons:

1. **The platform owns memory.** A workspace is per-OpenClaw-agent and persists
   between turns. Writing Yuno memory into `MEMORY.md` would mean memory exists
   in two places with two lifecycles — exactly the duplication the brief forbids
   ("No duplicated memory implementation", "Memory remains owned by the
   platform"). Compiling fresh per turn means Yuno remains the only writer.
2. **Two Yuno agents would collide.** Several Yuno agents share one gateway. A
   shared workspace has one `SOUL.md`; per-turn `instructions` are per-agent by
   construction.
3. **The gateway need not share a filesystem.** In Compose it is a separate
   container; over the network it is a separate host. An integration that
   requires a shared volume is not the same integration.
4. **The endpoint is stateless per request by design** — the docs say a new
   session key is generated per call unless `user` is supplied. Per-turn
   compilation matches that grain.

The builder still produces the same *named artifacts* the brief asked for, as an
immutable `CompiledWorkspace` of `(filename, content)` pairs with a content hash.
They are emitted on the `workspace.compiled` event, so an operator can read
exactly what the model was given, and they can optionally be written to disk for
inspection. Only `WorkspaceBuilder` knows these names exist.

**Consequence:** workspace compilation is a pure function of platform state, so
it is deterministic and unit-testable without a gateway, and the same input
always produces the same hash.

## Decision 4 — Tool availability is enforced by the platform, never by `TOOLS.md`

OpenClaw's own documentation is explicit that `TOOLS.md` "does not control tool
availability; it is only guidance." Tool *enforcement* therefore stays where it
already is: the `tools` array sent on each request is built from the agent's
allowlist, and every call the model requests is re-checked by the existing
guardrail pipeline before the platform executes anything.

Client tools on this endpoint are turn-based: the model returns a
`function_call` output item, the caller executes it and sends the result back as
a `function_call_output` item on a follow-up request. The adapter owns that loop;
the platform sees only `tool_requested` / `tool_result` events, exactly as it
does from the fake runtime.

**Consequence:** a compromised or confused runtime cannot widen its own tool
access, because the allowlist and the guardrail check are both outside it.

## Known limitations of this version

Recorded so they are not rediscovered as bugs:

1. **`/v1/responses` is disabled by default.** It must be enabled with
   `gateway.http.endpoints.responses.enabled = true`. A gateway that is up and
   healthy can still 404 this endpoint; readiness reports that distinctly.
2. **`temperature` and `top_p` are best-effort** and are ignored entirely by the
   ChatGPT-based Codex backend, which uses fixed server-side sampling. Yuno's
   per-agent temperature is therefore a hint, not a guarantee.
3. **`max_tool_calls`, `reasoning`, `metadata`, `store`, `truncation` are
   accepted but ignored.** Yuno does not rely on any of them; the per-turn tool
   budget is enforced by the platform's own guardrail.
4. **`usage` is only populated when the provider reports it.** Zero tokens means
   "not reported", not "no work done", and is recorded as such.
5. **Bearer auth on this endpoint is full operator access** to the gateway
   instance. It is a trust boundary: the token must be scoped by deployment
   (loopback or private ingress), not by the header.
6. **Bootstrap files are truncated** at `bootstrapMaxChars` (20 000) and
   `bootstrapTotalMaxChars` (60 000). Compiled artifacts are budgeted below this
   so nothing is silently cut.

## Alternatives considered

- **CLI transport (`openclaw agent --json`).** Documented by OpenClaw and
  anticipated by `Settings.openclaw_transport`, but **not implemented in M4**.
  It cannot stream tokens, so it would silently downgrade the run monitor, and
  it requires the binary co-located with every worker. Since neither transport
  could be verified against a live model in this milestone, shipping one
  well-tested path is worth more than two half-tested ones.
  `OPENCLAW_TRANSPORT=cli` therefore fails fast with a message naming the
  supported value, rather than quietly using HTTP - a config switch that is
  silently ignored is worse than one that is not offered.
- **`POST /v1/chat/completions`.** Also offered and more familiar, but it has no
  item-based input and a weaker tool-result contract. `/v1/responses` is the
  endpoint OpenClaw documents for "item-based inputs, client tool calls, or SSE
  events" — precisely our three needs.
- **Writing workspace files over a mounted volume.** Rejected under Decision 3.
