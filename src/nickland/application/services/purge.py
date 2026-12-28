"""Permanent deletion: a record, and everything made from it, removed for good.

The owner's rule (2026-12-20) is that any record may be deleted permanently, whatever
it posted or moved, and that what was made from it goes with it. This deliberately
departs from the append-only rules elsewhere in the service: it is the one sanctioned
path that removes posted journal entries, stock movements and issued documents. The
audit trail is kept, and records each deletion with what it took. What it took is itself
kept aside (see ``archive``), so a deletion can be found in the audit trail and undone.

A deletion has two steps. ``plan`` gathers everything that would go and the sentence a
person types to confirm; it changes nothing. ``purge`` gathers again, checks the
sentence, and deletes it all in one transaction, then puts right what remains:

* a record that survives keeps no count of what was deleted (an invoice's amount
  received, an order line's quantity delivered, a purchase order line's quantity
  received, a register sale's refunded total);
* the subledger balances lose the deleted entries' party lines, and an entry whose
  reversal was deleted stands posted again;
* stock balances and positions are rebuilt from the movements that remain, cost layers
  get back what deleted movements consumed, and serial numbers return to where their
  remaining movements leave them.

What goes is found by following the database's references, plus those the schema keeps
by convention (a polymorphic ``source_id``, an operation id, an undeclared ``_fk``):

* a child goes with its parent when its reference cannot be empty, cascades, or names
  what it was made from (an order made from a quotation, a line naming a product);
  otherwise the reference is cleared and the child stays;
* a part takes its whole document with it (a line, its quotation);
* a posting and its document go together, both ways: the journal entry or stock
  operation a document posted, and the document a posting belongs to;
* every revision of a quotation goes together;
* a stock operation goes whole, with its reversal, and so does what later drew on the
  stock it brought in, where the stock left would otherwise fall below zero.

Configuration (accounts, warehouses, users, roles, periods, tax rules) is never deleted
this way: a deletion that would need to is refused.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import Table, func, select, update
from sqlalchemy import delete as sql_delete
from sqlalchemy.orm import Session as DbSession

import nickland.persistence.models  # noqa: F401  (every table is registered)
from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor
from nickland.application.services.archive import Archive
from nickland.domain.errors import ConflictError, NotFoundError, PermissionDeniedError
from nickland.domain.inventory import SERIAL_STATE_FOR, SerialState, StockState
from nickland.persistence.base import Base
from nickland.platform.clock import Clock, SystemClock

ZERO = Decimal("0")
_CHUNK = 500

# ---------------------------------------------------------------------------------------
# What may be deleted, and what each record is called
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Kind:
    """A kind of record a person can delete permanently."""

    code: str
    table: str
    noun: str


KINDS: dict[str, Kind] = {
    kind.code: kind
    for kind in (
        Kind("party", "parties", "Party"),
        Kind("product", "products", "Product"),
        Kind("category", "product_categories", "Category"),
        Kind("unit", "units_of_measure", "Unit"),
        Kind("customer-request", "quotation_requests", "Customer request"),
        Kind("quotation", "quotations", "Quotation"),
        Kind("supplier-request", "supplier_requests", "Supplier request"),
        Kind("supplier-quotation", "supplier_quotations", "Supplier price"),
        Kind("sales-order", "sales_orders", "Order"),
        Kind("purchase-order", "purchase_orders", "Purchase order"),
        Kind("goods-receipt", "goods_receipts", "Goods receipt"),
        Kind("supplier-invoice", "supplier_invoices", "Supplier invoice"),
        Kind("supplier-payment", "supplier_payments", "Supplier payment"),
        Kind("supplier-credit-note", "supplier_credit_notes", "Supplier credit note"),
        Kind("invoice", "sales_invoices", "Invoice"),
        Kind("receipt", "customer_receipts", "Receipt"),
        Kind("deposit", "customer_deposits", "Deposit"),
        Kind("credit-note", "customer_credit_notes", "Credit note"),
        Kind("shipment", "shipments", "Shipment"),
        Kind("pos-sale", "pos_sales", "Till sale"),
        Kind("pos-refund", "pos_refunds", "Till refund"),
        Kind("transfer", "stock_transfers", "Stock transfer"),
        Kind("count", "stock_counts", "Stock count"),
        Kind("inspection", "inspections", "Inspection"),
        Kind("landed-charge", "landed_charges", "Landed charge"),
        Kind("expense", "expenses", "Expense"),
        Kind("recurring-expense", "recurring_expenses", "Recurring expense"),
        Kind("price-list", "price_lists", "Price list"),
        Kind("customer-price", "customer_prices", "Customer price"),
        Kind("margin-policy", "margin_policies", "Pricing policy"),
        Kind("instalment-plan", "instalment_plans", "Instalment plan"),
        Kind("discount-limit", "discount_limits", "Discount limit"),
        Kind("commission", "commission_accruals", "Commission"),
        Kind("journal", "journal_entries", "Journal entry"),
        Kind("document", "issued_documents", "Printed document"),
        Kind("loan", "loan_agreements", "Loan"),
        Kind("debt", "other_debts", "Debt"),
        Kind("tax-payment", "tax_payments", "Tax payment"),
        Kind("tax-rule", "tax_rules", "Tax rule"),
        Kind("account-transfer", "treasury_movements", "Transfer between accounts"),
        Kind("budget", "budgets", "Budget"),
        Kind("stock-operation", "stock_movements", "Stock operation"),
    )
}

NOUNS: dict[str, str] = {kind.table: kind.noun for kind in KINDS.values()} | {
    "customer_acceptances": "Acceptance",
    "payment_batches": "Payment batch",
    "debt_provisions": "Provision",
    "collection_notes": "Collection note",
}
NOUNS.pop("stock_movements")
NOUNS.pop("journal_entries")
NOUNS.pop("issued_documents")

COUNTED: dict[str, str] = {
    "journal_entries": "Journal entries",
    "stock_movements": "Stock movements",
    "issued_documents": "Printed documents",
    "attachments": "Attachments",
}
"""Postings and files, counted rather than listed one by one."""

_LISTED = 200

# ---------------------------------------------------------------------------------------
# The reference graph
# ---------------------------------------------------------------------------------------

PROTECTED = frozenset(
    {
        "access_policies",
        "account_groups",
        "accounting_periods",
        "accounts",
        "analysis_codes",
        "approval_thresholds",
        "audit_events",
        "backup_records",
        "bank_statements",
        "branches",
        "businesses",
        "custom_field_definitions",
        "dashboard_layouts",
        "deleted_documents",
        "deleted_records",
        "document_templates",
        "document_type_fields",
        "document_types",
        "financial_accounts",
        "forecast_scenarios",
        "import_runs",
        "inventory_settings",
        "matching_policies",
        "number_sequences",
        "password_history",
        "payment_accounts",
        "period_checklist_items",
        "period_close_checks",
        "period_reopen_requests",
        "pos_shifts",
        "product_attributes",
        "product_categories",
        "report_deliveries",
        "report_runs",
        "report_schedules",
        "role_permissions",
        "roles",
        "sessions",
        "settings",
        "statement_lines",
        "stock_bins",
        "stock_locations",
        "tax_authorities",
        "tax_obligations",
        "tax_rule_conditions",
        "tax_rule_versions",
        "tax_rules",
        "theme_profiles",
        "units_of_measure",
        "user_permission_overrides",
        "user_roles",
        "users",
        "warehouses",
    }
)
"""Configuration and system records: never deleted by this path."""

UNDECLARED: dict[tuple[str, str], str] = {
    ("other_debts", "counterparty_party_fk"): "parties",
    ("other_debts", "journal_entry_fk"): "journal_entries",
    ("other_debts", "attachment_fk"): "attachments",
    ("recurring_expenses", "payee_party_fk"): "parties",
    ("budget_requests", "line_fk"): "budget_lines",
    ("budget_requests", "from_line_fk"): "budget_lines",
    ("budget_requests", "expense_fk"): "expenses",
    ("budgets", "lineage_fk"): "budgets",
    ("budgets", "supersedes_fk"): "budgets",
    ("other_debt_settlements", "journal_entry_fk"): "journal_entries",
    ("tax_payments", "journal_entry_fk"): "journal_entries",
    ("issued_documents", "party_fk"): "parties",
    ("journal_lines", "party_fk"): "parties",
    ("subledger_balances", "party_fk"): "parties",
    ("customer_receipts", "journal_entry_fk"): "journal_entries",
    ("expenses", "duplicate_of_fk"): "expenses",
    ("expenses", "recurring_fk"): "recurring_expenses",
    ("expenses", "evidence_attachment_fk"): "attachments",
    ("expenses", "journal_entry_fk"): "journal_entries",
    ("expenses", "settlement_journal_fk"): "journal_entries",
    ("loan_agreements", "refinances_fk"): "loan_agreements",
    ("loan_agreements", "refinanced_by_fk"): "loan_agreements",
    ("loan_agreements", "agreement_attachment_fk"): "attachments",
    ("loan_agreements", "approval_attachment_fk"): "attachments",
    ("tax_assessments", "party_fk"): "parties",
    ("tax_payment_allocations", "journal_entry_fk"): "journal_entries",
    ("treasury_movements", "journal_entry_fk"): "journal_entries",
    ("loan_schedules", "evidence_attachment_fk"): "attachments",
    ("loan_securities", "attachment_fk"): "attachments",
    ("loan_transactions", "evidence_attachment_fk"): "attachments",
    ("loan_transactions", "journal_entry_fk"): "journal_entries",
    ("loan_transactions", "related_agreement_fk"): "loan_agreements",
    ("pos_sales", "exchange_of_id"): "pos_sales",
    ("loan_instalments", "accrual_journal_fk"): "journal_entries",
    ("reconciliation_matches", "journal_line_fk"): "journal_lines",
    ("customer_deposits", "journal_entry_fk"): "journal_entries",
    ("sales_invoices", "journal_entry_fk"): "journal_entries",
    ("sales_invoices", "document_fk"): "issued_documents",
    ("customer_credit_notes", "customer_fk"): "parties",
    ("customer_credit_notes", "journal_entry_fk"): "journal_entries",
    ("debt_provisions", "journal_entry_fk"): "journal_entries",
    ("deposit_applications", "journal_entry_fk"): "journal_entries",
    ("sales_invoice_lines", "product_fk"): "products",
    ("products", "image_attachment_id"): "attachments",
}
"""References the schema keeps without a database constraint."""

MADE_FROM: frozenset[tuple[str, str]] = frozenset(
    {
        ("quotations", "request_fk"),
        ("quotations", "supersedes_fk"),
        ("supplier_requests", "request_fk"),
        ("supplier_quotations", "request_fk"),
        ("supplier_quotations", "supplier_request_fk"),
        ("sales_invoices", "sales_order_fk"),
        ("sales_invoices", "pos_sale_fk"),
        ("customer_deposits", "sales_order_fk"),
        ("expenses", "sales_order_fk"),
        ("purchase_orders", "sales_order_fk"),
        ("purchase_orders", "supplier_quotation_fk"),
        ("commission_accruals", "quotation_fk"),
        ("commission_accruals", "quotation_line_fk"),
        ("stock_reservations", "sales_order_line_fk"),
        ("sales_invoice_lines", "sales_order_line_fk"),
        ("journal_entries", "reverses_fk"),
        ("quotation_lines", "product_fk"),
        ("quotation_request_lines", "product_fk"),
        ("sales_order_lines", "product_fk"),
        ("purchase_order_lines", "product_fk"),
        ("supplier_quotation_lines", "product_fk"),
        ("supplier_request_lines", "product_fk"),
        ("sales_invoice_lines", "product_fk"),
        ("quotation_line_sources", "supplier_fk"),
        ("expenses", "payee_party_fk"),
        ("expenses", "recurring_fk"),
        ("recurring_expenses", "payee_party_fk"),
        ("pos_sales", "customer_fk"),
        ("loan_agreements", "counterparty_party_fk"),
        ("other_debts", "counterparty_party_fk"),
        ("journal_lines", "party_fk"),
        ("issued_documents", "party_fk"),
        ("tax_assessments", "party_fk"),
        ("instalment_plans", "customer_fk"),
        ("instalment_plans", "product_fk"),
    }
)
"""Nullable references that name what a record was made from: it goes with that."""

LOOSE_JOURNAL: frozenset[tuple[str, str]] = frozenset(
    {
        ("journal_entries", "reverses_fk"),
        ("journal_entries", "reversed_by_fk"),
        ("pos_shifts", "variance_journal_fk"),
        ("opening_balances", "entry_fk"),
    }
)
"""References to a journal entry that are not the posting of the record holding them."""

PARTS: dict[str, tuple[str, str]] = {
    "quotation_lines": ("quotation_fk", "quotations"),
    "quotation_line_costs": ("quotation_fk", "quotations"),
    "quotation_expenses": ("quotation_fk", "quotations"),
    "quotation_instalments": ("quotation_fk", "quotations"),
    "quotation_snapshots": ("quotation_fk", "quotations"),
    "quotation_request_lines": ("request_fk", "quotation_requests"),
    "supplier_request_lines": ("supplier_request_fk", "supplier_requests"),
    "supplier_quotation_lines": ("supplier_quotation_fk", "supplier_quotations"),
    "sales_order_lines": ("order_fk", "sales_orders"),
    "purchase_order_lines": ("order_fk", "purchase_orders"),
    "goods_receipt_lines": ("receipt_fk", "goods_receipts"),
    "supplier_invoice_lines": ("invoice_fk", "supplier_invoices"),
    "sales_invoice_lines": ("invoice_fk", "sales_invoices"),
    "shipment_lines": ("shipment_fk", "shipments"),
    "delivery_exceptions": ("shipment_fk", "shipments"),
    "pos_sale_lines": ("sale_fk", "pos_sales"),
    "pos_tenders": ("sale_fk", "pos_sales"),
    "pos_refund_lines": ("refund_fk", "pos_refunds"),
    "stock_transfer_lines": ("transfer_fk", "stock_transfers"),
    "stock_count_lines": ("count_fk", "stock_counts"),
    "journal_lines": ("entry_fk", "journal_entries"),
    "receipt_allocations": ("receipt_fk", "customer_receipts"),
    "supplier_payment_allocations": ("payment_fk", "supplier_payments"),
    "cost_layers": ("movement_fk", "stock_movements"),
    "layer_consumptions": ("movement_fk", "stock_movements"),
    "price_list_lines": ("price_list_fk", "price_lists"),
}
"""A part takes its whole record with it: a document without one of its lines is not the
document that was issued, and a stock movement without its layer does not add up."""

POLYMORPHIC: tuple[tuple[str, str], ...] = (
    ("issued_documents", "source_id"),
    ("stock_movements", "source_id"),
    ("stock_movements", "source_line_id"),
    ("cost_layers", "source_line_id"),
    ("journal_entries", "source_id"),
    ("tax_assessments", "source_id"),
    ("addresses", "owner_id"),
    ("attachments", "owner_id"),
    ("custom_field_values", "owner_id"),
)
"""Records that name what they belong to by id alone."""

OPERATIONS: dict[str, tuple[str, ...]] = {
    "shipments": ("dispatch_operation_id", "delivery_operation_id"),
    "stock_counts": ("posted_operation_id",),
    "pos_sales": ("stock_operation_id",),
    "pos_refunds": ("stock_operation_id",),
    "delivery_exceptions": ("operation_id",),
    "inspections": ("operation_id",),
    "landed_charges": ("operation_id",),
    "stock_transfers": ("dispatch_operation_id", "receipt_operation_id"),
}
"""Records bound to the stock operations they made: each goes with the other."""

PHYSICAL = tuple(state.value for state in StockState if state.is_physical)
POSITION_FIELD = {
    StockState.USABLE.value: "usable",
    StockState.QUARANTINE.value: "quarantine",
    StockState.REJECTED.value: "rejected",
    StockState.IN_TRANSIT.value: "in_transit",
    StockState.RESERVED.value: "reserved",
}


@dataclass(frozen=True, slots=True)
class _Edge:
    child: str
    column: str
    parent: str
    cascade: bool


@dataclass(slots=True)
class _Graph:
    children: dict[str, list[_Edge]]
    up: dict[str, list[tuple[str, str]]]
    order: dict[str, int]


_GRAPH: _Graph | None = None


def _graph() -> _Graph:
    global _GRAPH
    if _GRAPH is not None:
        return _GRAPH
    tables = Base.metadata.tables
    children: dict[str, list[_Edge]] = defaultdict(list)
    up: dict[str, list[tuple[str, str]]] = defaultdict(list)

    def add(child: str, column: str, parent: str, cascades: bool) -> None:
        nullable = bool(tables[child].c[column].nullable)
        posting = (
            parent == "journal_entries"
            and child not in PROTECTED
            and (child, column) not in LOOSE_JOURNAL
        )
        cascade = not nullable or cascades or (child, column) in MADE_FROM or posting
        children[parent].append(_Edge(child, column, parent, cascade))
        if posting:
            up[child].append((column, parent))

    for table in tables.values():
        for key in table.foreign_keys:
            add(
                table.name,
                key.parent.name,
                key.column.table.name,
                (key.ondelete or "").upper() == "CASCADE",
            )
    for (child, column), parent in UNDECLARED.items():
        add(child, column, parent, False)
    for child, (column, parent) in PARTS.items():
        up[child].append((column, parent))
    order = {table.name: index for index, table in enumerate(Base.metadata.sorted_tables)}
    _GRAPH = _Graph(children=dict(children), up=dict(up), order=order)
    return _GRAPH


def _chunks(values: Iterable[Any], size: int = _CHUNK) -> Iterator[list[Any]]:
    items = list(values)
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


def _normalise(sentence: str) -> str:
    return " ".join(sentence.split()).casefold()


# ---------------------------------------------------------------------------------------
# Gathering
# ---------------------------------------------------------------------------------------


class _Collector:
    """Everything that goes, found from one record by following its references."""

    def __init__(self, db: DbSession, business_id: uuid.UUID) -> None:
        self.db = db
        self.business_id = business_id
        self.graph = _graph()
        self.ids: dict[str, set[uuid.UUID]] = defaultdict(set)
        self.operations: set[uuid.UUID] = set()
        self._pending: dict[str, set[uuid.UUID]] = defaultdict(set)
        self._pending_operations: set[uuid.UUID] = set()

    # -- queries ----------------------------------------------------------------------

    def _where(self, table: Table, column: str, values: Iterable[Any]) -> Iterator[Any]:
        for chunk in _chunks(values):
            clauses: list[Any] = [table.c[column].in_(chunk)]
            if "business_id" in table.c:
                clauses.append(table.c.business_id == self.business_id)
            yield clauses

    def ids_where(self, table_name: str, column: str, values: Iterable[Any]) -> set[uuid.UUID]:
        table = _table(table_name)
        found: set[uuid.UUID] = set()
        for clauses in self._where(table, column, values):
            found.update(self.db.scalars(select(table.c.id).where(*clauses)).all())
        return found

    def column_of(self, table_name: str, column: str, ids: Iterable[uuid.UUID]) -> set[Any]:
        table = _table(table_name)
        found: set[Any] = set()
        for clauses in self._where(table, "id", ids):
            found.update(self.db.scalars(select(table.c[column]).where(*clauses)).all())
        found.discard(None)
        return found

    # -- adding -----------------------------------------------------------------------

    def add(self, table: str, ids: Iterable[uuid.UUID], *, required: bool = True) -> None:
        new = set(ids) - self.ids[table]
        new.discard(None)
        if not new:
            return
        if table in PROTECTED:
            if not required:
                return
            raise ConflictError(
                "This cannot be deleted: configuration depends on it.",
                table=table,
            )
        self.ids[table] |= new
        self._pending[table] |= new

    def add_operations(self, operations: Iterable[uuid.UUID]) -> None:
        new = set(operations) - self.operations
        new.discard(None)
        if new:
            self.operations |= new
            self._pending_operations |= new

    def run(self) -> None:
        while self._pending or self._pending_operations:
            if self._pending_operations:
                batch = self._pending_operations
                self._pending_operations = set()
                self._expand_operations(batch)
                continue
            table, ids = self._pending.popitem()
            self._expand(table, ids)

    # -- following references ---------------------------------------------------------

    def _expand(self, table: str, ids: set[uuid.UUID]) -> None:
        for edge in self.graph.children.get(table, []):
            if edge.cascade:
                self.add(edge.child, self.ids_where(edge.child, edge.column, ids))
        for column, parent in self.graph.up.get(table, []):
            self.add(parent, self.column_of(table, column, ids), required=False)
        for other, column in POLYMORPHIC:
            self.add(other, self.ids_where(other, column, ids))
        for column in OPERATIONS.get(table, ()):
            self.add_operations(self.column_of(table, column, ids))
        if table == "stock_movements":
            self.add_operations(self.column_of(table, "operation_id", ids))
        if table == "quotations":
            numbers = self.column_of(table, "number", ids)
            self.add(table, self.ids_where(table, "number", numbers))

    def _expand_operations(self, operations: set[uuid.UUID]) -> None:
        self.add("stock_movements", self.ids_where("stock_movements", "operation_id", operations))
        self.add(
            "stock_movements",
            self.ids_where("stock_movements", "reverses_operation_id", operations),
        )
        for other in ("stock_movements", "journal_entries"):
            self.add(other, self.ids_where(other, "source_id", operations))
        for table, columns in OPERATIONS.items():
            for column in columns:
                self.add(table, self.ids_where(table, column, operations))
        self.add(
            "stock_reservations", self.ids_where("stock_reservations", "operation_id", operations)
        )
        self._legacy_holds(operations)

    def _legacy_holds(self, operations: set[uuid.UUID]) -> None:
        """Holds placed before they named their operation, matched to its hold movements."""
        movements = _table("stock_movements")
        reservations = _table("stock_reservations")
        for chunk in _chunks(operations):
            holds = self.db.execute(
                select(
                    movements.c.product_fk,
                    movements.c.warehouse_fk,
                    movements.c.batch_fk,
                    movements.c.quantity,
                    movements.c.source_type,
                    movements.c.source_id,
                ).where(
                    movements.c.business_id == self.business_id,
                    movements.c.operation_id.in_(chunk),
                    movements.c.state == StockState.RESERVED.value,
                    movements.c.quantity > 0,
                    movements.c.reverses_operation_id.is_(None),
                )
            ).all()
            order_lines = _table("sales_order_lines")
            for product, warehouse, batch, quantity, source_type, source_id in holds:
                query = select(reservations.c.id).where(
                    reservations.c.business_id == self.business_id,
                    reservations.c.operation_id.is_(None),
                    reservations.c.product_fk == product,
                    reservations.c.warehouse_fk == warehouse,
                    reservations.c.quantity == quantity,
                    (
                        reservations.c.batch_fk.is_(None)
                        if batch is None
                        else reservations.c.batch_fk == batch
                    ),
                )
                if source_type == "sales_order" and source_id is not None:
                    # A hold placed for an order is one of that order's holds, never
                    # another order's that happens to match it.
                    query = query.where(
                        reservations.c.sales_order_line_fk.in_(
                            select(order_lines.c.id).where(order_lines.c.order_fk == source_id)
                        )
                    )
                taken = self.ids["stock_reservations"]
                for candidate in self.db.scalars(
                    query.order_by(reservations.c.created_at, reservations.c.id)
                ).all():
                    if candidate not in taken:
                        self.add("stock_reservations", [candidate])
                        break

    # -- stock that would fall below zero ----------------------------------------------

    def settle_stock(self) -> None:
        """Take what later drew on deleted stock, until what remains is never negative."""
        for _ in range(200):
            self.run()
            later = self._overdrawn()
            if not later:
                return
            self.add_operations(later)
        raise ConflictError("The stock this record moved could not be unwound.")

    def pools(self) -> set[tuple[uuid.UUID, uuid.UUID]]:
        movements = _table("stock_movements")
        found: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for chunk in _chunks(self.ids.get("stock_movements", ())):
            found.update(
                (product, warehouse)
                for product, warehouse in self.db.execute(
                    select(movements.c.product_fk, movements.c.warehouse_fk)
                    .where(movements.c.id.in_(chunk))
                    .distinct()
                ).all()
            )
        gone = self.ids.get("products", set())
        return {pool for pool in found if pool[0] not in gone}

    def remaining(self, product: uuid.UUID, warehouse: uuid.UUID) -> list[Any]:
        movements = _table("stock_movements")
        gone = self.ids.get("stock_movements", set())
        rows = self.db.execute(
            select(
                movements.c.id,
                movements.c.operation_id,
                movements.c.sequence,
                movements.c.state,
                movements.c.location_fk,
                movements.c.bin_fk,
                movements.c.batch_fk,
                movements.c.quantity,
                movements.c.value,
            ).where(
                movements.c.business_id == self.business_id,
                movements.c.product_fk == product,
                movements.c.warehouse_fk == warehouse,
            )
        ).all()
        return [row for row in rows if row.id not in gone]

    def _overdrawn(self) -> set[uuid.UUID]:
        later: set[uuid.UUID] = set()
        for product, warehouse in self.pools():
            rows = self.remaining(product, warehouse)
            states: dict[str, Decimal] = defaultdict(lambda: ZERO)
            places: dict[tuple[Any, ...], Decimal] = defaultdict(lambda: ZERO)
            for row in rows:
                states[row.state] += row.quantity
                if row.state in PHYSICAL:
                    places[(row.location_fk, row.bin_fk, row.batch_fk, row.state)] += row.quantity
            short = {state for state, quantity in states.items() if quantity < ZERO}
            short_places = {key for key, quantity in places.items() if quantity < ZERO}
            over_reserved = states[StockState.RESERVED.value] > states[StockState.USABLE.value]
            candidates = [
                row
                for row in rows
                if (row.quantity < ZERO and row.state in short)
                or (
                    row.quantity < ZERO
                    and (row.location_fk, row.bin_fk, row.batch_fk, row.state) in short_places
                )
                or (
                    over_reserved
                    and (
                        (row.state == StockState.RESERVED.value and row.quantity > ZERO)
                        or (row.state == StockState.USABLE.value and row.quantity < ZERO)
                    )
                )
            ]
            if candidates:
                latest = max(candidates, key=lambda row: row.sequence)
                later.add(latest.operation_id)
        return later


# ---------------------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanItem:
    noun: str
    reference: str
    root: bool = False


@dataclass(frozen=True, slots=True)
class PlanCount:
    label: str
    count: int


@dataclass(slots=True)
class PurgePlan:
    kind: str
    record_id: uuid.UUID
    reference: str
    sentence: str
    items: list[PlanItem] = field(default_factory=list)
    more: int = 0
    counts: list[PlanCount] = field(default_factory=list)

    @property
    def fingerprint(self) -> str:
        """What the plan lists, condensed: a confirmation given against one list does not
        carry over to a list that grew after it was shown."""
        listed = [
            *(f"{item.noun}\x1f{item.reference}" for item in self.items),
            f"more\x1f{self.more}",
            *(f"{count.label}\x1f{count.count}" for count in self.counts),
        ]
        return hashlib.sha256("\x1e".join(listed).encode()).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class PurgeOutcome:
    kind: str
    reference: str
    deleted: int


class PurgeService:
    """Plan and carry out the permanent deletion of a record and all made from it."""

    __slots__ = ("_audit", "_clock", "_db")

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._audit = AuditRecorder(session, self._clock)

    # -- public -----------------------------------------------------------------------

    def plan(self, actor: AnyActor, kind: str, record_id: uuid.UUID) -> PurgePlan:
        """What deleting the record would take with it, and the sentence that confirms it."""
        _require(actor)
        definition = _kind(kind)
        self._db.flush()
        reference = self._reference_of(actor, definition, record_id)
        if definition.table == "product_categories":
            return _CategoryRemoval(self._db, actor.business_id, record_id).plan(
                definition, reference
            )
        if definition.table == "units_of_measure":
            return _UnitRemoval(self._db, actor.business_id, record_id).plan(definition, reference)
        if definition.table == "tax_rules":
            return _TaxRuleRemoval(self, actor, record_id).plan(definition, reference)
        collector = self._collect(actor, definition, record_id)
        return self._describe(definition, record_id, reference, collector)

    def purge(
        self,
        actor: AnyActor,
        kind: str,
        record_id: uuid.UUID,
        *,
        confirmation: str,
        fingerprint: str | None = None,
    ) -> PurgeOutcome:
        """Delete the record and everything made from it, then put right what remains.

        ``fingerprint`` is the plan's as it was shown. Where it is given and what would go
        has changed since, nothing is deleted, so nothing goes that was not listed.
        """
        _require(actor)
        definition = _kind(kind)
        self._db.flush()
        reference = self._reference_of(actor, definition, record_id)
        sentence = _sentence(reference)
        if _normalise(confirmation) != _normalise(sentence):
            raise ConflictError(
                f'Type "{sentence}" to confirm.', field="confirmation", expected=sentence
            )
        archive = Archive(self._db, actor.business_id)
        if definition.table in {"product_categories", "units_of_measure"}:
            removal: _CategoryRemoval | _UnitRemoval = (
                _CategoryRemoval(self._db, actor.business_id, record_id)
                if definition.table == "product_categories"
                else _UnitRemoval(self._db, actor.business_id, record_id)
            )
            plan = removal.plan(definition, reference)
            _same_plan(plan, fingerprint)
            deleted = removal.carry_out(archive)
        elif definition.table == "tax_rules":
            rule_removal = _TaxRuleRemoval(self, actor, record_id)
            plan = rule_removal.plan(definition, reference)
            _same_plan(plan, fingerprint)
            deleted = rule_removal.carry_out(archive)
        else:
            collector = self._collect(actor, definition, record_id)
            plan = self._describe(definition, record_id, reference, collector)
            _same_plan(plan, fingerprint)
            deleted = _Deletion(
                self._db, actor.business_id, collector, self._clock, archive
            ).carry_out()
        took = {
            "table": definition.table,
            "items": [f"{item.noun} {item.reference}" for item in plan.items],
            "more": plan.more,
            "counts": {count.label: count.count for count in plan.counts},
        }
        archive.keep(
            actor,
            kind=definition.code,
            noun=plan.items[0].noun if plan.items else definition.noun,
            entity_id=record_id,
            reference=reference,
            summary=took,
            at=self._clock.now(),
        )
        self._audit.record(
            actor,
            "record_purged",
            entity_type=definition.table,
            entity_id=record_id,
            entity_label=f"{definition.noun} {reference}",
            reason="Deleted permanently",
            before={
                "items": [f"{item.noun} {item.reference}" for item in plan.items],
                "more": plan.more,
                "counts": {count.label: count.count for count in plan.counts},
                "rows": deleted,
            },
            after=None,
        )
        return PurgeOutcome(kind=definition.code, reference=reference, deleted=deleted)

    # -- gathering ----------------------------------------------------------------------

    def _collect(self, actor: AnyActor, definition: Kind, record_id: uuid.UUID) -> _Collector:
        collector = _Collector(self._db, actor.business_id)
        if definition.table == "stock_movements":
            collector.add_operations([record_id])
        else:
            collector.add(definition.table, [record_id])
        collector.settle_stock()
        return collector

    def _reference_of(self, actor: AnyActor, definition: Kind, record_id: uuid.UUID) -> str:
        table = _table(definition.table)
        if definition.table == "stock_movements":
            row = self._db.execute(
                select(table.c.reference, table.c.movement_type, table.c.occurred_on)
                .where(table.c.business_id == actor.business_id, table.c.operation_id == record_id)
                .limit(1)
            ).first()
            if row is None:
                raise NotFoundError("Stock operation not found.")
            return row.reference or f"{row.movement_type.replace('_', ' ')} of {row.occurred_on}"
        row = self._db.execute(
            select(table).where(table.c.business_id == actor.business_id, table.c.id == record_id)
        ).first()
        if row is None:
            raise NotFoundError(f"{definition.noun} not found.")
        return _label(definition.table, row._mapping)

    def _describe(
        self, definition: Kind, record_id: uuid.UUID, reference: str, collector: _Collector
    ) -> PurgePlan:
        plan = PurgePlan(
            kind=definition.code,
            record_id=record_id,
            reference=reference,
            sentence=_sentence(reference),
        )
        items: list[PlanItem] = [PlanItem(definition.noun, reference, root=True)]
        seen = {(definition.noun, reference)}
        for table_name in sorted(collector.ids, key=lambda name: _graph().order.get(name, 0)):
            noun = NOUNS.get(table_name)
            if noun is None:
                continue
            table = _table(table_name)
            ids = collector.ids[table_name]
            for chunk in _chunks(ids):
                for row in self._db.execute(select(table).where(table.c.id.in_(chunk))).all():
                    label = _label(table_name, row._mapping)
                    key = (_noun_of(table_name, row._mapping, noun), label)
                    if table_name == definition.table and row.id == record_id:
                        items[0] = PlanItem(key[0], reference, root=True)
                        continue
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append(PlanItem(key[0], label))
        plan.items = items[:_LISTED]
        plan.more = max(0, len(items) - _LISTED)
        counts = [
            PlanCount(label, len(collector.ids.get(table_name, ())))
            for table_name, label in COUNTED.items()
        ]
        plan.counts = [count for count in counts if count.count]
        return plan


class _CategoryRemoval:
    """A category goes on its own: what was filed under it stays, one level up.

    Its products are left without a category and the categories beneath it move up to
    its parent, so nothing is lost with it. The pricing rules, instalment plans and
    affiliate terms that applied to it alone mean nothing without it, and go with it.
    """

    #: The rules that exist only for one category.
    RULES = ("margin_policies", "instalment_plans", "affiliate_eligibility")

    def __init__(self, db: DbSession, business_id: uuid.UUID, category_id: uuid.UUID) -> None:
        self.db = db
        self.business_id = business_id
        self.category_id = category_id

    def _count(self, table: Table, column: str) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(table)
                .where(table.c.business_id == self.business_id)
                .where(table.c[column] == self.category_id)
            )
            or 0
        )

    def _filed(self, name: str, column: str) -> list[uuid.UUID]:
        table = _table(name)
        return list(
            self.db.scalars(
                select(table.c.id).where(
                    table.c.business_id == self.business_id, table.c[column] == self.category_id
                )
            )
        )

    def plan(self, definition: Kind, reference: str) -> PurgePlan:
        items = [PlanItem(definition.noun, reference, root=True)]
        for name in self.RULES:
            table = _table(name)
            rows = self.db.execute(
                select(table).where(
                    table.c.business_id == self.business_id,
                    table.c.category_fk == self.category_id,
                )
            ).all()
            noun = NOUNS.get(name, "Affiliate terms")
            items.extend(PlanItem(noun, _label(name, row._mapping)) for row in rows)
        counts = [
            PlanCount(
                "Products left without a category", self._count(_table("products"), "category_fk")
            ),
            PlanCount(
                "Categories moved up a level",
                self._count(_table("product_categories"), "parent_fk"),
            ),
        ]
        return PurgePlan(
            kind=definition.code,
            record_id=self.category_id,
            reference=reference,
            sentence=_sentence(reference),
            items=items[:_LISTED],
            more=max(0, len(items) - _LISTED),
            counts=[count for count in counts if count.count],
        )

    def carry_out(self, archive: Archive) -> int:
        """Delete the category and its own rules; returns how many rows were deleted."""
        categories = _table("product_categories")
        products = _table("products")
        archive.take("product_categories", [self.category_id])
        for name in self.RULES:
            archive.take(name, self._filed(name, "category_fk"))
        archive.watch("products", self._filed("products", "category_fk"))
        own = self.db.execute(
            select(categories.c.path, categories.c.parent_fk, categories.c.depth).where(
                categories.c.business_id == self.business_id,
                categories.c.id == self.category_id,
            )
        ).one()
        parent_path = own.path.rsplit("/", 1)[0] if "/" in own.path else ""
        beneath = self.db.execute(
            select(categories.c.id, categories.c.path, categories.c.depth).where(
                categories.c.business_id == self.business_id,
                categories.c.path.startswith(f"{own.path}/"),
            )
        ).all()
        archive.watch("product_categories", [row.id for row in beneath])
        archive.watch("product_categories", self._filed("product_categories", "parent_fk"))
        for row in beneath:
            rest = row.path[len(own.path) + 1 :]
            self.db.execute(
                update(categories)
                .where(categories.c.id == row.id)
                .values(
                    path=f"{parent_path}/{rest}" if parent_path else rest,
                    depth=row.depth - 1,
                )
            )
        self.db.execute(
            update(categories)
            .where(
                categories.c.business_id == self.business_id,
                categories.c.parent_fk == self.category_id,
            )
            .values(parent_fk=own.parent_fk)
        )
        self.db.execute(
            update(products)
            .where(
                products.c.business_id == self.business_id,
                products.c.category_fk == self.category_id,
            )
            .values(category_fk=None)
        )
        deleted = 1
        for name in self.RULES:
            table = _table(name)
            result = self.db.execute(
                sql_delete(table).where(
                    table.c.business_id == self.business_id,
                    table.c.category_fk == self.category_id,
                )
            )
            deleted += int(getattr(result, "rowcount", 0) or 0)
        self.db.execute(
            sql_delete(categories).where(
                categories.c.business_id == self.business_id,
                categories.c.id == self.category_id,
            )
        )
        self.db.expire_all()
        return deleted


class _TaxRuleRemoval:
    """A tax rule goes with what it worked out: its versions and conditions, the
    assessments that name it, the amounts owed under it and their returns.

    The figures it put on invoices stay where they are, since they are part of what the
    customer was billed and of the books; only the rule's own record of them goes. A
    payment allocated to what it owed is left unallocated, its allocation posting
    deleted with it, so the payment can be set against something else.
    """

    def __init__(self, service: PurgeService, actor: AnyActor, rule_id: uuid.UUID) -> None:
        self.service = service
        self.actor = actor
        self.db = service._db
        self.business_id = actor.business_id
        self.rule_id = rule_id

    def _ids(self, name: str, column: str, values: Iterable[uuid.UUID]) -> list[uuid.UUID]:
        chosen = list(values)
        if not chosen:
            return []
        table = _table(name)
        return list(
            self.db.scalars(
                select(table.c.id).where(
                    table.c.business_id == self.business_id, table.c[column].in_(chosen)
                )
            )
        )

    def _obligations(self) -> list[uuid.UUID]:
        return self._ids("tax_obligations", "rule_fk", [self.rule_id])

    def plan(self, definition: Kind, reference: str) -> PurgePlan:
        obligations = self._obligations()
        counts = [
            PlanCount(
                "Tax worked out on transactions",
                len(self._ids("tax_assessments", "rule_fk", [self.rule_id])),
            ),
            PlanCount("Amounts owed and returns", len(obligations)),
            PlanCount(
                "Payments set against it, left unallocated",
                len(self._ids("tax_payment_allocations", "obligation_fk", obligations)),
            ),
        ]
        return PurgePlan(
            kind=definition.code,
            record_id=self.rule_id,
            reference=reference,
            sentence=_sentence(reference),
            items=[PlanItem(definition.noun, reference, root=True)],
            more=0,
            counts=[count for count in counts if count.count],
        )

    def carry_out(self, archive: Archive) -> int:
        """Delete the rule and its own records; returns how many rows were deleted."""
        obligations = self._obligations()
        allocations = _table("tax_payment_allocations")
        rows = (
            self.db.execute(
                select(allocations.c.payment_fk, allocations.c.journal_entry_fk).where(
                    allocations.c.business_id == self.business_id,
                    allocations.c.obligation_fk.in_(obligations),
                )
            ).all()
            if obligations
            else []
        )
        payments = {row.payment_fk for row in rows}
        archive.watch("tax_payments", payments)
        deleted = 0
        postings = [row.journal_entry_fk for row in rows if row.journal_entry_fk is not None]
        if postings:
            collector = _Collector(self.db, self.business_id)
            collector.add("journal_entries", postings)
            collector.settle_stock()
            deleted += _Deletion(
                self.db, self.business_id, collector, self.service._clock, archive
            ).carry_out()

        def remove(name: str, column: str, values: list[uuid.UUID]) -> None:
            nonlocal deleted
            if not values:
                return
            table = _table(name)
            archive.take(name, self._ids(name, column, values))
            result = self.db.execute(
                sql_delete(table).where(
                    table.c.business_id == self.business_id, table.c[column].in_(values)
                )
            )
            deleted += int(getattr(result, "rowcount", 0) or 0)

        assessments = self._ids("tax_assessments", "rule_fk", [self.rule_id])
        remove("tax_payment_allocations", "obligation_fk", obligations)
        remove("tax_filings", "obligation_fk", obligations)
        remove("tax_overrides", "assessment_fk", assessments)
        remove("tax_assessments", "rule_fk", [self.rule_id])
        remove("tax_obligations", "rule_fk", [self.rule_id])
        remove("tax_rule_conditions", "rule_fk", [self.rule_id])
        remove("tax_rule_versions", "rule_fk", [self.rule_id])
        remove("tax_rules", "id", [self.rule_id])

        if payments:
            table = _table("tax_payments")
            for payment in payments:
                allocated = self.db.scalar(
                    select(func.coalesce(func.sum(allocations.c.amount), 0)).where(
                        allocations.c.payment_fk == payment
                    )
                )
                self.db.execute(
                    update(table).where(table.c.id == payment).values(allocated=allocated)
                )
        self.db.expire_all()
        return deleted


class _UnitRemoval:
    """A unit nothing was ever measured in may go; one in use is withdrawn instead.

    Every quantity recorded in a unit was converted by it, so a unit in use cannot be
    taken away without rewriting what was recorded. The units the installation came
    with are kept, as other units derive from them.
    """

    def __init__(self, db: DbSession, business_id: uuid.UUID, unit_id: uuid.UUID) -> None:
        self.db = db
        self.business_id = business_id
        self.unit_id = unit_id

    def _uses(self) -> int:
        total = 0
        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                if not any(
                    key.column.table.name == "units_of_measure" for key in column.foreign_keys
                ):
                    continue
                query = select(func.count()).select_from(table).where(column == self.unit_id)
                if table.name == "units_of_measure":
                    query = query.where(table.c.id != self.unit_id)
                total += int(self.db.scalar(query) or 0)
        return total

    def plan(self, definition: Kind, reference: str) -> PurgePlan:
        units = _table("units_of_measure")
        system = self.db.scalar(
            select(units.c.is_system).where(
                units.c.business_id == self.business_id, units.c.id == self.unit_id
            )
        )
        if system:
            raise ConflictError("A built-in unit cannot be deleted. Withdraw it instead.")
        if self._uses():
            raise ConflictError("This unit is in use. Withdraw it instead.")
        return PurgePlan(
            kind=definition.code,
            record_id=self.unit_id,
            reference=reference,
            sentence=_sentence(reference),
            items=[PlanItem(definition.noun, reference, root=True)],
        )

    def carry_out(self, archive: Archive) -> int:
        units = _table("units_of_measure")
        archive.take("units_of_measure", [self.unit_id])
        self.db.execute(update(units).where(units.c.id == self.unit_id).values(base_fk=None))
        self.db.execute(
            sql_delete(units).where(
                units.c.business_id == self.business_id, units.c.id == self.unit_id
            )
        )
        self.db.expire_all()
        return 1


# ---------------------------------------------------------------------------------------
# Deleting, and putting right what remains
# ---------------------------------------------------------------------------------------


def _same_plan(plan: PurgePlan, fingerprint: str | None) -> None:
    if fingerprint is not None and fingerprint != plan.fingerprint:
        raise ConflictError(
            "More is linked to this record than when the list was shown. Look at the list "
            "again before deleting.",
            field="confirmation",
        )


class _Deletion:
    def __init__(
        self,
        db: DbSession,
        business_id: uuid.UUID,
        collector: _Collector,
        clock: Clock,
        archive: Archive,
    ) -> None:
        self.archive = archive
        self.db = db
        self.business_id = business_id
        self.collector = collector
        self.ids = collector.ids
        self.clock = clock

    def gone(self, table: str, record_id: uuid.UUID | None) -> bool:
        return record_id is not None and record_id in self.ids.get(table, ())

    def rows(self, table_name: str) -> list[Any]:
        table = _table(table_name)
        found: list[Any] = []
        for chunk in _chunks(self.ids.get(table_name, ())):
            found.extend(self.db.execute(select(table).where(table.c.id.in_(chunk))).all())
        return found

    def carry_out(self) -> int:
        repairs = _Repairs(self)
        repairs.gather()
        pools = self.collector.pools()
        serials = self._serials_touched()
        self.db.flush()
        for name, ids in self.ids.items():
            self.archive.take(name, ids)
        repairs.watch(self.archive)
        self.archive.watch("stock_serials", serials)
        self._unlink()
        deleted = self._delete()
        self.db.expire_all()
        repairs.apply()
        _rebuild_stock(self.db, self.business_id, pools)
        _replace_serials(self.db, self.business_id, serials)
        self.db.flush()
        # The stored bytes of deleted attachments stay, so reinstating finds them.
        return deleted

    def _serials_touched(self) -> set[uuid.UUID]:
        movements = _table("stock_movements")
        found: set[uuid.UUID] = set()
        for chunk in _chunks(self.ids.get("stock_movements", ())):
            found.update(
                self.db.scalars(
                    select(movements.c.serial_fk).where(
                        movements.c.id.in_(chunk), movements.c.serial_fk.is_not(None)
                    )
                ).all()
            )
        return found - self.ids.get("stock_serials", set())

    def _unlink(self) -> None:
        graph = self.collector.graph
        for parent, ids in self.ids.items():
            for edge in graph.children.get(parent, []):
                if edge.cascade:
                    continue
                table = _table(edge.child)
                for chunk in _chunks(ids):
                    clauses: list[Any] = [table.c[edge.column].in_(chunk)]
                    if "business_id" in table.c:
                        clauses.append(table.c.business_id == self.business_id)
                    self.archive.watch(
                        edge.child, self.db.scalars(select(table.c.id).where(*clauses)).all()
                    )
                    self.db.execute(update(table).where(*clauses).values({edge.column: None}))
        # A record that names another of its own kind being deleted with it is cleared
        # first, so the rows can go in any order.
        for name, ids in self.ids.items():
            table = _table(name)
            own = [
                key.parent.name
                for key in table.foreign_keys
                if key.column.table.name == name and key.parent.nullable
            ]
            for column in own:
                for chunk in _chunks(ids):
                    self.db.execute(
                        update(table)
                        .where(table.c.id.in_(chunk), table.c[column].is_not(None))
                        .values({column: None})
                    )

    def _delete(self) -> int:
        deleted = 0
        order = self.collector.graph.order
        for name in sorted(self.ids, key=lambda table: order.get(table, 0), reverse=True):
            table = _table(name)
            for chunk in _chunks(self.ids[name]):
                result = self.db.execute(sql_delete(table).where(table.c.id.in_(chunk)))
                deleted += int(getattr(result, "rowcount", 0) or 0)
        return deleted


class _Repairs:
    """Counts kept by records that survive, taken back for what was deleted."""

    def __init__(self, deletion: _Deletion) -> None:
        self.deletion = deletion
        self.db = deletion.db
        self.adjust: dict[tuple[str, uuid.UUID], dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        self.credited_lines: dict[uuid.UUID, Decimal] = defaultdict(lambda: ZERO)
        self.unconsume: dict[uuid.UUID, Decimal] = defaultdict(lambda: ZERO)
        self.unrelease: dict[uuid.UUID, Decimal] = defaultdict(lambda: ZERO)
        self.subledger: dict[tuple[str, uuid.UUID, uuid.UUID], tuple[Decimal, Decimal]] = {}
        self.unreverse: set[uuid.UUID] = set()
        self.layers: dict[uuid.UUID, tuple[Decimal, Decimal]] = {}
        self.sales_orders: set[uuid.UUID] = set()
        self.purchase_orders: set[uuid.UUID] = set()
        self.invoices: set[uuid.UUID] = set()
        self.supplier_invoices: set[uuid.UUID] = set()
        self.deposits: set[uuid.UUID] = set()
        self.sales: set[uuid.UUID] = set()
        self.obligations: set[uuid.UUID] = set()

    def bump(self, table: str, record_id: uuid.UUID | None, column: str, by: Decimal) -> None:
        if record_id is None or self.deletion.gone(table, record_id) or by == ZERO:
            return
        self.adjust[(table, record_id)][column] += by

    # -- gathering, before the rows go --------------------------------------------------

    def gather(self) -> None:
        d = self.deletion
        for row in d.rows("receipt_allocations"):
            self.bump("customer_receipts", row.receipt_fk, "allocated", -row.amount)
            self.bump("sales_invoices", row.invoice_fk, "amount_received", -row.amount)
            self.invoices.add(row.invoice_fk)
        for row in d.rows("deposit_applications"):
            self.bump("sales_invoices", row.invoice_fk, "amount_received", -row.amount)
            self.bump("customer_deposits", row.deposit_fk, "applied", -row.amount)
            self.invoices.add(row.invoice_fk)
            self.deposits.add(row.deposit_fk)
        for row in d.rows("customer_credit_notes"):
            self.bump("sales_invoices", row.invoice_fk, "amount_credited", -row.total)
            self.invoices.add(row.invoice_fk)
            if not d.gone("sales_invoices", row.invoice_fk):
                for entry in row.lines or []:
                    try:
                        line_id = uuid.UUID(str(entry["invoice_line_id"]))
                        quantity = Decimal(str(entry["quantity"]))
                    except (KeyError, ValueError, ArithmeticError):
                        continue
                    if not d.gone("sales_invoice_lines", line_id):
                        self.credited_lines[line_id] += quantity
        for row in d.rows("debt_provisions"):
            self.bump("sales_invoices", row.invoice_fk, "amount_provided", -row.amount)
        for row in d.rows("sales_invoice_lines"):
            self.bump(
                "sales_order_lines", row.sales_order_line_fk, "quantity_invoiced", -row.quantity
            )
        self._shipments()
        self._receipts()
        billed = {
            row.id
            for row in d.rows("supplier_invoices")
            if row.state in ("posted", "partially_paid", "paid")
        }
        for row in d.rows("supplier_invoice_lines"):
            if row.invoice_fk in billed:
                self.bump(
                    "purchase_order_lines",
                    row.purchase_order_line_fk,
                    "quantity_invoiced",
                    -row.quantity,
                )
        for row in d.rows("supplier_payment_allocations"):
            self.bump("supplier_invoices", row.invoice_fk, "amount_paid", -row.amount)
            self.supplier_invoices.add(row.invoice_fk)
        for row in d.rows("supplier_credit_notes"):
            self.bump("supplier_invoices", row.invoice_fk, "amount_credited", -row.base_amount)
            if row.invoice_fk is not None:
                self.supplier_invoices.add(row.invoice_fk)
        self._purchase_lines()
        self._refunds()
        self._releases()
        self._postings()
        self._layers()
        for row in d.rows("tax_assessments"):
            if row.obligation_fk is not None:
                self.obligations.add(row.obligation_fk)
        for row in d.rows("sales_order_lines"):
            self.sales_orders.add(row.order_fk)
        for row in d.rows("purchase_order_lines"):
            self.purchase_orders.add(row.order_fk)

    def _state_of(self, table_name: str, record_id: uuid.UUID) -> str | None:
        table = _table(table_name)
        return self.db.scalar(select(table.c.state).where(table.c.id == record_id))

    def _shipments(self) -> None:
        d = self.deletion
        shipments = {row.id: row for row in d.rows("shipments")}
        exceptions = d.rows("delivery_exceptions")
        for line in d.rows("shipment_lines"):
            shipment = shipments.get(line.shipment_fk)
            if shipment is None or shipment.dispatch_operation_id is None:
                continue
            order_line = line.sales_order_line_fk
            if d.gone("sales_order_lines", order_line):
                continue
            still_out = (
                line.quantity
                - line.quantity_returned
                - line.quantity_damaged
                - line.quantity_lost
                - line.quantity_customer_returned
            )
            self.bump("sales_order_lines", order_line, "quantity_dispatched", -still_out)
            self.bump(
                "sales_order_lines",
                order_line,
                "quantity_delivered",
                -(line.quantity_delivered - line.quantity_customer_returned),
            )
            self.bump(
                "sales_order_lines",
                order_line,
                "quantity_assembled",
                line.quantity_damaged + line.quantity_lost + line.quantity_customer_returned,
            )
            cancelled = sum(
                (
                    item.quantity
                    for item in exceptions
                    if item.shipment_line_fk == line.id
                    and item.kind == "customer_return"
                    and not item.replacement_owed
                ),
                ZERO,
            )
            self.bump("sales_order_lines", order_line, "quantity_cancelled", -cancelled)
            self.unconsume[order_line] += line.quantity

    def _receipts(self) -> None:
        d = self.deletion
        posted = {row.id for row in d.rows("goods_receipts") if row.state == "posted"}
        returned: dict[uuid.UUID, Decimal] = defaultdict(lambda: ZERO)
        for movement in d.rows("stock_movements"):
            if (
                movement.source_type == "supplier_return"
                and movement.source_id is not None
                and movement.quantity < ZERO
            ):
                returned[movement.source_id] -= movement.quantity
        for line in d.rows("goods_receipt_lines"):
            if line.receipt_fk not in posted or d.gone(
                "purchase_order_lines", line.purchase_order_line_fk
            ):
                continue
            back = returned.get(line.id, ZERO)
            ordered = line.purchase_order_line_fk
            self.bump("purchase_order_lines", ordered, "quantity_received", -line.quantity_received)
            self.bump(
                "purchase_order_lines",
                ordered,
                "quantity_accepted",
                -(line.quantity_accepted - back),
            )
            self.bump(
                "purchase_order_lines",
                ordered,
                "quantity_rejected",
                -(line.quantity_rejected + back),
            )
            order_line = _table("purchase_order_lines")
            found = self.db.execute(
                select(order_line.c.order_fk, order_line.c.sales_order_line_fk).where(
                    order_line.c.id == ordered
                )
            ).first()
            if found is None:
                continue
            self.purchase_orders.add(found.order_fk)
            if found.sales_order_line_fk is not None and line.quantity_accepted > ZERO:
                self.bump(
                    "sales_order_lines",
                    found.sales_order_line_fk,
                    "quantity_received",
                    -line.quantity_accepted,
                )

    def _purchase_lines(self) -> None:
        d = self.deletion
        orders = {row.id: row for row in d.rows("purchase_orders")}
        for line in d.rows("purchase_order_lines"):
            if line.sales_order_line_fk is None or d.gone(
                "sales_order_lines", line.sales_order_line_fk
            ):
                continue
            order = orders.get(line.order_fk)
            state = (
                order.state
                if order is not None
                else self._state_of("purchase_orders", line.order_fk)
            )
            if state in ("issued", "partially_received", "received"):
                procured = line.quantity_ordered
            elif state == "closed":
                procured = line.quantity_received
            else:
                continue
            self.bump("sales_order_lines", line.sales_order_line_fk, "quantity_procured", -procured)

    def _refunds(self) -> None:
        d = self.deletion
        for refund in d.rows("pos_refunds"):
            if d.gone("pos_sales", refund.sale_fk):
                continue
            self.bump("pos_sales", refund.sale_fk, "refunded_total", -refund.total)
            self.sales.add(refund.sale_fk)
            if refund.method == "on_account":
                invoices = _table("sales_invoices")
                invoice = self.db.scalar(
                    select(invoices.c.id).where(invoices.c.pos_sale_fk == refund.sale_fk)
                )
                if invoice is not None:
                    self.bump("sales_invoices", invoice, "amount_credited", -refund.total)
                    self.invoices.add(invoice)
        for line in d.rows("pos_refund_lines"):
            self.bump("pos_sale_lines", line.sale_line_fk, "quantity_refunded", -line.quantity)

    def _releases(self) -> None:
        for movement in self.deletion.rows("stock_movements"):
            if (
                movement.movement_type == "release"
                and movement.source_type == "reservation"
                and movement.source_id is not None
                and movement.state == StockState.RESERVED.value
                and movement.quantity < ZERO
                and movement.reverses_operation_id is None
                and not self.deletion.gone("stock_reservations", movement.source_id)
            ):
                self.unrelease[movement.source_id] -= movement.quantity

    def _postings(self) -> None:
        d = self.deletion
        entries = {row.id: row for row in d.rows("journal_entries")}
        applied = {key for key, row in entries.items() if row.state in ("posted", "reversed")}
        totals: dict[tuple[str, uuid.UUID, uuid.UUID], list[Decimal]] = defaultdict(
            lambda: [ZERO, ZERO]
        )
        for line in d.rows("journal_lines"):
            if line.entry_fk not in applied or line.party_fk is None or line.subledger is None:
                continue
            key = (line.subledger, line.party_fk, line.account_fk)
            totals[key][0] += line.base_debit
            totals[key][1] += line.base_credit
        self.subledger = {key: (value[0], value[1]) for key, value in totals.items()}
        table = _table("journal_entries")
        for chunk in _chunks(entries):
            for survivor in self.db.scalars(
                select(table.c.id).where(
                    table.c.business_id == d.business_id, table.c.reversed_by_fk.in_(chunk)
                )
            ).all():
                if survivor not in entries:
                    self.unreverse.add(survivor)

    def _layers(self) -> None:
        d = self.deletion
        back: dict[uuid.UUID, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO])
        for row in d.rows("layer_consumptions"):
            if d.gone("cost_layers", row.layer_fk):
                continue
            back[row.layer_fk][0] += row.quantity
            back[row.layer_fk][1] += row.value
        self.layers = {key: (value[0], value[1]) for key, value in back.items()}

    def watch(self, archive: Archive) -> None:
        """Have the archive note every row ``apply`` may change."""
        holds = _table("stock_reservations")
        balances = _table("subledger_balances")
        lines = _table("journal_lines")
        for table_name, record_id in self.adjust:
            archive.watch(table_name, [record_id])
        archive.watch("sales_invoice_lines", self.credited_lines)
        archive.watch("cost_layers", self.layers)
        archive.watch("stock_reservations", self.unrelease)
        for chunk in _chunks(self.unconsume):
            archive.watch(
                "stock_reservations",
                self.db.scalars(
                    select(holds.c.id).where(holds.c.sales_order_line_fk.in_(chunk))
                ).all(),
            )
        for subledger, party, account in self.subledger:
            archive.watch(
                "subledger_balances",
                self.db.scalars(
                    select(balances.c.id).where(
                        balances.c.business_id == self.deletion.business_id,
                        balances.c.subledger == subledger,
                        balances.c.party_fk == party,
                        balances.c.account_fk == account,
                    )
                ).all(),
            )
        archive.watch("journal_entries", self.unreverse)
        for chunk in _chunks(self.unreverse):
            archive.watch(
                "journal_lines",
                self.db.scalars(select(lines.c.id).where(lines.c.entry_fk.in_(chunk))).all(),
            )
        archive.watch("customer_deposits", self.deposits)
        archive.watch("sales_invoices", self.invoices)
        archive.watch("supplier_invoices", self.supplier_invoices)
        archive.watch("pos_sales", self.sales)
        archive.watch("purchase_orders", self.purchase_orders)
        archive.watch("tax_obligations", self.obligations)
        order_lines = _table("sales_order_lines")
        named = {
            record_id for table_name, record_id in self.adjust if table_name == "sales_order_lines"
        } | set(self.unconsume)
        orders = set(self.sales_orders)
        for chunk in _chunks(named):
            orders.update(
                self.db.scalars(
                    select(order_lines.c.order_fk).where(order_lines.c.id.in_(chunk))
                ).all()
            )
        archive.watch("sales_orders", orders)
        for chunk in _chunks(orders):
            archive.watch(
                "sales_order_lines",
                self.db.scalars(
                    select(order_lines.c.id).where(order_lines.c.order_fk.in_(chunk))
                ).all(),
            )

    # -- applying, once the rows have gone -----------------------------------------------

    def apply(self) -> None:
        from nickland.domain.money import money
        from nickland.persistence.finance_models import (
            SalesInvoiceLine,
        )
        from nickland.persistence.inventory_models import CostLayer, StockReservation
        from nickland.persistence.ledger_models import SubledgerBalance
        from nickland.persistence.order_models import (
            SalesOrderLine,
        )

        db = self.db
        clock = self.deletion.clock
        business_id = self.deletion.business_id
        tables = Base.metadata.tables
        for (table_name, record_id), changes in self.adjust.items():
            table = tables[table_name]
            current = db.execute(
                select(*(table.c[column] for column in changes)).where(table.c.id == record_id)
            ).first()
            if current is None:
                continue
            values = {
                column: money(max(ZERO, (current[index] or ZERO) + changes[column]))
                for index, column in enumerate(changes)
            }
            db.execute(update(table).where(table.c.id == record_id).values(values))
        for line_id, quantity in self.credited_lines.items():
            credited = db.get(SalesInvoiceLine, line_id)
            if credited is not None:
                credited.quantity_credited = money(max(ZERO, credited.quantity_credited - quantity))

        for (subledger, party, account), (debit, credit) in self.subledger.items():
            row = db.scalar(
                select(SubledgerBalance).where(
                    SubledgerBalance.business_id == business_id,
                    SubledgerBalance.subledger == subledger,
                    SubledgerBalance.party_fk == party,
                    SubledgerBalance.account_fk == account,
                )
            )
            if row is not None:
                row.debit = money(row.debit - debit)
                row.credit = money(row.credit - credit)
        entries, entry_lines = _table("journal_entries"), _table("journal_lines")
        for chunk in _chunks(self.unreverse):
            db.execute(
                update(entries)
                .where(entries.c.id.in_(chunk))
                .values(state="posted", reversed_by_fk=None, reversal_reason=None)
            )
            db.execute(
                update(entry_lines).where(entry_lines.c.entry_fk.in_(chunk)).values(state="posted")
            )

        for layer_id, (quantity, value) in self.layers.items():
            layer = db.get(CostLayer, layer_id)
            if layer is None:
                continue
            layer.quantity_remaining = min(
                layer.quantity_received, layer.quantity_remaining + quantity
            )
            layer.value_remaining = money(max(ZERO, layer.value_remaining + value))

        for order_line, quantity in self.unconsume.items():
            remaining = quantity
            holds = db.scalars(
                select(StockReservation)
                .where(
                    StockReservation.sales_order_line_fk == order_line,
                    StockReservation.quantity_consumed > 0,
                )
                .order_by(StockReservation.created_at.desc(), StockReservation.id.desc())
            ).all()
            for hold in holds:
                if remaining <= ZERO:
                    break
                portion = min(hold.quantity_consumed, remaining)
                hold.quantity_consumed = money(hold.quantity_consumed - portion)
                hold.state = "active"
                remaining -= portion
        for reservation_id, quantity in self.unrelease.items():
            released = db.get(StockReservation, reservation_id)
            if released is not None:
                released.quantity_released = money(max(ZERO, released.quantity_released - quantity))
                released.state = "active"
        db.flush()

        touched = set(self.sales_orders)
        for (table_name, record_id), _changes in self.adjust.items():
            if table_name == "sales_order_lines":
                line = db.get(SalesOrderLine, record_id)
                if line is not None:
                    touched.add(line.order_fk)
        for order_line in self.unconsume:
            line = db.get(SalesOrderLine, order_line)
            if line is not None:
                touched.add(line.order_fk)
        _refresh_states(
            db,
            business_id,
            clock,
            deposits=self.deposits,
            invoices=self.invoices,
            supplier_invoices=self.supplier_invoices,
            sales=self.sales,
            purchase_orders=self.purchase_orders,
            sales_orders=touched,
            obligations=self.obligations,
        )


def _refresh_states(
    db: DbSession,
    business_id: uuid.UUID,
    clock: Clock,
    *,
    deposits: Iterable[uuid.UUID],
    invoices: Iterable[uuid.UUID],
    supplier_invoices: Iterable[uuid.UUID],
    sales: Iterable[uuid.UUID],
    purchase_orders: Iterable[uuid.UUID],
    sales_orders: Iterable[uuid.UUID],
    obligations: Iterable[uuid.UUID],
) -> None:
    """Work out again the state each record's figures leave it in."""
    from nickland.application.services.orders import SalesOrderService
    from nickland.application.services.receivables import ReceivablesService
    from nickland.application.services.supplier_billing import SupplierBillingService
    from nickland.application.services.taxation import TaxService
    from nickland.domain.orders import PurchaseOrderState
    from nickland.persistence.finance_models import CustomerDeposit, SalesInvoice
    from nickland.persistence.order_models import PurchaseOrder, SalesOrder, SupplierInvoice
    from nickland.persistence.pos_models import PosSale

    receivables = ReceivablesService(db, clock=clock)
    for deposit_id in deposits:
        deposit = db.get(CustomerDeposit, deposit_id)
        if deposit is not None:
            deposit.state = receivables._deposit_state(deposit).value
    for invoice_id in invoices:
        invoice = db.get(SalesInvoice, invoice_id)
        if invoice is not None and invoice.state not in ("draft", "cancelled"):
            receivables._settle_state(invoice)
    billing = SupplierBillingService(db, clock=clock)
    for invoice_id in supplier_invoices:
        supplier_invoice = db.get(SupplierInvoice, invoice_id)
        if supplier_invoice is not None:
            billing._settle_state(supplier_invoice)
    for sale_id in sales:
        sale = db.get(PosSale, sale_id)
        if sale is None or sale.state not in ("refunded", "partially_refunded", "voided"):
            continue
        if all(line.quantity_refunded <= ZERO for line in sale.lines):
            sale.state = "completed"
            sale.void_reason = None
        elif any(line.quantity_refunded < line.quantity for line in sale.lines):
            sale.state = "partially_refunded"
    for order_id in purchase_orders:
        purchase = db.get(PurchaseOrder, order_id)
        if purchase is None or purchase.state not in ("issued", "partially_received", "received"):
            continue
        ordered = sum((line.quantity_ordered for line in purchase.lines), ZERO)
        received = sum((line.quantity_received for line in purchase.lines), ZERO)
        if received <= ZERO:
            purchase.state = PurchaseOrderState.ISSUED.value
        elif received < ordered:
            purchase.state = PurchaseOrderState.PARTIALLY_RECEIVED.value
    orders = SalesOrderService(db, clock=clock)
    for order_id in sales_orders:
        order = db.get(SalesOrder, order_id)
        if order is not None and order.lines:
            orders._refresh_position(order)
    owed: set[uuid.UUID | None] = set(obligations)
    if owed:
        TaxService(db, clock=clock)._refresh_obligations(business_id, owed)
    db.flush()


