"""Job queue: merge the Procrastinate schema branch into the app history.

Procrastinate ships its own Alembic revisions (branch label ``procrastinate``,
``version_locations`` in ``alembic.ini``). This merge revision keeps a single head, so
``alembic upgrade head`` stays the only command. After upgrading Procrastinate, add a
new merge revision if it brings new revisions (``alembic merge heads``); a test fails
while there is more than one head.

Revision ID: 0003
Revises: 0002, procrastinate_0043
Create Date: 2026-12-01
"""

from collections.abc import Sequence

revision: str = "0003"
down_revision: str | Sequence[str] | None = ("0002", "procrastinate_0043")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
