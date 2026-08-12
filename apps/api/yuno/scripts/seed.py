"""Seed the local workspace with demonstration agents and workflows.

Run with `make seed` (or `pnpm run seed`). Idempotent: existing agents and
already-published workflows are left untouched, so it is safe to run repeatedly.

Creates two enabled agents with a few safe memories, a pinned instruction, and
three example schedules (one of each kind, all disabled so nothing fires
unbidden), then publishes two workflows: `research-and-write` (two agents plus a
bounded revision loop ending in a channel reply) and `parallel-brief` (two
branches joined by a merge).

The researcher may message the writer, so the durable outbox is demonstrable
from a single test turn with `replyTo: writer` in its context.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from yuno.api.schemas.agent import AgentCreate
from yuno.api.schemas.memory import MemoryCreate
from yuno.api.schemas.schedule import ScheduleCreate
from yuno.api.schemas.workflow import WorkflowCreate, WorkflowUpdate
from yuno.core.config import Settings, get_settings
from yuno.core.errors import ConflictError
from yuno.core.logging import configure_logging, get_logger
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.channel import ChannelRepository
from yuno.db.repositories.workflow import WorkflowRepository
from yuno.db.session import dispose_engine, unit_of_work
from yuno.domain.enums import ChannelKind, ChannelMode
from yuno.scripts.seed_workflows import RESEARCH_AND_WRITE, SEEDED_WORKFLOWS
from yuno.services.agents import AgentService
from yuno.services.bootstrap import ensure_local_workspace
from yuno.services.channels import ChannelAdminService
from yuno.services.memories import MemoryService
from yuno.services.schedules import ScheduleService
from yuno.services.template_install import TemplateInstaller
from yuno.services.workflows import WorkflowService

RESEARCH_PIPELINE = "research-pipeline"

logger = get_logger("yuno.seed")

RESEARCHER = AgentCreate.model_validate(
    {
        "slug": "researcher",
        "name": "Researcher",
        "description": "Finds concise, sourced facts and hands them to the writer.",
        "persona": {
            "personaPrompt": (
                "You are a meticulous research assistant. Answer with short, concrete "
                "facts. State plainly when something is uncertain, and never invent a "
                "source."
            ),
            "model": "default",
            "temperature": 0.1,
        },
        "runtime": {"timeoutSeconds": 120, "maxAttempts": 3},
        "tools": {"allowed": ["memory_search", "calculator", "current_time"], "maxCallsPerTurn": 3},
        "memory": {"enabled": True, "maxItems": 8, "maxChars": 3000, "conversationWindow": 8},
        "guardrails": {
            "maxOutputChars": 8000,
            # Narrowed on purpose: the researcher may hand work to the writer
            # and to nobody else, so the message guardrail has something real
            # to enforce.
            "allowedMessageRecipients": ["writer"],
        },
    }
)

WRITER = AgentCreate.model_validate(
    {
        "slug": "writer",
        "name": "Writer",
        "description": "Turns research into a short, readable answer.",
        "persona": {
            "personaPrompt": (
                "You turn research notes into a clear answer of at most four "
                "sentences. Keep the writing plain and specific."
            ),
            "model": "default",
            "temperature": 0.4,
        },
        "runtime": {"timeoutSeconds": 120, "maxAttempts": 3},
        "tools": {"allowed": []},
        "memory": {"enabled": True, "maxItems": 5, "maxChars": 2000},
        "guardrails": {
            "maxOutputChars": 6000,
            # The demo shows a redaction being audited rather than silently passing.
            "prohibitedOutputPatterns": [r"YUNO-SECRET-[0-9]+"],
            "onProhibitedOutput": "redact",
        },
    }
)

SEED_MEMORIES: dict[str, list[dict[str, Any]]] = {
    "researcher": [
        {
            "content": "Durable queues keep work after a process restart; in-memory queues do not.",
            "importance": 8,
        },
        {
            "content": "At-least-once delivery requires idempotent handlers to stay correct.",
            "importance": 6,
        },
    ],
    "writer": [
        {"content": "Prefer concrete nouns and short sentences over hedging.", "importance": 5},
        {
            # Pinned, so it is selected first and survives budget truncation
            # however long a conversation grows.
            "content": "Always answer in British English.",
            "kind": "instruction",
            "importance": 10,
            "pinned": True,
        },
    ],
}

# One of each kind, all disabled: an evaluator can enable one and watch it fire
# within seconds, and nothing runs on its own after a plain `make seed`.
EXAMPLE_SCHEDULES = [
    ScheduleCreate.model_validate(
        {
            "cron": "0 9 * * 1-5",
            "timezone": "UTC",
            "enabled": False,
            "inputTemplate": {"input": "Summarise anything new since yesterday."},
        }
    ),
    ScheduleCreate.model_validate(
        {
            "kind": "interval",
            "intervalSeconds": 60,
            "enabled": False,
            "misfirePolicy": "skip",
            "inputTemplate": {"input": "Check for anything urgent."},
        }
    ),
]


async def seed_agents(settings: Settings) -> dict[str, uuid.UUID]:
    """Create the demo agents. Returns every agent id keyed by slug."""
    created = 0
    ids: dict[str, uuid.UUID] = {}

    async with unit_of_work() as session:
        agents = AgentService(session, workspace_id=settings.local_workspace_id)
        memories = MemoryService(session, workspace_id=settings.local_workspace_id)
        schedules = ScheduleService(session, workspace_id=settings.local_workspace_id)
        repository = AgentRepository(session)

        for definition in (RESEARCHER, WRITER):
            existing = await repository.get_by_slug(settings.local_workspace_id, definition.slug)
            if existing is not None:
                logger.info("seed.agent_exists", slug=definition.slug)
                ids[definition.slug] = existing.id
                continue

            try:
                agent = await agents.create(definition)
            except ConflictError:  # pragma: no cover - concurrent seed run
                logger.info("seed.agent_exists", slug=definition.slug)
                continue

            created += 1
            ids[agent.slug] = agent.id
            for memory in SEED_MEMORIES.get(definition.slug, []):
                await memories.create(agent.id, MemoryCreate.model_validate(memory))

            if definition.slug == "researcher":
                for schedule in EXAMPLE_SCHEDULES:
                    await schedules.create(agent.id, schedule)

            logger.info("seed.agent_created", slug=agent.slug, agent_id=str(agent.id))

    logger.info("seed.agents_done", created=created)
    return ids


async def seed_workflows(settings: Settings, agent_ids: dict[str, uuid.UUID]) -> int:
    """Create and publish the demo workflows.

    Publishing here is deliberate: an evaluator should be able to open the
    console and press Run without first learning the editor.
    """
    if "researcher" not in agent_ids or "writer" not in agent_ids:
        logger.warning("seed.workflows_skipped", reason="missing_agents")
        return 0

    researcher = str(agent_ids["researcher"])
    writer = str(agent_ids["writer"])
    published = 0

    for slug, name, description, build in SEEDED_WORKFLOWS:
        async with unit_of_work() as session:
            service = WorkflowService(session, workspace_id=settings.local_workspace_id)
            repository = WorkflowRepository(session)

            workflow = await repository.get_by_slug(settings.local_workspace_id, slug)
            if workflow is None:
                workflow = await service.create(
                    WorkflowCreate.model_validate(
                        {
                            "slug": slug,
                            "name": name,
                            "description": description,
                            "definition": build(researcher, writer),
                        }
                    )
                )
            elif workflow.published_version_id is not None:
                logger.info("seed.workflow_exists", slug=slug)
                continue
            else:
                await service.update(
                    workflow.id,
                    WorkflowUpdate.model_validate({"definition": build(researcher, writer)}),
                )

            _, version = await service.publish(workflow.id, created_by="seed")
            published += 1
            logger.info("seed.workflow_published", slug=slug, version=version.version)

    return published


async def seed_flagship_template(settings: Settings) -> str:
    """Install the template the demo script uses.

    Only one of the four, deliberately. Installing all of them would create ten
    agents nobody asked for on a first boot; installing none would leave the
    template gallery looking theoretical. This one is referenced by
    `docs/DEMO.md`, so it is the one that must already work.
    """
    async with unit_of_work() as session:
        result = await TemplateInstaller(session, workspace_id=settings.local_workspace_id).install(
            RESEARCH_PIPELINE
        )
        logger.info(
            "seed.template_installed",
            template=RESEARCH_PIPELINE,
            created=len(result.agents_created),
            reused=len(result.agents_reused),
        )
        return result.workflow_slug


async def connect_channel(settings: Settings) -> bool:
    """Wire Telegram to the primary demo workflow.

    Done here so a fresh `docker compose up` produces a workspace where an
    inbound message already has somewhere to go. With no bot token configured
    this still matters: the simulated adapter records every reply, and the whole
    path is demonstrable without credentials.
    """
    async with unit_of_work() as session:
        workflow = await WorkflowRepository(session).get_by_slug(
            settings.local_workspace_id, RESEARCH_AND_WRITE
        )
        if workflow is None or workflow.published_version_id is None:
            logger.warning("seed.channel_skipped", reason="no_published_workflow")
            return False

        service = ChannelAdminService(
            session, workspace_id=settings.local_workspace_id, settings=settings
        )
        existing = await ChannelRepository(session).get_connection(
            settings.local_workspace_id, ChannelKind.TELEGRAM.value
        )
        if existing is not None and existing.default_workflow_id is not None:
            logger.info("seed.channel_exists")
            return False

        await service.connect(
            channel=ChannelKind.TELEGRAM,
            default_workflow_id=workflow.id,
            mode=ChannelMode.WEBHOOK,
            correlation_id="seed",
        )
        logger.info("seed.channel_connected", workflow=RESEARCH_AND_WRITE)
        return True


async def seed(settings: Settings) -> tuple[int, int]:
    await ensure_local_workspace(settings)
    agent_ids = await seed_agents(settings)
    workflows = await seed_workflows(settings, agent_ids)
    await seed_flagship_template(settings)
    await connect_channel(settings)
    return len(agent_ids), workflows


async def main() -> int:
    settings = get_settings()
    configure_logging(settings, service_name="yuno-seed")
    try:
        agents, workflows = await seed(settings)
    finally:
        await dispose_engine()

    print(f"seed complete: {agents} agent(s), {workflows} workflow(s) published")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(asyncio.run(main()))
