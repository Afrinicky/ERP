"""withholding and signatures

A customer that withholds tax pays a document's total less what it withholds, so a
quotation carries the withholding it expects and the price raised to cover it, and a
receipt records what was withheld from it. A document may have taxes switched off for
it alone. A user carries a designation and a signature to sign what they issue.

Revision: d4f1b8a3c2e6
Previous: c7e2a9d4b1f3
Created:  2026-12-21 09:00:00.000000+00:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

import nickland.persistence.types


revision: str = "d4f1b8a3c2e6"
down_revision: str | None = "c7e2a9d4b1f3"
branch_labels: str | None = None
depends_on: str | None = None


def _money(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, nickland.persistence.types.Money(), server_default="0", nullable=False)


def upgrade() -> None:
    with op.batch_alter_table("quotations", schema=None) as batch_op:
        batch_op.add_column(_money("withholding_total"))
        batch_op.add_column(sa.Column("tax_exclusions", sa.JSON(), nullable=True))
    with op.batch_alter_table("quotation_lines", schema=None) as batch_op:
        batch_op.add_column(_money("withholding_gross_up"))
    with op.batch_alter_table("sales_orders", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tax_exclusions", sa.JSON(), nullable=True))
    with op.batch_alter_table("sales_invoices", schema=None) as batch_op:
        batch_op.add_column(_money("withholding_total"))
        batch_op.add_column(sa.Column("tax_exclusions", sa.JSON(), nullable=True))
    with op.batch_alter_table("customer_receipts", schema=None) as batch_op:
        batch_op.add_column(_money("withheld"))
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("designation", sa.String(length=120), nullable=True))
        batch_op.add_column(
            sa.Column("signature_attachment_id", nickland.persistence.types.Uuid(), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("signature_attachment_id")
        batch_op.drop_column("designation")
    with op.batch_alter_table("customer_receipts", schema=None) as batch_op:
        batch_op.drop_column("withheld")
    with op.batch_alter_table("sales_invoices", schema=None) as batch_op:
        batch_op.drop_column("tax_exclusions")
        batch_op.drop_column("withholding_total")
    with op.batch_alter_table("sales_orders", schema=None) as batch_op:
        batch_op.drop_column("tax_exclusions")
    with op.batch_alter_table("quotation_lines", schema=None) as batch_op:
        batch_op.drop_column("withholding_gross_up")
    with op.batch_alter_table("quotations", schema=None) as batch_op:
        batch_op.drop_column("tax_exclusions")
        batch_op.drop_column("withholding_total")
