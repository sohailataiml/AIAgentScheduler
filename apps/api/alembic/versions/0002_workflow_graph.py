"""Workflow graph: workflows, immutable versions, run edges, loop counters, channel outputs.

Additive only. Existing Milestone 1 agent test-turn runs keep working: the new
workflow_runs columns are nullable or carry server defaults, and the
`run_has_a_source` check is satisfied by their existing agent_id.

Revision ID: 0002_workflow_graph
Revises: 0001_initial
Create Date: 2026-08-11 07:19:23.778506+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0002_workflow_graph'
down_revision: str | None = '0001_initial'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('workflows',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('slug', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), server_default=sa.text("''"), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'active'"), nullable=False),
    sa.Column('draft_definition_json', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('published_version_id', sa.UUID(), nullable=True),
    sa.Column('latest_version', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.CheckConstraint("status IN ('active', 'archived')", name=op.f('ck_workflows_status_valid')),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_workflows_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflows')),
    sa.UniqueConstraint('workspace_id', 'slug', name='uq_workflows_workspace_id_slug')
    )
    op.create_index('ix_workflows_workspace_id_status', 'workflows', ['workspace_id', 'status'], unique=False)
    op.create_table('workflow_versions',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('workflow_id', sa.UUID(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('definition_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'published'"), nullable=False),
    sa.Column('created_by', sa.String(length=120), server_default=sa.text("''"), nullable=False),
    sa.Column('notes', sa.Text(), server_default=sa.text("''"), nullable=False),
    sa.Column('definition_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('published', 'superseded')", name=op.f('ck_workflow_versions_status_valid')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_workflow_versions_version_positive')),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], name=op.f('fk_workflow_versions_workflow_id_workflows'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_workflow_versions_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_versions')),
    sa.UniqueConstraint('workflow_id', 'version', name='uq_workflow_versions_workflow_id_version')
    )
    op.create_index('ix_workflow_versions_workspace_id_created_at', 'workflow_versions', ['workspace_id', 'created_at'], unique=False)
    op.create_table('channel_outputs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('run_id', sa.UUID(), nullable=False),
    sa.Column('run_node_id', sa.UUID(), nullable=False),
    sa.Column('channel', sa.String(length=32), server_default=sa.text("'telegram'"), nullable=False),
    sa.Column('destination', sa.String(length=120), server_default=sa.text("''"), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'sent', 'failed')", name=op.f('ck_channel_outputs_status_valid')),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], name=op.f('fk_channel_outputs_run_id_workflow_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_channel_outputs_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_channel_outputs')),
    sa.UniqueConstraint('run_id', 'run_node_id', name='uq_channel_outputs_run_id_run_node_id')
    )
    op.create_index('ix_channel_outputs_status_created_at', 'channel_outputs', ['status', 'created_at'], unique=False)
    op.create_table('run_edges',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('run_id', sa.UUID(), nullable=False),
    sa.Column('edge_id', sa.String(length=64), nullable=False),
    sa.Column('source_key', sa.String(length=64), nullable=False),
    sa.Column('target_key', sa.String(length=64), nullable=False),
    sa.Column('source_iteration', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('target_iteration', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('resolution', sa.String(length=16), nullable=False),
    sa.Column('source_run_node_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("resolution IN ('taken', 'skipped')", name=op.f('ck_run_edges_resolution_valid')),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], name=op.f('fk_run_edges_run_id_workflow_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_run_edges_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_run_edges')),
    sa.UniqueConstraint('run_id', 'edge_id', 'source_iteration', name='uq_run_edges_run_id_edge_id_source_iteration')
    )
    op.create_index('ix_run_edges_run_id_target_key_target_iteration', 'run_edges', ['run_id', 'target_key', 'target_iteration'], unique=False)
    op.create_table('run_loop_counters',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('workspace_id', sa.UUID(), nullable=False),
    sa.Column('run_id', sa.UUID(), nullable=False),
    sa.Column('loop_key', sa.String(length=200), nullable=False),
    sa.Column('iteration', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('max_iterations', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('iteration >= 0', name=op.f('ck_run_loop_counters_iteration_non_negative')),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], name=op.f('fk_run_loop_counters_run_id_workflow_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_run_loop_counters_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_run_loop_counters')),
    sa.UniqueConstraint('run_id', 'loop_key', name='uq_run_loop_counters_run_id_loop_key')
    )
    op.add_column('workflow_runs', sa.Column('workflow_id', sa.UUID(), nullable=True))
    op.add_column('workflow_runs', sa.Column('node_execution_count', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('workflow_runs', sa.Column('max_node_executions', sa.Integer(), server_default=sa.text('50'), nullable=False))
    op.create_index('ix_workflow_runs_status_deadline_at', 'workflow_runs', ['status', 'deadline_at'], unique=False)
    op.create_index('ix_workflow_runs_workflow_id_created_at', 'workflow_runs', ['workflow_id', 'created_at'], unique=False)
    op.create_foreign_key(op.f('fk_workflow_runs_workflow_version_id_workflow_versions'), 'workflow_runs', 'workflow_versions', ['workflow_version_id'], ['id'], ondelete='RESTRICT')
    op.create_foreign_key(op.f('fk_workflow_runs_workflow_id_workflows'), 'workflow_runs', 'workflows', ['workflow_id'], ['id'], ondelete='SET NULL')
    op.create_check_constraint(op.f('ck_workflow_runs_node_execution_count_non_negative'), 'workflow_runs', 'node_execution_count >= 0')
    op.create_check_constraint(op.f('ck_workflow_runs_run_has_a_source'), 'workflow_runs', 'workflow_version_id IS NOT NULL OR agent_id IS NOT NULL')


def downgrade() -> None:
    op.drop_constraint(op.f('ck_workflow_runs_run_has_a_source'), 'workflow_runs', type_='check')
    op.drop_constraint(op.f('ck_workflow_runs_node_execution_count_non_negative'), 'workflow_runs', type_='check')
    op.drop_constraint(op.f('fk_workflow_runs_workflow_id_workflows'), 'workflow_runs', type_='foreignkey')
    op.drop_constraint(op.f('fk_workflow_runs_workflow_version_id_workflow_versions'), 'workflow_runs', type_='foreignkey')
    op.drop_index('ix_workflow_runs_workflow_id_created_at', table_name='workflow_runs')
    op.drop_index('ix_workflow_runs_status_deadline_at', table_name='workflow_runs')
    op.drop_column('workflow_runs', 'max_node_executions')
    op.drop_column('workflow_runs', 'node_execution_count')
    op.drop_column('workflow_runs', 'workflow_id')
    op.drop_table('run_loop_counters')
    op.drop_index('ix_run_edges_run_id_target_key_target_iteration', table_name='run_edges')
    op.drop_table('run_edges')
    op.drop_index('ix_channel_outputs_status_created_at', table_name='channel_outputs')
    op.drop_table('channel_outputs')
    op.drop_index('ix_workflow_versions_workspace_id_created_at', table_name='workflow_versions')
    op.drop_table('workflow_versions')
    op.drop_index('ix_workflows_workspace_id_status', table_name='workflows')
    op.drop_table('workflows')