def _rebuild_stock(
    db: DbSession, business_id: uuid.UUID, pools: set[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    """Balances and positions, summed again from the movements that remain."""
    from nickland.persistence.inventory_models import StockBalance, StockMovement, StockPosition

    for product, warehouse in pools:
        movements = db.scalars(
            select(StockMovement).where(
                StockMovement.business_id == business_id,
                StockMovement.product_fk == product,
                StockMovement.warehouse_fk == warehouse,
            )
        ).all()
        places: dict[tuple[Any, ...], Decimal] = defaultdict(lambda: ZERO)
        states: dict[str, Decimal] = defaultdict(lambda: ZERO)
        last = 0
        for movement in movements:
            states[movement.state] += movement.quantity
            last = max(last, movement.sequence)
            if movement.state in PHYSICAL:
                places[
                    (movement.location_fk, movement.bin_fk, movement.batch_fk, movement.state)
                ] += movement.quantity
        balances = _table("stock_balances")
        db.execute(
            sql_delete(balances).where(
                balances.c.business_id == business_id,
                balances.c.product_fk == product,
                balances.c.warehouse_fk == warehouse,
            )
        )
        for (location, bin_id, batch, state), quantity in places.items():
            if quantity == ZERO:
                continue
            db.add(
                StockBalance(
                    business_id=business_id,
                    product_fk=product,
                    warehouse_fk=warehouse,
                    location_fk=location,
                    bin_fk=bin_id,
                    batch_fk=batch,
                    state=state,
                    quantity=quantity,
                )
            )
        position = db.scalar(
            select(StockPosition).where(
                StockPosition.business_id == business_id,
                StockPosition.product_fk == product,
                StockPosition.warehouse_fk == warehouse,
            )
        )
        if position is None:
            position = StockPosition(
                business_id=business_id, product_fk=product, warehouse_fk=warehouse
            )
            db.add(position)
        for state, attribute in POSITION_FIELD.items():
            setattr(position, attribute, states.get(state, ZERO))
        position.sequence = last
    db.flush()


def _replace_serials(db: DbSession, business_id: uuid.UUID, serials: set[uuid.UUID]) -> None:
    """Each serial number goes back where its remaining movements leave it."""
    from nickland.persistence.inventory_models import StockMovement, StockSerial

    for serial_id in serials:
        serial = db.get(StockSerial, serial_id)
        if serial is None:
            continue
        movements = db.scalars(
            select(StockMovement)
            .where(StockMovement.business_id == business_id, StockMovement.serial_fk == serial_id)
            .order_by(StockMovement.created_at, StockMovement.sequence)
        ).all()
        if not movements:
            db.delete(serial)
            continue
        held: dict[tuple[Any, ...], Decimal] = defaultdict(lambda: ZERO)
        for movement in movements:
            held[
                (movement.warehouse_fk, movement.location_fk, movement.bin_fk, movement.state)
            ] += movement.quantity
        place = next((key for key, quantity in held.items() if quantity > ZERO), None)
        if place is not None:
            warehouse, location, bin_id, state = place
            serial.warehouse_fk = warehouse
            serial.location_fk = location
            serial.bin_fk = bin_id
            serial.state = SERIAL_STATE_FOR[StockState(state)].value
        else:
            serial.warehouse_fk = None
            serial.location_fk = None
            serial.bin_fk = None
            serial.state = serial_state_after(movements[-1].movement_type).value
    db.flush()


# ---------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------


def _require(actor: AnyActor) -> None:
    if actor.is_administrator:
        return
    if not actor.has("record.purge"):
        raise PermissionDeniedError("record.purge")


def _kind(code: str) -> Kind:
    found = KINDS.get(code)
    if found is None:
        raise NotFoundError("Nothing of that kind can be deleted.")
    return found


def _sentence(reference: str) -> str:
    return f"Delete {reference} permanently"


def _noun_of(table: str, row: Any, noun: str) -> str:
    if table == "parties":
        customer, supplier = bool(row.get("is_customer")), bool(row.get("is_supplier"))
        if customer and supplier:
            return "Customer and supplier"
        if customer:
            return "Customer"
        if supplier:
            return "Supplier"
    return noun


def _label(table: str, row: Any) -> str:
    if table == "products":
        return f"{row['sku']} {row['name']}".strip()
    if table in {"parties", "product_categories", "units_of_measure", "tax_rules"}:
        return str(row["name"])
    if table == "discount_limits":
        return str(row["role_code"])
    if table == "margin_policies":
        return f"{row['scope']} {row['method']} {row['rate']}"
    if table == "customer_prices":
        return f"{row['price']} {row['currency_code']}"
    if table == "landed_charges":
        return str(row.get("reference") or row["category"])
    if table == "inspections":
        return str(row["inspected_on"])
    for column in ("number", "reference", "code", "name", "supplier_reference", "label"):
        value = row.get(column)
        if value:
            return str(value)
    return str(row["id"])[:8]


def serial_state_after(movement_type: str) -> SerialState:
    """Where a serial stands once the last of its movements took it out of stock."""
    from nickland.application.services.stock import SERIAL_AFTER
    from nickland.domain.inventory import MovementType

    try:
        return SERIAL_AFTER.get(MovementType(movement_type), SerialState.WRITTEN_OFF)
    except ValueError:
        return SerialState.WRITTEN_OFF


__all__ = [
    "KINDS",
    "Kind",
    "PlanCount",
    "PlanItem",
    "PurgeOutcome",
    "PurgePlan",
    "PurgeService",
    "serial_state_after",
]
