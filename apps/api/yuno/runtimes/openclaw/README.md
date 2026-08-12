# OpenClaw runtime — pinned contract

Everything in this file was read out of the installed package, not from the web
and not from memory. Re-verify it when the pin moves.

```bash
npm install openclaw@2026.6.34
node node_modules/openclaw/openclaw.mjs --version
# OpenClaw 2026.6.34 (5c38f99)
```

| | |
|---|---|
| **Pinned version** | `2026.6.34` (npm `extended-stable`) |
| **Build** | `5c38f99` |
| **Source of truth** | `node_modules/openclaw/docs/` inside that tarball |
| **Node requirement** | `>=22.22.3 <23 \|\| >=24.15.0 <25 \|\| >=25.9.0` |
| **License** | MIT |

Why this version and not `latest`: see
[ADR 0001](../../../../../docs/adr/0001-openclaw-runtime-integration.md).

## Transport: `POST /v1/responses`

From `docs/gateway/openresponses-http-api.md`.

> **This endpoint is disabled by default.** Enable it with
> `gateway.http.endpoints.responses.enabled = true` in `~/.openclaw/openclaw.json`.
> A healthy gateway with the endpoint switched off answers `404`, which the
> adapter reports as a configuration fault rather than an outage.

- Same port as the gateway (WS + HTTP multiplexed). Default `18789`; precedence
  is `--port` > `OPENCLAW_GATEWAY_PORT` > `gateway.port` > `18789`.
- Runs "as a normal Gateway agent run (same codepath as `openclaw agent`)".

### Authentication

| `gateway.auth.mode` | What the caller sends |
|---|---|
| `token` / `password` | `Authorization: Bearer <token-or-password>` |
| `trusted-proxy` | identity headers from a configured proxy |
| `none` | nothing (private ingress only) |

Environment: `OPENCLAW_GATEWAY_TOKEN`, `OPENCLAW_GATEWAY_PASSWORD`.

**A bearer token here is full operator access to the gateway instance.** Under
shared-secret auth OpenClaw deliberately *ignores* narrower `x-openclaw-scopes`
and restores the full operator scope set. Scope this by deployment (loopback or
private network), never by header.

### Agent selection

Any one of:

- `x-openclaw-agent-id: <agentId>` header
- `model: "openclaw/<agentId>"`
- `model: "openclaw"` or `"openclaw/default"` for the default agent

Other headers we use or deliberately do not use:

| Header | Meaning | Yuno |
|---|---|---|
| `x-openclaw-model` | override the agent's backend model | sent when the agent pins a model |
| `x-openclaw-session-key` | explicit session routing | not sent; Yuno owns conversation state |
| `x-openclaw-message-channel` | synthetic ingress channel | not sent |

### Request fields

Supported by this build:

| Field | Type | Notes |
|---|---|---|
| `model` | string | agent-first: `openclaw/<agentId>` |
| `input` | string \| item[] | item-based input, see below |
| `instructions` | string | **merged into the system prompt** — this is where compiled artifacts go |
| `tools` | array | `{type:"function", name, description?, parameters?}` |
| `tool_choice` | string \| object | `auto` \| `none` \| `required` \| `{type:"function",name}` |
| `stream` | boolean | SSE when true |
| `max_output_tokens` | number | best-effort, provider dependent |
| `temperature` | number | best-effort; **ignored by the Codex Responses backend** |
| `top_p` | number | best-effort; same caveat |
| `user` | string | derives a stable session key |
| `previous_response_id` | string | reuses the earlier session within the same agent/user scope |

Accepted but **ignored** by this build — do not depend on them:
`max_tool_calls`, `reasoning`, `metadata`, `store`, `truncation`.

### Input items

```json
{"type": "message", "role": "system|developer|user|assistant", "content": "text"}
{"type": "function_call_output", "call_id": "call_123", "output": "{\"ok\":true}"}
```

- `system` and `developer` items are appended to the system prompt.
- The most recent `user` **or `function_call_output`** item is the "current
  message"; earlier user/assistant items are history.
- `reasoning` and `item_reference` items are accepted and ignored.

`input_image` / `input_file` also exist (10 MB / 5 MB, allowlisted MIME types,
files injected into the system prompt as untrusted content). Yuno sends neither.

### Response — non-streaming

```json
{
  "id": "response_id",
  "status": "completed|in_progress|failed",
  "output": [
    {"type": "message", "role": "assistant", "content": "text", "id": "item_id"},
    {"type": "function_call", "id": "call_123", "name": "tool", "arguments": "{}"}
  ],
  "usage": {"input_tokens": 10, "output_tokens": 20}
}
```

