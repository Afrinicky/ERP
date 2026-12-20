"""permanent delete

Gives every administrator role the permission to delete a record permanently, with
everything made from it, and links each stock hold to the stock operation that placed
it, so that deleting that operation takes the hold with it. Holds placed before this
revision carry no link and are matched to their operation by product, warehouse, batch
and quantity when one is deleted.

Revision: 8a41d6c2f0e9
Previous: 5c2e8f1a9d47
Created:  2026-12-20 15:00:00.000000+00:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

import nickland.persistence.types


revision: str = "8a41d6c2f0e9"
down_revision: str | None = "5c2e8f1a9d47"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    with op.batch_alter_table("stock_reservations", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("operation_id", nickland.persistence.types.Uuid(), nullable=True)
        )
        batch_op.create_index(
            batch_op.f("ix_stock_reservations_operation_id"), ["operation_id"], unique=False
        )

    sqlite = op.get_bind().dialect.name == "sqlite"
    op.execute(
        sa.text(
            """
            INSERT INTO role_permissions (id, business_id, role_fk, permission_code)
            SELECT """
            + (
                ":id_prefix || substr(lower(hex(randomblob(12))), 1, 24)"
                if sqlite
                else "gen_random_uuid()"
            )
            + """, roles.business_id, roles.id, 'record.purge'
            FROM roles
            WHERE roles.is_administrator = :yes
              AND NOT EXISTS (
                  SELECT 1 FROM role_permissions AS present
                  WHERE present.role_fk = roles.id
                    AND present.permission_code = 'record.purge'
              )
            """
        ).bindparams(
            *([sa.bindparam("id_prefix", "8a41d6c2")] if sqlite else []),
            sa.bindparam("yes", True),
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM role_permissions WHERE permission_code = 'record.purge'"))
    with op.batch_alter_table("stock_reservations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_stock_reservations_operation_id"))
        batch_op.drop_column("operation_id")
