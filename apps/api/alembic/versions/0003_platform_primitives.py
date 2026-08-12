"""Platform primitives: durable messaging, schedule occurrences, memory threads, guardrail decisions.

Additive only. Existing agents, workflows, runs, schedules, and memories keep
working unchanged:

* new `agent_schedules` columns carry server defaults, so existing cron rows
  become `kind='cron'` with no backfill;
* `agent_schedules.agent_id` is widened to nullable so a schedule can target a
  workflow instead, guarded by a check that one of the two is present;
* new `memories` columns default to empty/false, and the `kind` check is
  widened to admit `working` memory.

Revision ID: 0003_platform_primitives
Revises: 0002_workflow_graph
Create Date: 2026-08-11 14:44:23.133538+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0003_platform_primitives'
down_revision: str | None = '0002_workflow_graph'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('conversation_summaries',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('agent_id', sa.UUID(), nullable=False),
    sa.Column('conversation_id', sa.String(length=120), nullable=False),
    sa.Column('summary', sa.Text(), server_default=sa.text("''"), nullable=False),
    sa.Column('message_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('covered_through_sequence', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_summarised_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('message_count >= 0', name=op.f('ck_conversation_summaries_message_count_non_negative')),
    sa.ForeignKeyConstraint(['agent_id'], ['agents.id'], name=op.f('fk_conversation_summaries_agent_id_agents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_conversation_summaries_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_conversation_summaries')),
    sa.UniqueConstraint('agent_id', 'conversation_id', name='uq_conversation_summaries_agent_conversation')
    )
    op.create_index('ix_conversation_summaries_workspace_id_updated_at', 'conversation_summaries', ['workspace_id', 'updated_at'], unique=False)
    op.create_table('schedule_occurrences',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('schedule_id', sa.UUID(), nullable=False),
    sa.Column('scheduled_for', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('attempt', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('lease_owner', sa.UUID(), nullable=True),
    sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('run_id', sa.UUID(), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'leased', 'started', 'skipped', 'failed')", name=op.f('ck_schedule_occurrences_status_valid')),
    sa.CheckConstraint('attempt >= 0', name=op.f('ck_schedule_occurrences_attempt_non_negative')),
    sa.ForeignKeyConstraint(['schedule_id'], ['agent_schedules.id'], name=op.f('fk_schedule_occurrences_schedule_id_agent_schedules'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_schedule_occurrences_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_schedule_occurrences')),
    sa.UniqueConstraint('schedule_id', 'scheduled_for', name='uq_schedule_occurrences_schedule_id_scheduled_for')
    )
    op.create_index('ix_schedule_occurrences_claimable', 'schedule_occurrences', ['status', 'scheduled_for'], unique=False)
    op.create_index('ix_schedule_occurrences_lease_expires_at', 'schedule_occurrences', ['lease_expires_at'], unique=False)
    op.create_table('agent_messages',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('workflow_run_id', sa.UUID(), nullable=True),
    sa.Column('from_execution_id', sa.UUID(), nullable=True),
    sa.Column('from_agent_id', sa.UUID(), nullable=True),
    sa.Column('to_agent_id', sa.UUID(), nullable=False),
    sa.Column('message_type', sa.String(length=16), server_default=sa.text("'task'"), nullable=False),
    sa.Column('subject', sa.String(length=200), server_default=sa.text("''"), nullable=False),
    sa.Column('payload_json', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('dedupe_key', sa.String(length=200), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=False),
    sa.Column('causation_id', sa.String(length=64), server_default=sa.text("''"), nullable=False),
    sa.Column('delivery_attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('delivered_run_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("message_type IN ('task', 'result', 'revision', 'notice')", name=op.f('ck_agent_messages_message_type_valid')),
    sa.CheckConstraint("status IN ('pending', 'delivered', 'dead_letter', 'cancelled')", name=op.f('ck_agent_messages_status_valid')),
    sa.CheckConstraint('delivery_attempts >= 0', name=op.f('ck_agent_messages_delivery_attempts_non_negative')),
    sa.ForeignKeyConstraint(['from_agent_id'], ['agents.id'], name=op.f('fk_agent_messages_from_agent_id_agents'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['to_agent_id'], ['agents.id'], name=op.f('fk_agent_messages_to_agent_id_agents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_run_id'], ['workflow_runs.id'], name=op.f('fk_agent_messages_workflow_run_id_workflow_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_agent_messages_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_messages')),
    sa.UniqueConstraint('workspace_id', 'dedupe_key', name='uq_agent_messages_dedupe_key')
    )
    op.create_index('ix_agent_messages_run_id_created_at', 'agent_messages', ['workflow_run_id', 'created_at'], unique=False)
    op.create_index('ix_agent_messages_to_agent_id_status', 'agent_messages', ['to_agent_id', 'status'], unique=False)
    op.create_index('ix_agent_messages_workspace_id_created_at', 'agent_messages', ['workspace_id', 'created_at'], unique=False)
    op.create_table('guardrail_decisions',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('agent_id', sa.UUID(), nullable=True),
    sa.Column('run_id', sa.UUID(), nullable=True),
    sa.Column('run_node_id', sa.UUID(), nullable=True),
    sa.Column('stage', sa.String(length=24), nullable=False),
    sa.Column('decision', sa.String(length=24), nullable=False),
    sa.Column('rule', sa.String(length=64), nullable=False),
    sa.Column('reason', sa.Text(), server_default=sa.text("''"), nullable=False),
    sa.Column('subject', sa.String(length=64), server_default=sa.text("''"), nullable=False),
    sa.Column('match_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('content_hash', sa.String(length=64), server_default=sa.text("''"), nullable=False),
    sa.Column('policy_snapshot_json', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), server_default=sa.text("''"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("decision IN ('allow', 'block', 'redact', 'require_approval')", name=op.f('ck_guardrail_decisions_decision_valid')),
    sa.CheckConstraint("stage IN ('ingress', 'pre_runtime', 'tool_request', 'message_request', 'egress')", name=op.f('ck_guardrail_decisions_stage_valid')),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], name=op.f('fk_guardrail_decisions_run_id_workflow_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_guardrail_decisions_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_guardrail_decisions'))
    )
    op.create_index('ix_guardrail_decisions_agent_id_stage', 'guardrail_decisions', ['agent_id', 'stage'], unique=False)
    op.create_index('ix_guardrail_decisions_run_id', 'guardrail_decisions', ['run_id'], unique=False)
    op.create_index('ix_guardrail_decisions_workspace_id_created_at', 'guardrail_decisions', ['workspace_id', 'created_at'], unique=False)
    op.create_table('dead_letters',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('message_id', sa.UUID(), nullable=False),
    sa.Column('reason', sa.String(length=64), nullable=False),
    sa.Column('detail', sa.Text(), server_default=sa.text("''"), nullable=False),
    sa.Column('payload_snapshot', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('failed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('replayed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['message_id'], ['agent_messages.id'], name=op.f('fk_dead_letters_message_id_agent_messages'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_dead_letters_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_dead_letters')),
    sa.UniqueConstraint('message_id', name='uq_dead_letters_message_id')
    )
    op.create_index('ix_dead_letters_workspace_id_failed_at', 'dead_letters', ['workspace_id', 'failed_at'], unique=False)
    op.create_table('outbox_messages',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('message_id', sa.UUID(), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('available_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('attempt', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('max_attempts', sa.Integer(), server_default=sa.text('5'), nullable=False),
    sa.Column('lease_owner', sa.UUID(), nullable=True),
    sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'leased', 'retry_wait', 'delivered', 'dead_letter')", name=op.f('ck_outbox_messages_status_valid')),
    sa.CheckConstraint('attempt >= 0', name=op.f('ck_outbox_messages_attempt_non_negative')),
    sa.CheckConstraint('max_attempts >= 1', name=op.f('ck_outbox_messages_max_attempts_positive')),
    sa.ForeignKeyConstraint(['message_id'], ['agent_messages.id'], name=op.f('fk_outbox_messages_message_id_agent_messages'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_outbox_messages_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_outbox_messages')),
    sa.UniqueConstraint('message_id', name='uq_outbox_messages_message_id')
    )
    op.create_index('ix_outbox_messages_claimable', 'outbox_messages', ['status', 'available_at'], unique=False)
    op.create_index('ix_outbox_messages_lease_expires_at', 'outbox_messages', ['lease_expires_at'], unique=False)
    op.add_column('agent_schedules', sa.Column('workflow_id', sa.UUID(), nullable=True))
    op.add_column('agent_schedules', sa.Column('kind', sa.String(length=16), server_default=sa.text("'cron'"), nullable=False))
    op.add_column('agent_schedules', sa.Column('interval_seconds', sa.Integer(), nullable=True))
    op.add_column('agent_schedules', sa.Column('run_at', sa.DateTime(timezone=True), nullable=True))
    op.alter_column('agent_schedules', 'agent_id',
               existing_type=sa.UUID(),
               nullable=True)
    op.alter_column('agent_schedules', 'cron',
               existing_type=sa.VARCHAR(length=100),
               server_default=sa.text("''"),
               existing_nullable=False)
    op.create_foreign_key(op.f('fk_agent_schedules_workflow_id_workflows'), 'agent_schedules', 'workflows', ['workflow_id'], ['id'], ondelete='CASCADE')
    op.create_check_constraint(op.f('ck_agent_schedules_interval_at_least_30s'), 'agent_schedules', 'interval_seconds IS NULL OR interval_seconds >= 30')
    op.create_check_constraint(op.f('ck_agent_schedules_kind_has_its_setting'), 'agent_schedules', "(kind <> 'cron' OR cron <> '') AND (kind <> 'interval' OR interval_seconds IS NOT NULL) AND (kind <> 'one_shot' OR run_at IS NOT NULL)")
    op.create_check_constraint(op.f('ck_agent_schedules_kind_valid'), 'agent_schedules', "kind IN ('cron', 'interval', 'one_shot')")
    op.create_check_constraint(op.f('ck_agent_schedules_schedule_has_a_target'), 'agent_schedules', 'agent_id IS NOT NULL OR workflow_id IS NOT NULL')
    op.add_column('memories', sa.Column('conversation_id', sa.String(length=120), server_default=sa.text("''"), nullable=False))
    op.add_column('memories', sa.Column('pinned', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.create_index('ix_memories_agent_id_conversation_id', 'memories', ['agent_id', 'conversation_id'], unique=False)
    # Widen the kind check for working memory. Autogenerate compares check
    # constraints by name only, so this has to be spelled out.
    op.drop_constraint(op.f('ck_memories_kind_valid'), 'memories', type_='check')
    op.create_check_constraint(
        'kind_valid', 'memories',
        "kind IN ('fact', 'summary', 'instruction', 'working')",
    )
    # A run may now be started by a delivered agent-to-agent message.
    op.drop_constraint(op.f('ck_workflow_runs_trigger_type_valid'), 'workflow_runs', type_='check')
    op.create_check_constraint(
        'trigger_type_valid', 'workflow_runs',
        "trigger_type IN ('agent_test', 'manual', 'ui', 'telegram', 'schedule', 'message')",
    )


def downgrade() -> None:
    # Rows created by features this migration introduces have to be dealt with
    # before their constraints can be narrowed again, or the downgrade fails on
    # the first database that actually used them.
    #
    # A run started by a delivered message keeps its history and becomes
    # `manual`. Its `trigger_ref` still reads `message:<id>`, so the provenance
    # survives even though the label is less precise - losing a whole run's
    # history to a schema downgrade would be far worse than losing one word.
    op.execute(
        "UPDATE workflow_runs SET trigger_type = 'manual' WHERE trigger_type = 'message'"
    )
    # Working memory is explicitly short-lived scratch state that the summariser
    # deletes as a matter of course, and this migration removes the thread it
    # belongs to. Promoting it to a durable `fact` would be a lie, so it goes.
    op.execute("DELETE FROM memories WHERE kind = 'working'")
    # An interval or one-shot schedule cannot be expressed once its columns are
    # gone: it would come back as a cron schedule with an empty expression,
    # which the upgrade then refuses. Keeping a mangled row an operator might
    # re-enable is worse than removing a configuration that is cheap to
    # recreate, so non-cron schedules are dropped along with their occurrences.
    op.execute("DELETE FROM agent_schedules WHERE kind <> 'cron' OR cron = ''")
    # Likewise a schedule that targets a workflow rather than an agent: the old
    # schema requires `agent_id`, and there is nothing truthful to put there.
    op.execute("DELETE FROM agent_schedules WHERE agent_id IS NULL")

    op.drop_constraint(op.f('ck_workflow_runs_trigger_type_valid'), 'workflow_runs', type_='check')
    op.create_check_constraint(
        'trigger_type_valid', 'workflow_runs',
        "trigger_type IN ('agent_test', 'manual', 'ui', 'telegram', 'schedule')",
    )
    op.drop_constraint(op.f('ck_memories_kind_valid'), 'memories', type_='check')
    op.create_check_constraint(
        'kind_valid', 'memories', "kind IN ('fact', 'summary', 'instruction')"
    )
    op.drop_index('ix_memories_agent_id_conversation_id', table_name='memories')
    op.drop_column('memories', 'pinned')
    op.drop_column('memories', 'conversation_id')
    op.drop_constraint(op.f('ck_agent_schedules_schedule_has_a_target'), 'agent_schedules', type_='check')
    op.drop_constraint(op.f('ck_agent_schedules_kind_valid'), 'agent_schedules', type_='check')
    op.drop_constraint(op.f('ck_agent_schedules_kind_has_its_setting'), 'agent_schedules', type_='check')
    op.drop_constraint(op.f('ck_agent_schedules_interval_at_least_30s'), 'agent_schedules', type_='check')
    op.drop_constraint(op.f('fk_agent_schedules_workflow_id_workflows'), 'agent_schedules', type_='foreignkey')
    op.alter_column('agent_schedules', 'cron',
               existing_type=sa.VARCHAR(length=100),
               server_default=None,
               existing_nullable=False)
    op.alter_column('agent_schedules', 'agent_id',
               existing_type=sa.UUID(),
               nullable=False)
    op.drop_column('agent_schedules', 'run_at')
    op.drop_column('agent_schedules', 'interval_seconds')
    op.drop_column('agent_schedules', 'kind')
    op.drop_column('agent_schedules', 'workflow_id')
    op.drop_index('ix_outbox_messages_lease_expires_at', table_name='outbox_messages')
    op.drop_index('ix_outbox_messages_claimable', table_name='outbox_messages')
    op.drop_table('outbox_messages')
    op.drop_index('ix_dead_letters_workspace_id_failed_at', table_name='dead_letters')
    op.drop_table('dead_letters')
    op.drop_index('ix_guardrail_decisions_workspace_id_created_at', table_name='guardrail_decisions')
    op.drop_index('ix_guardrail_decisions_run_id', table_name='guardrail_decisions')
    op.drop_index('ix_guardrail_decisions_agent_id_stage', table_name='guardrail_decisions')
    op.drop_table('guardrail_decisions')
    op.drop_index('ix_agent_messages_workspace_id_created_at', table_name='agent_messages')
    op.drop_index('ix_agent_messages_to_agent_id_status', table_name='agent_messages')
    op.drop_index('ix_agent_messages_run_id_created_at', table_name='agent_messages')
    op.drop_table('agent_messages')
    op.drop_index('ix_schedule_occurrences_lease_expires_at', table_name='schedule_occurrences')
    op.drop_index('ix_schedule_occurrences_claimable', table_name='schedule_occurrences')
    op.drop_table('schedule_occurrences')
    op.drop_index('ix_conversation_summaries_workspace_id_updated_at', table_name='conversation_summaries')
    op.drop_table('conversation_summaries')
