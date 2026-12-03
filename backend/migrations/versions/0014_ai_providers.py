"""AI providers and models (ADR-0008, #31).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column[sa.DateTime]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "ai_providers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("external", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("api_key_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("key_id", sa.String(16), nullable=True),
        *_timestamps(),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('openai_compatible', 'ollama')", name=op.f("ck_ai_providers_kind_valid")
        ),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 64", name=op.f("ck_ai_providers_name_length")
        ),
        sa.CheckConstraint("base_url ~ '^https?://'", name=op.f("ck_ai_providers_base_url_scheme")),
        sa.CheckConstraint(
            "(api_key_ciphertext IS NULL) = (key_id IS NULL)",
            name=op.f("ck_ai_providers_api_key_complete"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_providers")),
        sa.UniqueConstraint("name", name=op.f("uq_ai_providers_name")),
    )
    op.create_table(
        "ai_models",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("structured_output", sa.String(16), nullable=False),
        sa.Column("context_tokens", sa.Integer(), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "structured_output IN ('json_schema', 'json_object')",
            name=op.f("ck_ai_models_output_valid"),
        ),
        sa.CheckConstraint(
            "context_tokens BETWEEN 512 AND 2000000", name=op.f("ck_ai_models_context_range")
        ),
        sa.CheckConstraint(
            "max_output_tokens BETWEEN 16 AND 65536", name=op.f("ck_ai_models_output_range")
        ),
        sa.CheckConstraint(
            "max_output_tokens < context_tokens", name=op.f("ck_ai_models_output_below_context")
        ),
        sa.CheckConstraint(
            "timeout_seconds BETWEEN 5 AND 600", name=op.f("ck_ai_models_timeout_range")
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["ai_providers.id"],
            name=op.f("fk_ai_models_provider_id_ai_providers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_models")),
        sa.UniqueConstraint("provider_id", "name", name=op.f("uq_ai_models_provider_id")),
    )
    op.create_index(op.f("ix_ai_models_provider_id"), "ai_models", ["provider_id"])


def downgrade() -> None:
    op.drop_table("ai_models")
    op.drop_table("ai_providers")
