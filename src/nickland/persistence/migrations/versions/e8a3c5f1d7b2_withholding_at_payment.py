"""withholding at payment

A customer that withholds deducts the tax when paying even where the document went out
with the withholding switched off, so the payment comes short by it. An invoice carries
that deduction beside the one it priced in, an order the deduction it expects, and each
allocation of a receipt the part of it that was withheld rather than paid.

Revision: e8a3c5f1d7b2
Previous: d4f1b8a3c2e6
Created:  2026-12-21 12:00:00.000000+00:00
"""

from __future__ import annotations

from decimal import Decimal

from alembic import op
import sqlalchemy as sa

import nickland.persistence.types


revision: str = "e8a3c5f1d7b2"
down_revision: str | None = "d4f1b8a3c2e6"
branch_labels: str | None = None
depends_on: str | None = None


def _money(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, nickland.persistence.types.Money(), server_default="0", nullable=False)


def upgrade() -> None:
    with op.batch_alter_table("sales_invoices", schema=None) as batch_op:
        batch_op.add_column(_money("withholding_unbilled"))
    with op.batch_alter_table("sales_orders", schema=None) as batch_op:
        batch_op.add_column(_money("withholding_expected"))
    with op.batch_alter_table("receipt_allocations", schema=None) as batch_op:
        batch_op.add_column(_money("withheld"))

    # A receipt already recorded with withholding: its withholding goes to its
    # allocations in the order they were made, so each invoice knows what it has had.
    bind = op.get_bind()
    receipts = bind.execute(
        sa.text("SELECT id, withheld FROM customer_receipts WHERE withheld > 0")
    ).all()
    for receipt_id, withheld in receipts:
        left = Decimal(str(withheld))
        allocations = bind.execute(
            sa.text(
                "SELECT id, amount FROM receipt_allocations WHERE receipt_fk = :receipt "
                "ORDER BY allocated_on, id"
            ),
            {"receipt": receipt_id},
        ).all()
        for allocation_id, amount in allocations:
            if left <= 0:
                break
            part = min(left, Decimal(str(amount)))
            bind.execute(
                sa.text("UPDATE receipt_allocations SET withheld = :part WHERE id = :id"),
                {"part": part, "id": allocation_id},
            )
            left -= part


def downgrade() -> None:
    with op.batch_alter_table("receipt_allocations", schema=None) as batch_op:
        batch_op.drop_column("withheld")
    with op.batch_alter_table("sales_orders", schema=None) as batch_op:
        batch_op.drop_column("withholding_expected")
    with op.batch_alter_table("sales_invoices", schema=None) as batch_op:
        batch_op.drop_column("withholding_unbilled")
