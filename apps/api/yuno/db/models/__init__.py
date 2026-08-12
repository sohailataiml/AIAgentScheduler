"""SQLAlchemy models.

Importing this package registers every table on `Base.metadata`, which is what
Alembic autogenerate and the integration-test schema builder rely on.
"""

from __future__ import annotations

from yuno.db.models.agent import Agent, AgentSchedule
from yuno.db.models.channel import ChannelConnection, ChannelUpdate
from yuno.db.models.event import Event
from yuno.db.models.governance import (
    ConversationSummary,
    GuardrailDecisionRecord,
    ScheduleOccurrence,
)
from yuno.db.models.idempotency import IdempotencyKey
from yuno.db.models.memory import Memory
from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.models.workflow import (
    ChannelOutput,
    RunEdge,
    RunLoopCounter,
    Workflow,
    WorkflowVersion,
)
from yuno.db.models.workspace import Workspace

ALL_MODELS: tuple[type, ...] = (
    Workspace,
    Agent,
    AgentSchedule,
    Workflow,
    WorkflowVersion,
    WorkflowRun,
    RunNode,
    RunEdge,
    RunLoopCounter,
    ChannelOutput,
    ChannelConnection,
    ChannelUpdate,
    AgentMessage,
    OutboxMessage,
    DeadLetter,
    ScheduleOccurrence,
    ConversationSummary,
    GuardrailDecisionRecord,
    Memory,
    Event,
    IdempotencyKey,
)

__all__ = [
    "ALL_MODELS",
    "Agent",
    "AgentMessage",
    "AgentSchedule",
    "ChannelConnection",
    "ChannelOutput",
    "ChannelUpdate",
    "ConversationSummary",
    "DeadLetter",
    "Event",
    "GuardrailDecisionRecord",
    "IdempotencyKey",
    "Memory",
    "OutboxMessage",
    "RunEdge",
    "RunLoopCounter",
    "RunNode",
    "ScheduleOccurrence",
    "Workflow",
    "WorkflowRun",
    "WorkflowVersion",
    "Workspace",
]
