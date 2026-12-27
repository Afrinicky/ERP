"""What was deleted permanently, kept so that it can be found and put back.

A permanent deletion takes a record and everything made from it out of the books, the
stock and every list. What it took is kept here as it stood: the rows themselves, so the
deletion can be undone, and the documents issued, so a copy the customer holds can still
be opened. Nothing here is read by any figure in the application.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON as SA_JSON,
)
from sqlalchemy import (
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nickland.persistence.base import Base, BusinessScopedMixin, IdentifiedMixin
from nickland.persistence.types import UtcDateTime, Uuid


class DeletedRecord(Base, IdentifiedMixin, BusinessScopedMixin):
    """One permanent deletion: the record named, and everything that went with it."""

    __tablename__ = "deleted_records"

    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    noun: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    reference: Mapped[str] = mapped_column(Text, nullable=False)
    deleted_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    deleted_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    summary: Mapped[dict[str, Any]] = mapped_column(SA_JSON, nullable=False)
    """What went, by name, for the person looking for it."""
    payload: Mapped[bytes | None] = mapped_column(LargeBinary)
    """The rows deleted and the changes made to the rows that stayed, compressed. Cleared
    once reinstated, as the rows are then back where they were."""
    reinstated_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    reinstated_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    __table_args__ = (Index("ix_deleted_records_when", "business_id", "deleted_at"),)


class DeletedDocument(Base, IdentifiedMixin, BusinessScopedMixin):
    """A document issued and later deleted with its record, as the bytes that were sent.

    It keeps the identifier it was issued under, so what named it finds it again when the
    deletion is undone.
    """

    __tablename__ = "deleted_documents"

    record_fk: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("deleted_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    number: Mapped[str] = mapped_column(String(40), nullable=False)
    copy_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    issued_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    source_type: Mapped[str | None] = mapped_column(String(32))
    party_name: Mapped[str | None] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(80), nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (Index("ix_deleted_documents_issued", "business_id", "issued_at"),)
