"""create telemetry samples

One row per saved live CPU and memory reading (see TelemetrySample in
aether_api/db_models.py). Adds a table only; the experiment tables from 0001
are not touched.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-12 22:40:47.968706

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('telemetry_samples',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('device_id', sa.Text(), nullable=False),
    sa.Column('collected_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('cpu_sample_s', sa.Double(), nullable=False),
    sa.Column('cpu_utilization_percent', sa.Double(), nullable=True),
    sa.Column('cpu_logical_count', sa.Integer(), nullable=True),
    sa.Column('memory_total_bytes', sa.BigInteger(), nullable=True),
    sa.Column('memory_available_bytes', sa.BigInteger(), nullable=True),
    sa.Column('memory_utilization_percent', sa.Double(), nullable=True),
    sa.Column('uptime_s', sa.Double(), nullable=True),
    sa.Column('unavailable_reasons', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.CheckConstraint("((cpu_utilization_percent IS NULL) = (unavailable_reasons ? 'cpu_utilization')) AND ((cpu_logical_count IS NULL) = (unavailable_reasons ? 'cpu_logical_count')) AND ((memory_total_bytes IS NULL) = (unavailable_reasons ? 'memory_total')) AND ((memory_available_bytes IS NULL) = (unavailable_reasons ? 'memory_available')) AND ((memory_utilization_percent IS NULL) = (unavailable_reasons ? 'memory_utilization')) AND ((uptime_s IS NULL) = (unavailable_reasons ? 'uptime'))", name=op.f('ck_telemetry_samples_unavailable_iff_reason')),
    sa.CheckConstraint("device_id ~ '^[0-9a-f]{32}$'", name=op.f('ck_telemetry_samples_device_id_format')),
    sa.CheckConstraint("jsonb_typeof(unavailable_reasons) = 'object'", name=op.f('ck_telemetry_samples_unavailable_reasons_is_object')),
    sa.CheckConstraint("uptime_s IS NULL OR (uptime_s >= 0 AND uptime_s <> 'NaN'::float8 AND uptime_s <> 'Infinity'::float8)", name=op.f('ck_telemetry_samples_uptime_finite_non_negative')),
    sa.CheckConstraint('cpu_logical_count IS NULL OR cpu_logical_count > 0', name=op.f('ck_telemetry_samples_cpu_logical_count_positive')),
    sa.CheckConstraint('cpu_sample_s >= 0.1 AND cpu_sample_s <= 5', name=op.f('ck_telemetry_samples_cpu_sample_s_range')),
    sa.CheckConstraint('cpu_utilization_percent IS NULL OR (cpu_utilization_percent >= 0 AND cpu_utilization_percent <= 100)', name=op.f('ck_telemetry_samples_cpu_utilization_range')),
    sa.CheckConstraint('memory_available_bytes IS NULL OR (memory_available_bytes >= 0 AND (memory_total_bytes IS NULL OR memory_available_bytes <= memory_total_bytes))', name=op.f('ck_telemetry_samples_memory_available_valid')),
    sa.CheckConstraint('memory_total_bytes IS NULL OR memory_total_bytes > 0', name=op.f('ck_telemetry_samples_memory_total_positive')),
    sa.CheckConstraint('memory_utilization_percent IS NULL OR (memory_utilization_percent >= 0 AND memory_utilization_percent <= 100)', name=op.f('ck_telemetry_samples_memory_utilization_range')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_telemetry_samples')),
    sa.UniqueConstraint('device_id', 'collected_at', name='uq_telemetry_samples_device_id_collected_at')
    )
    op.create_index(op.f('ix_telemetry_samples_collected_at'), 'telemetry_samples', ['collected_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_telemetry_samples_collected_at'), table_name='telemetry_samples')
    op.drop_table('telemetry_samples')
