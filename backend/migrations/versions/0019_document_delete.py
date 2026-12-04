"""API keys may carry the scope ``delete`` (delete own documents, 0.2.0).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_api_keys_scopes_valid"


def upgrade() -> None:
    op.drop_constraint(op.f(_NAME), "api_keys", type_="check")
    op.create_check_constraint(
        op.f(_NAME),
        "api_keys",
        "cardinality(scopes) >= 1 AND scopes <@ ARRAY['upload', 'delete']::varchar[]",
    )


def downgrade() -> None:
    op.execute("UPDATE api_keys SET scopes = array_remove(scopes, 'delete')")
    op.execute("DELETE FROM api_keys WHERE cardinality(scopes) = 0")
    op.drop_constraint(op.f(_NAME), "api_keys", type_="check")
    op.create_check_constraint(
        op.f(_NAME), "api_keys", "cardinality(scopes) >= 1 AND scopes <@ ARRAY['upload']::varchar[]"
    )
