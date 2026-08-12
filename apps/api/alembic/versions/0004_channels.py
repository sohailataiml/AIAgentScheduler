"""External channels: connections, inbound update ledger, outbound delivery state.

Additive only. Every existing row keeps working:

* `channel_connections` and `channel_updates` are new tables;
* the new `channel_outputs` columns all carry server defaults, so rows written
  by Milestone 2 become `attempt=0, max_attempts=5, simulated=false` with no
  backfill;
* `channel_outputs.status` widens from `pending|sent|failed` to include the
  three delivery states. Autogenerate does not notice a changed CHECK
  expression, so the drop/recreate below is written by hand;
* `channel_outputs.run_id` and `run_node_id` widen to nullable, because a reply
  to `/help` or a refusal is owed to a chat without any run existing.

The downgrade is genuinely reversible rather than merely present. It deletes
outputs that only Milestone 5 can produce - the ones with no run, and the ones
in a delivery state the old CHECK forbids - because leaving them would make
`NOT NULL` and the narrower constraint fail on any database that has actually
run this milestone.

Revision ID: 0004_channels
Revises: 0003_platform_primitives
Create Date: 2026-08-11 22:41:27.234714+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_channels"
down_revision: str | None = "0003_platform_primitives"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_OUTPUT_STATUSES = "'pending', 'sent', 'failed'"
_NEW_OUTPUT_STATUSES = "'pending', 'leased', 'retry_wait', 'sent', 'failed', 'dead_letter'"


def upgrade() -> None:
    op.create_table(
        "channel_connections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column(
            "channel", sa.String(length=32), server_default=sa.text("'telegram'"), nullable=False
        ),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'active'"), nullable=False
        ),
        sa.Column(
            "mode", sa.String(length=16), server_default=sa.text("'webhook'"), nullable=False
        ),
        sa.Column(
            "external_id", sa.String(length=64), server_default=sa.text("''"), nullable=False
        ),
        sa.Column(
            "display_name", sa.String(length=120), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("default_workflow_id", sa.UUID(), nullable=True),
        sa.Column("default_agent_id", sa.UUID(), nullable=True),
        sa.Column(
            "allowed_chat_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "webhook_registered", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("webhook_url", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("poll_offset", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_outbound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('telegram')", name=op.f("ck_channel_connections_channel_valid")
        ),
        sa.CheckConstraint(
            "mode IN ('webhook', 'polling')", name=op.f("ck_channel_connections_mode_valid")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_channel_connections_status_valid")
        ),
        sa.CheckConstraint(
            "poll_offset >= 0", name=op.f("ck_channel_connections_poll_offset_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["default_agent_id"],
            ["agents.id"],
            name=op.f("fk_channel_connections_default_agent_id_agents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["default_workflow_id"],
            ["workflows.id"],
            name=op.f("fk_channel_connections_default_workflow_id_workflows"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_channel_connections_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_channel_connections")),
        sa.UniqueConstraint(
            "workspace_id", "channel", name="uq_channel_connections_workspace_channel"
        ),
    )
    op.create_index(
        "ix_channel_connections_workspace_id", "channel_connections", ["workspace_id"], unique=False
    )

    op.create_table(
        "channel_updates",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=True),
        sa.Column(
            "channel", sa.String(length=32), server_default=sa.text("'telegram'"), nullable=False
        ),
        sa.Column("external_update_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.String(length=64), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "external_message_id",
            sa.String(length=64),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("sender", sa.String(length=120), server_default=sa.text("''"), nullable=False),
        sa.Column("kind", sa.String(length=32), server_default=sa.text("'message'"), nullable=False),
        sa.Column("command", sa.String(length=32), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'accepted'"), nullable=False
        ),
        sa.Column("reason", sa.String(length=64), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "attachments",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("text_chars", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column(
            "correlation_id", sa.String(length=64), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('telegram')", name=op.f("ck_channel_updates_channel_valid")
        ),
        sa.CheckConstraint(
            "status IN ('accepted', 'ignored', 'rejected')",
            name=op.f("ck_channel_updates_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["channel_connections.id"],
            name=op.f("fk_channel_updates_connection_id_channel_connections"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["workflow_runs.id"],
            name=op.f("fk_channel_updates_run_id_workflow_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_channel_updates_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_channel_updates")),
        sa.UniqueConstraint(
            "workspace_id",
            "channel",
            "external_update_id",
            name="uq_channel_updates_external_update_id",
        ),
    )
    op.create_index("ix_channel_updates_chat_id", "channel_updates", ["chat_id"], unique=False)
    op.create_index(
        "ix_channel_updates_workspace_id_received_at",
        "channel_updates",
        ["workspace_id", "received_at"],
        unique=False,
    )

    # --- channel_outputs becomes a delivery state machine ------------------
    op.add_column("channel_outputs", sa.Column("dedupe_key", sa.String(length=200), nullable=True))
    op.add_column(
        "channel_outputs", sa.Column("available_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "channel_outputs",
        sa.Column("attempt", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "channel_outputs",
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("5"), nullable=False),
    )
    op.add_column("channel_outputs", sa.Column("lease_owner", sa.UUID(), nullable=True))
    op.add_column(
        "channel_outputs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "channel_outputs",
        sa.Column(
            "external_message_id",
            sa.String(length=64),
            server_default=sa.text("''"),
            nullable=False,
        ),
    )
    op.add_column(
        "channel_outputs",
        sa.Column(
            "reply_to_external_id",
            sa.String(length=64),
            server_default=sa.text("''"),
            nullable=False,
        ),
    )
    op.add_column(
        "channel_outputs",
        sa.Column("segments", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "channel_outputs",
        sa.Column("simulated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.alter_column("channel_outputs", "run_id", existing_type=sa.UUID(), nullable=True)
    op.alter_column("channel_outputs", "run_node_id", existing_type=sa.UUID(), nullable=True)

    # Deliberately no backfill of `available_at`.
    #
    # A row written before this milestone records what a workflow decided to
    # send at a time when nothing could send it. Marking those rows due would
    # queue historical replies for delivery - answering a conversation that
    # ended days ago, or, for the console-started runs that have no chat at all,
    # producing a wall of dead letters that describe a failure which never
    # happened. Leaving `available_at` NULL keeps them out of the claim query
    # (`available_at <= now` is never true for NULL) and out of the sweep, so
    # they stay exactly what they were: a durable record of an undelivered
    # message. Everything written from now on sets the column explicitly.

    # Autogenerate cannot see a changed CHECK expression: drop and recreate.
    op.drop_constraint(
        op.f("ck_channel_outputs_status_valid"), "channel_outputs", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_channel_outputs_status_valid"),
        "channel_outputs",
        f"status IN ({_NEW_OUTPUT_STATUSES})",
    )

    op.create_index(
        "ix_channel_outputs_claimable", "channel_outputs", ["status", "available_at"], unique=False
    )
    op.create_index(
        "ix_channel_outputs_lease_expires_at", "channel_outputs", ["lease_expires_at"], unique=False
    )
    op.create_unique_constraint(
        "uq_channel_outputs_dedupe_key", "channel_outputs", ["workspace_id", "dedupe_key"]
    )
    op.create_check_constraint(
        op.f("ck_channel_outputs_attempt_non_negative"), "channel_outputs", "attempt >= 0"
    )
    op.create_check_constraint(
        op.f("ck_channel_outputs_max_attempts_positive"), "channel_outputs", "max_attempts >= 1"
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_channel_outputs_max_attempts_positive"), "channel_outputs", type_="check"
    )
    op.drop_constraint(
        op.f("ck_channel_outputs_attempt_non_negative"), "channel_outputs", type_="check"
    )
    op.drop_constraint("uq_channel_outputs_dedupe_key", "channel_outputs", type_="unique")
    op.drop_index("ix_channel_outputs_lease_expires_at", table_name="channel_outputs")
    op.drop_index("ix_channel_outputs_claimable", table_name="channel_outputs")

    # A row without a run, or in a delivery state the old CHECK never knew, can
    # only have been produced by this milestone. Narrowing the column and the
    # constraint over the top of one would fail, so they are removed first.
    op.execute("DELETE FROM channel_outputs WHERE run_id IS NULL OR run_node_id IS NULL")
    op.execute(
        "UPDATE channel_outputs SET status = 'pending' "
        "WHERE status IN ('leased', 'retry_wait')"
    )
    op.execute("UPDATE channel_outputs SET status = 'failed' WHERE status = 'dead_letter'")

    op.drop_constraint(
        op.f("ck_channel_outputs_status_valid"), "channel_outputs", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_channel_outputs_status_valid"),
        "channel_outputs",
        f"status IN ({_OLD_OUTPUT_STATUSES})",
    )

    op.alter_column("channel_outputs", "run_node_id", existing_type=sa.UUID(), nullable=False)
    op.alter_column("channel_outputs", "run_id", existing_type=sa.UUID(), nullable=False)
    op.drop_column("channel_outputs", "simulated")
    op.drop_column("channel_outputs", "segments")
    op.drop_column("channel_outputs", "reply_to_external_id")
    op.drop_column("channel_outputs", "external_message_id")
    op.drop_column("channel_outputs", "lease_expires_at")
    op.drop_column("channel_outputs", "lease_owner")
    op.drop_column("channel_outputs", "max_attempts")
    op.drop_column("channel_outputs", "attempt")
    op.drop_column("channel_outputs", "available_at")
    op.drop_column("channel_outputs", "dedupe_key")

    op.drop_index("ix_channel_updates_workspace_id_received_at", table_name="channel_updates")
    op.drop_index("ix_channel_updates_chat_id", table_name="channel_updates")
    op.drop_table("channel_updates")
    op.drop_index("ix_channel_connections_workspace_id", table_name="channel_connections")
    op.drop_table("channel_connections")
