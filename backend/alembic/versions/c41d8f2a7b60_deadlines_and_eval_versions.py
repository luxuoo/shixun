"""add task deadlines and immutable evaluation versions

Revision ID: c41d8f2a7b60
Revises: 7bff16fe11d3
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa


revision = 'c41d8f2a7b60'
down_revision = '7bff16fe11d3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('tasks', sa.Column('due_at', sa.DateTime(), nullable=True))
    op.add_column('tasks', sa.Column('allow_late', sa.Boolean(), server_default=sa.true(), nullable=True))
    op.add_column('tasks', sa.Column('late_penalty', sa.Float(), server_default='10', nullable=True))
    op.add_column('submissions', sa.Column('is_late', sa.Boolean(), server_default=sa.false(), nullable=True))
    op.add_column('submissions', sa.Column('late_penalty', sa.Float(), server_default='0', nullable=True))
    op.add_column('scores', sa.Column('late_penalty', sa.Float(), server_default='0', nullable=True))
    op.add_column('eval_templates', sa.Column('active_snapshot_id', sa.Integer(), nullable=True))

    op.create_table(
        'eval_template_snapshots',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('template_id', sa.Integer(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('structure', sa.Text(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=True),
        sa.ForeignKeyConstraint(['template_id'], ['eval_templates.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('template_id', 'version', name='uq_eval_snapshot_template_version'),
    )
    op.create_index('idx_eval_snapshot_template', 'eval_template_snapshots', ['template_id'])
    with op.batch_alter_table('eval_records') as batch_op:
        batch_op.add_column(sa.Column('snapshot_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'fk_eval_records_snapshot', 'eval_template_snapshots',
            ['snapshot_id'], ['id'], ondelete='CASCADE',
        )
    with op.batch_alter_table('eval_snapshots') as batch_op:
        batch_op.add_column(sa.Column('snapshot_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'fk_eval_snapshots_snapshot', 'eval_template_snapshots',
            ['snapshot_id'], ['id'], ondelete='CASCADE',
        )


def downgrade() -> None:
    with op.batch_alter_table('eval_snapshots') as batch_op:
        batch_op.drop_constraint('fk_eval_snapshots_snapshot', type_='foreignkey')
        batch_op.drop_column('snapshot_id')
    with op.batch_alter_table('eval_records') as batch_op:
        batch_op.drop_constraint('fk_eval_records_snapshot', type_='foreignkey')
        batch_op.drop_column('snapshot_id')
    op.drop_index('idx_eval_snapshot_template', table_name='eval_template_snapshots')
    op.drop_table('eval_template_snapshots')
    with op.batch_alter_table('eval_templates') as batch_op:
        batch_op.drop_column('active_snapshot_id')
    with op.batch_alter_table('scores') as batch_op:
        batch_op.drop_column('late_penalty')
    with op.batch_alter_table('submissions') as batch_op:
        batch_op.drop_column('late_penalty')
        batch_op.drop_column('is_late')
    with op.batch_alter_table('tasks') as batch_op:
        batch_op.drop_column('late_penalty')
        batch_op.drop_column('allow_late')
        batch_op.drop_column('due_at')
