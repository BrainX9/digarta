"""Invoice configuration per Paperless-ngx instance (FR-57, ADR-0013)."""

import uuid
from datetime import datetime

from sqlalchemy import ARRAY, Boolean, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base


class InvoiceSettings(Base):
    """Set by admins; the IDs are Paperless-ngx IDs of exactly this instance."""

    __tablename__ = "invoice_settings"

    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_instances.id", ondelete="CASCADE"), primary_key=True
    )
    document_type_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    only_open: Mapped[bool] = mapped_column(Boolean, default=True)
    paid_field_id: Mapped[int | None]
    payment_method_field_id: Mapped[int | None]
    amount_field_id: Mapped[int | None]
    paid_on_field_id: Mapped[int | None]
    updated_at: Mapped[datetime | None]
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
