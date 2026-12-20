"""edit after issue

A record edited after it was issued is printed again under its own number. Each
printing of a number is a copy: the first is copy 1, and an earlier copy is kept,
marked as replaced by the later one. The number alone is therefore no longer unique,
and uniqueness moves to the number and its copy together.

Revision: c7e2a9d4b1f3
Previous: 8a41d6c2f0e9
Created:  2026-12-20 16:00:00.000000+00:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

import nickland.persistence.types


revision: str = "c7e2a9d4b1f3"
down_revision: str | None = "8a41d6c2f0e9"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("issued_documents", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("copy_number", sa.Integer(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column("replaced_at", nickland.persistence.types.UtcDateTime(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("replaced_by_fk", nickland.persistence.types.Uuid(), nullable=True)
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_issued_documents_replaced_by_fk_issued_documents"),
            "issued_documents",
            ["replaced_by_fk"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.drop_constraint("uq_issued_documents_business_id_number", type_="unique")
        batch_op.create_unique_constraint(
            batch_op.f("uq_issued_documents_business_id_number_copy_number"),
            ["business_id", "number", "copy_number"],
        )


def downgrade() -> None:
    # A later copy keeps its bytes under its number marked with the copy, so that the
    # number alone is unique again and nothing that points at a copy is broken.
    op.execute(
        sa.text(
            "UPDATE issued_documents SET number = number || '/' || CAST(copy_number AS VARCHAR(8)) "
            "WHERE copy_number > 1"
        )
    )
    with op.batch_alter_table("issued_documents", schema=None) as batch_op:
        batch_op.drop_constraint(
            "uq_issued_documents_business_id_number_copy_number", type_="unique"
        )
        batch_op.create_unique_constraint(
            batch_op.f("uq_issued_documents_business_id_number"), ["business_id", "number"]
        )
        batch_op.drop_constraint(
            "fk_issued_documents_replaced_by_fk_issued_documents", type_="foreignkey"
        )
        batch_op.drop_column("replaced_by_fk")
        batch_op.drop_column("replaced_at")
        batch_op.drop_column("copy_number")
