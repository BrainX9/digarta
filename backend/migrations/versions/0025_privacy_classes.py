"""Privacy classes of documents and AI models (0.5.0, ADR-0014).

Existing documents get class 1 (the strictest, decided by the PO); existing model connections
stay unclassified (NULL) and receive no document data until an admin classifies them.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("privacy_class", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_documents_privacy_class_valid"), "documents", "privacy_class BETWEEN 1 AND 3"
    )
    op.add_column("ai_models", sa.Column("privacy_class", sa.SmallInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_ai_models_privacy_class_valid"), "ai_models", "privacy_class BETWEEN 1 AND 3"
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "default_document_class", sa.SmallInteger(), server_default=sa.text("1"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_default_class_valid"),
        "system_settings",
        "default_document_class BETWEEN 1 AND 3",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_system_settings_default_class_valid"), "system_settings", type_="check"
    )
    op.drop_column("system_settings", "default_document_class")
    op.drop_constraint(op.f("ck_ai_models_privacy_class_valid"), "ai_models", type_="check")
    op.drop_column("ai_models", "privacy_class")
    op.drop_constraint(op.f("ck_documents_privacy_class_valid"), "documents", type_="check")
    op.drop_column("documents", "privacy_class")
