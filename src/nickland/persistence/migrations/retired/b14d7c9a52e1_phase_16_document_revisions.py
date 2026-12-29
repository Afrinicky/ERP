"""Phase 16: a document is corrected by issuing it again, at the next revision.

An issued document is immutable, so a correction cannot rewrite one. It issues the
same number again at the next revision and cancels the one it replaces, which leaves
both on the record: the customer who holds revision 1 and the one who holds revision 2
can tell that they hold the same document at two moments.

That makes the number alone no longer unique, so the uniqueness moves to the number
and its revision together.

Retired: this step shipped in one installer built from a branch that was never merged, and
c7e2a9d4b1f3 took its place. It is kept only so that a database it reached can be taken
back to the step before and brought forward from there. New databases never see it.

Revision: b14d7c9a52e1
Previous: 3d034cf54ce5
Created:  2026-12-13 08:10:00.000000+00:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

import nickland.persistence.types


revision: str = "b14d7c9a52e1"
down_revision: str | None = "3d034cf54ce5"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("issued_documents", schema=None) as batch_op:
        batch_op.add_column(sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
        batch_op.add_column(
            sa.Column("supersedes_fk", nickland.persistence.types.Uuid(), nullable=True)
        )
        batch_op.drop_constraint("uq_issued_documents_business_id_number", type_="unique")
        batch_op.create_unique_constraint(
            "uq_issued_documents_business_id_number_revision",
            ["business_id", "number", "revision"],
        )
        batch_op.create_foreign_key(
            "fk_issued_documents_supersedes_fk_issued_documents",
            "issued_documents",
            ["supersedes_fk"],
            ["id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    # The revision that stands keeps the number. One it replaced keeps its bytes under the
    # number marked with its revision, so that the number alone is unique again.
    connection = op.get_bind()
    rows = connection.execute(
        sa.text(
            "SELECT id, business_id, number, revision FROM issued_documents "
            "ORDER BY number, revision DESC"
        )
    ).all()
    taken = {(row.business_id, row.number) for row in rows}
    standing: set[tuple[object, str]] = set()
    for row in rows:
        if (row.business_id, row.number) not in standing:
            standing.add((row.business_id, row.number))
            continue
        mark, again = f"/{row.revision}", 1
        while (row.business_id, number := row.number[: 40 - len(mark)] + mark) in taken:
            again += 1
            mark = f"/{row.revision}-{again}"
        taken.add((row.business_id, number))
        connection.execute(
            sa.text("UPDATE issued_documents SET number = :number WHERE id = :id"),
            {"number": number, "id": row.id},
        )
    with op.batch_alter_table("issued_documents", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_issued_documents_supersedes_fk_issued_documents", type_="foreignkey"
        )
        batch_op.drop_constraint("uq_issued_documents_business_id_number_revision", type_="unique")
        batch_op.create_unique_constraint(
            "uq_issued_documents_business_id_number", ["business_id", "number"]
        )
        batch_op.drop_column("supersedes_fk")
        batch_op.drop_column("revision")
