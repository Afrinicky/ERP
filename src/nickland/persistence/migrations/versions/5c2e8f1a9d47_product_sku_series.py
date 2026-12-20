"""product sku series

Seeds, into every business set up before this revision, the numbering sequence a new
product's SKU is taken from when none is typed: the initials of the name, a running
number that never restarts and a check letter, ``{initials}{counter:4}{check}``, so the
first product added, a patient monitor, is ``PM0001G``. Existing SKUs are left as they
are.

Revision: 5c2e8f1a9d47
Previous: 2303100c84fb
Created:  2026-12-19 14:10:00.000000+00:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision: str = "5c2e8f1a9d47"
down_revision: str | None = "2303100c84fb"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    sqlite = op.get_bind().dialect.name == "sqlite"
    # The quotation sequence exists in every business from its first day, so it gives
    # each business, and timestamps in the column's own stored form, to copy from.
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
            + """, created_at, updated_at, business_id, NULL, 'product', 'SKU',
                :pattern, 'never', 'all', 1, true
            FROM number_sequences AS other
            WHERE other.document_kind = 'quotation' AND other.branch_fk IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM number_sequences AS present
                  WHERE present.business_id = other.business_id
                    AND present.document_kind = 'product'
              )
            """
        ).bindparams(
            *([sa.bindparam("id_prefix", "5c2e8f1a")] if sqlite else []),
            # Bound rather than written in: text() would read the ":4" as a parameter.
            sa.bindparam("pattern", "{initials}{counter:4}{check}"),
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM number_sequences WHERE document_kind = 'product'"))
