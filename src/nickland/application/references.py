"""Whether a record is still used by another, so it may be deleted.

A record that only it owns, such as a customer's contacts, goes with it. A record that
names it, such as an invoice naming the customer, keeps it: deleting the customer
would leave the invoice without one. The schema already says which is which. A
foreign key that cascades marks an owned record; any other foreign key marks a use.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Table, func, select
from sqlalchemy.orm import Session as DbSession

from nickland.persistence.base import Base

_LABELS: dict[str, str] = {
    "commission_accruals": "commissions",
    "cost_layers": "stock records",
    "customer_deposits": "deposits",
    "customer_receipts": "receipts",
    "expenses": "expenses",
    "goods_receipts": "goods receipts",
    "inspections": "inspections",
    "landed_charges": "landed charges",
    "loan_agreements": "loans",
    "pos_sale_lines": "till sales",
    "pos_sales": "till sales",
    "purchase_order_lines": "purchase orders",
    "purchase_orders": "purchase orders",
    "quotation_expenses": "quotations",
    "quotation_line_sources": "quotations",
    "quotation_lines": "quotations",
    "quotation_request_lines": "requests",
    "quotation_requests": "requests",
    "quotations": "quotations",
    "sales_invoices": "invoices",
    "sales_order_lines": "sales orders",
    "sales_orders": "sales orders",
    "shipment_lines": "deliveries",
    "shipments": "deliveries",
    "stock_balances": "stock records",
    "stock_count_lines": "stock counts",
    "stock_movements": "stock records",
    "stock_positions": "stock records",
    "stock_reservations": "stock records",
    "stock_serials": "stock records",
    "stock_transfer_lines": "transfers",
    "batches": "stock records",
    "bundle_components": "bundles",
    "supplier_credit_notes": "supplier credit notes",
    "supplier_invoices": "supplier invoices",
    "supplier_payments": "supplier payments",
    "supplier_quotation_lines": "supplier prices",
    "supplier_quotations": "supplier prices",
    "supplier_request_lines": "supplier requests",
    "supplier_requests": "supplier requests",
}


def uses_of(session: DbSession, table: str, record_id: uuid.UUID) -> list[str]:
    """What still names the record, in words, without repeats; empty if nothing."""
    found: list[str] = []
    for other in Base.metadata.sorted_tables:
        for key in other.foreign_keys:
            if key.column.table.name != table or (key.ondelete or "").upper() == "CASCADE":
                continue
            if other.name == table and key.parent.name == "parent_fk":
                continue
            if _count(session, other, key.parent.name, record_id):
                label = _LABELS.get(other.name, other.name.replace("_", " "))
                if label not in found:
                    found.append(label)
    return found


def _count(session: DbSession, table: Table, column: str, record_id: uuid.UUID) -> int:
    return int(
        session.scalar(select(func.count()).select_from(table).where(table.c[column] == record_id))
        or 0
    )


def in_words(uses: list[str]) -> str:
    """Join uses as in "quotations, invoices and receipts"."""
    if len(uses) <= 1:
        return "".join(uses)
    return f"{', '.join(uses[:-1])} and {uses[-1]}"