`usage` is present only when the provider reports counts. OpenClaw normalizes
`prompt_tokens`/`completion_tokens` to `input_tokens`/`output_tokens`.

### Response — streaming (`stream: true`)

`Content-Type: text/event-stream`, frames are `event: <type>` + `data: <json>`,
terminated by a literal `data: [DONE]`.

Event types emitted by this build:

| Event | Yuno mapping |
|---|---|
| `response.created` | `RuntimeStarted` |
| `response.in_progress` | ignored |
| `response.output_item.added` | begins a `function_call` if the item is one |
| `response.content_part.added` | ignored |
| `response.output_text.delta` | `RuntimeTextDelta` |
| `response.output_text.done` | ignored (deltas already carry the text) |
| `response.content_part.done` | ignored |
| `response.output_item.done` | completes a `function_call` → `RuntimeToolRequested` |
| `response.completed` | `RuntimeUsage` then `RuntimeCompleted` |
| `response.failed` | `RuntimeFailed` |

### Tool calls

Turn-based, not callback-based:

1. Send `tools: [...]` on the request.
2. If the model calls one, the response contains a `function_call` output item
   with `id`, `name`, `arguments` (a **JSON-encoded string**, not an object).
3. Execute it yourself, then send a **follow-up request** whose `input` contains
   a `function_call_output` item with the matching `call_id`.

`tool_choice: "required"` narrows the exposed set and rejects a turn with no
matching call: `502` + `api_error` when non-streaming, `response.failed` when
streaming.

### Errors

```json
{"error": {"message": "...", "type": "invalid_request_error"}}
```

| Status | Meaning | Yuno error |
|---|---|---|
| `400` | invalid request body | `RuntimeProtocolError` (our bug, not retryable) |
| `401` | missing/invalid auth | `RuntimeUnavailable` (misconfiguration) |
| `403` | missing operator scope | `RuntimeUnavailable` |
| `404` | endpoint disabled in config | `RuntimeUnavailable` with a setup hint |
| `405` | wrong method | `RuntimeProtocolError` |
| `429` | too many failed auth attempts; sends `Retry-After` | `RuntimeUnavailable`, retryable |
| `502` | provider error or unmet tool requirement | `RuntimeRejected` |

## Health: `GET /health`

From `docs/gateway/health.md`:

```json
{"ok": true, "status": "live"}
```

Instant, creates no session, makes no LLM call. The docs warn explicitly against
health-checking via `/v1/chat/completions`, because each such call creates a full
session (4–22 KB) and bloats the session store. Yuno uses `/health` only.

## Workspace (informational)

From `docs/concepts/agent-workspace.md`. Yuno does **not** write these files —
see ADR 0001 Decision 3 — but the names are the vocabulary our compiled
artifacts deliberately mirror, so an operator reading either sees the same thing.

| File | Purpose |
|---|---|
| `AGENTS.md` | operating instructions, loaded every session |
| `SOUL.md` | persona, tone, boundaries, loaded every session |
| `USER.md` | who the user is |
| `IDENTITY.md` | name, vibe, emoji |
| `TOOLS.md` | tool conventions — **guidance only, does not control availability** |
| `MEMORY.md` | curated long-term memory |
| `memory/YYYY-MM-DD.md` | daily logs |
| `skills/` | workspace skills (a directory, not a `SKILLS.md` file) |

Bootstrap injection is truncated at `agents.defaults.bootstrapMaxChars` (20 000)
and `bootstrapTotalMaxChars` (60 000). Our artifact budget stays under these so
nothing is silently cut.

## Alternative transport: `openclaw agent` (not implemented)

From `docs/cli/agent.md`. Recorded here because `OPENCLAW_TRANSPORT` anticipates
it, but **M4 does not implement it** - `OPENCLAW_TRANSPORT=cli` fails fast rather
than quietly using HTTP. Non-streaming, and it needs the binary on every worker.

```
openclaw agent --agent <id> -m <text> --json --timeout <seconds>
```

Session selector required (`--agent` satisfies it). `--local` runs embedded
rather than via the gateway. No token-level streaming, so the adapter emits the
whole answer as one delta.

## Re-verifying this document

```bash
npm install openclaw@<new-version>
node node_modules/openclaw/openclaw.mjs --version
$EDITOR node_modules/openclaw/docs/gateway/openresponses-http-api.md
node_modules/openclaw/docs/gateway/health.md
```

Then re-capture the fixtures in `tests/runtimes/fixtures/openclaw/` against a
live gateway and update the pin in `.env.example`, `docs/adr/0001-*.md`, and this
file. The contract tests fail loudly if the recorded shapes stop matching.
