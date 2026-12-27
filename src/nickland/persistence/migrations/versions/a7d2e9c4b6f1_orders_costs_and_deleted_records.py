"""orders costs and deleted records

A sales order carries the date its payment is due, and an expense may be a cost of one
order, of a named kind, with or without a receipt. A permanent deletion keeps what it
took, so it can be found and put back. Certificates of honour, which stand in for a
receipt that could not be had, get a numbering sequence of their own.

Revision: a7d2e9c4b6f1
Previous: e8a3c5f1d7b2
Created:  2026-12-27 12:00:00.000000+00:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

import nickland.persistence.types


revision: str = "a7d2e9c4b6f1"
down_revision: str | None = "e8a3c5f1d7b2"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    uuid = nickland.persistence.types.Uuid()
    instant = nickland.persistence.types.UtcDateTime()
    with op.batch_alter_table("sales_orders", schema=None) as batch_op:
        batch_op.add_column(sa.Column("payment_due_on", sa.Date(), nullable=True))
    with op.batch_alter_table("expenses", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sales_order_fk", uuid, nullable=True))
        batch_op.add_column(sa.Column("cost_kind", sa.String(length=20), nullable=True))
        batch_op.add_column(
            sa.Column("without_receipt", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(sa.Column("certificate_fk", uuid, nullable=True))
        batch_op.create_foreign_key(
            batch_op.f("fk_expenses_certificate_fk_issued_documents"),
            "issued_documents",
            ["certificate_fk"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_expenses_sales_order_fk_sales_orders"),
            "sales_orders",
            ["sales_order_fk"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index(
            batch_op.f("ix_expenses_sales_order_fk"), ["sales_order_fk"], unique=False
        )
    op.create_table(
        "deleted_records",
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("noun", sa.String(length=40), nullable=False),
        sa.Column("entity_id", uuid, nullable=False),
        sa.Column("reference", sa.Text(), nullable=False),
        sa.Column("deleted_at", instant, nullable=False),
        sa.Column("deleted_by_id", uuid, nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=True),
        sa.Column("reinstated_at", instant, nullable=True),
        sa.Column("reinstated_by_id", uuid, nullable=True),
        sa.Column("id", uuid, nullable=False),
        sa.Column("business_id", uuid, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deleted_records")),
    )
    op.create_index(op.f("ix_deleted_records_business_id"), "deleted_records", ["business_id"])
    op.create_index("ix_deleted_records_when", "deleted_records", ["business_id", "deleted_at"])
    op.create_table(
        "deleted_documents",
        sa.Column("record_fk", uuid, nullable=False),
        sa.Column("number", sa.String(length=40), nullable=False),
        sa.Column("copy_number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("issued_at", instant, nullable=False),
        sa.Column("issued_by_id", uuid, nullable=True),
        sa.Column("source_type", sa.String(length=32), nullable=True),
        sa.Column("party_name", sa.String(length=200), nullable=True),
        sa.Column("media_type", sa.String(length=80), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("id", uuid, nullable=False),
        sa.Column("business_id", uuid, nullable=False),
        sa.ForeignKeyConstraint(
            ["record_fk"],
            ["deleted_records.id"],
            name=op.f("fk_deleted_documents_record_fk_deleted_records"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deleted_documents")),
    )
    op.create_index(op.f("ix_deleted_documents_business_id"), "deleted_documents", ["business_id"])
    op.create_index(op.f("ix_deleted_documents_record_fk"), "deleted_documents", ["record_fk"])
    op.create_index(
        "ix_deleted_documents_issued", "deleted_documents", ["business_id", "issued_at"]
    )

    sqlite = op.get_bind().dialect.name == "sqlite"
    # Copied from the quotation sequence, which every business has from its first day.
    op.execute(
        sa.text(
            """
            INSERT INTO number_sequences (
                id, created_at, updated_at, business_id, branch_fk, document_kind, prefix,
                pattern, reset_cadence, period_key, next_value, is_active
            )
            SELECT """
            + (
                ":id_prefix || substr(lower(hex(randomblob(12))), 1, 24)"
                if sqlite
                else "gen_random_uuid()"
            )
            + """, created_at, updated_at, business_id, NULL, 'honour_certificate', 'HC',
                :pattern, 'annually', 'all', 1, true
            FROM number_sequences AS other
            WHERE other.document_kind = 'quotation' AND other.branch_fk IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM number_sequences AS present
                  WHERE present.business_id = other.business_id
                    AND present.document_kind = 'honour_certificate'
              )
            """
        ).bindparams(
            *([sa.bindparam("id_prefix", "a7d2e9c4")] if sqlite else []),
            sa.bindparam("pattern", "{prefix}-{year}-{counter:4}"),
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM number_sequences WHERE document_kind = 'honour_certificate'"))
    op.drop_table("deleted_documents")
    op.drop_table("deleted_records")
    with op.batch_alter_table("expenses", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_expenses_sales_order_fk"))
        batch_op.drop_constraint(
            batch_op.f("fk_expenses_sales_order_fk_sales_orders"), type_="foreignkey"
        )
        batch_op.drop_constraint(
            batch_op.f("fk_expenses_certificate_fk_issued_documents"), type_="foreignkey"
        )
        batch_op.drop_column("certificate_fk")
        batch_op.drop_column("without_receipt")
        batch_op.drop_column("cost_kind")
        batch_op.drop_column("sales_order_fk")
    with op.batch_alter_table("sales_orders", schema=None) as batch_op:
        batch_op.drop_column("payment_due_on")
