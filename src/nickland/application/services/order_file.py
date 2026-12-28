"""The order file: everything about one sales order, from the request to the last receipt.

It reads what the other services recorded and holds nothing of its own, so it cannot
disagree with them. The money of an order is worked out here in one place: what it was
worth, what it cost, including the costs met while carrying it out, and what is left.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session as DbSession

from nickland.application.context import AnyActor
from nickland.application.services.orders import SalesOrderService
from nickland.application.services.profitability import ProfitabilityService
from nickland.domain.documents import DocumentKind
from nickland.domain.errors import ConflictError, NotFoundError
from nickland.domain.finance import ExpenseState, InvoiceState, OrderCostKind
from nickland.domain.money import ZERO, money
from nickland.domain.orders import SalesOrderState
from nickland.persistence.catalogue_models import Party
from nickland.persistence.dispatch_models import Shipment
from nickland.persistence.document_models import DocumentType, IssuedDocument
from nickland.persistence.finance_models import (
    CustomerCreditNote,
    CustomerDeposit,
    CustomerReceipt,
    Expense,
    ReceiptAllocation,
    SalesInvoice,
)
from nickland.persistence.models import Attachment
from nickland.persistence.order_models import (
    CustomerAcceptance,
    GoodsReceipt,
    PurchaseOrder,
    SalesOrder,
    SupplierCreditNote,
    SupplierInvoice,
    SupplierPayment,
    SupplierPaymentAllocation,
)
from nickland.persistence.pricing_models import (
    Quotation,
    QuotationRequest,
    SupplierQuotation,
    SupplierRequest,
)
from nickland.platform.clock import Clock, SystemClock


@dataclass(frozen=True, slots=True)
class Paper:
    """A document or file kept against an entry, opened from it."""

    id: uuid.UUID
    label: str
    kind: str
    """``document`` for one the business issued, ``file`` for one attached."""


@dataclass(slots=True)
class Entry:
    """One thing that happened on the order."""

    on: date
    stage: str
    """The part of the order it belongs to: ``quote``, ``supply``, ``delivery``,
    ``payment`` or ``cost``."""
    label: str
    record: str
    """What kind of record it is, so that the interface opens the right page."""
    record_id: uuid.UUID
    number: str
    party: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    state: str | None = None
    papers: list[Paper] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class OrderMoney:
    """What the order earned and cost, before the tax collected for the state."""

    revenue: Decimal
    goods: Decimal
    goods_estimated: bool
    """Part of the cost of goods is still the price expected rather than one billed."""
    costs: Decimal
    commission: Decimal
    lost: Decimal
    """Written off as never to be paid."""
    payable: Decimal
    received: Decimal
    outstanding: Decimal

    @property
    def spent(self) -> Decimal:
        return money(self.goods + self.costs + self.commission + self.lost)

    @property
    def profit(self) -> Decimal:
        return money(self.revenue - self.spent)

    @property
    def margin(self) -> Decimal | None:
        if self.revenue <= ZERO:
            return None
        return (self.profit / self.revenue * 100).quantize(Decimal("0.1"))


@dataclass(frozen=True, slots=True)
class OrderSummary:
    order: SalesOrder
    customer: str
    stage: str
    money: OrderMoney


@dataclass(frozen=True, slots=True)
class CostByKind:
    kind: str
    label: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class OrderFile:
    summary: OrderSummary
    costs: list[CostByKind]
    entries: list[Entry]


class OrderFileService:
    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._orders = SalesOrderService(session, clock=self._clock)
        self._profit = ProfitabilityService(session)

    # -- the list ---------------------------------------------------------------------------

    def orders(
        self,
        actor: AnyActor,
        *,
        search: str | None = None,
        start: date | None = None,
        end: date | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[OrderSummary], int]:
        """Orders, newest first, each with what it earned and cost."""
        actor.require("report.view")
        query = (
            select(SalesOrder)
            .join(Party, Party.id == SalesOrder.customer_fk)
            .where(SalesOrder.business_id == _business_of(actor))
        )
        if start is not None:
            query = query.where(SalesOrder.ordered_on >= start)
        if end is not None:
            query = query.where(SalesOrder.ordered_on <= end)
        if search and search.strip():
            sought = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{sought}%"
            query = query.where(
                or_(
                    SalesOrder.number.ilike(like, escape="\\"),
                    SalesOrder.customer_reference.ilike(like, escape="\\"),
                    Party.name.ilike(like, escape="\\"),
                )
            )
        total = self._db.scalar(select(func.count()).select_from(query.subquery())) or 0
        found = self._db.scalars(
            query.order_by(SalesOrder.ordered_on.desc(), SalesOrder.number.desc())
            .offset(max(offset, 0))
            .limit(max(min(limit, 100), 1))
        ).all()
        return [self._summary(order) for order in found], total

    def _summary(self, order: SalesOrder) -> OrderSummary:
        return OrderSummary(
            order=order,
            customer=self._party(order.customer_fk) or "",
            stage=self._orders.stage(order),
            money=self.money_of(order),
        )

    # -- the money --------------------------------------------------------------------------

    def money_of(self, order: SalesOrder) -> OrderMoney:
        invoices = self._all(SalesInvoice, SalesInvoice.sales_order_fk == order.id)
        notes = self._all(
            CustomerCreditNote,
            CustomerCreditNote.invoice_fk.in_([invoice.id for invoice in invoices]),
        )
        credited = sum((note.net for note in notes), ZERO)
        credited_gross = sum((note.total for note in notes), ZERO)
        written_off = sum((invoice.amount_written_off for invoice in invoices), ZERO)
        cancelled, cancelled_gross = order.never_billed
        goods = commission = ZERO
        estimated = False
        for line in order.lines:
            ordered = line.quantity_ordered or Decimal(1)
            live = line.quantity_ordered - line.quantity_cancelled
            if live <= ZERO:
                continue
            unit = self._profit.actual_unit_cost(line)
            if unit is None:
                unit = self._profit.agreed_unit_cost(line)
                estimated = estimated or unit is not None
            if unit is None:
                unit = line.expected_unit_cost
                estimated = estimated or bool(unit)
            goods += (unit or ZERO) * live
            if line.quotation_line_fk is not None:
                commission += self._profit.commission_of(line.quotation_line_fk) * live / ordered
        settled = self._orders.settlement(order)
        void = order.state == SalesOrderState.CANCELLED.value
        return OrderMoney(
            revenue=ZERO if void else money(order.net_total - cancelled - credited),
            goods=money(goods),
            goods_estimated=estimated,
            costs=money(sum((cost.net for cost in self._costs(order)), ZERO)),
            commission=money(commission),
            lost=money(written_off),
            payable=ZERO if void else money(order.total_payable - cancelled_gross - credited_gross),
            # What is settled by a credit note or written off was never received.
            received=money(settled.paid - credited_gross - written_off),
            outstanding=ZERO if void else settled.balance,
        )

    def _costs(self, order: SalesOrder) -> list[Expense]:
        """What was spent on carrying the order out, besides the goods themselves."""
        return self._all(
            Expense,
            Expense.sales_order_fk == order.id,
            Expense.state != ExpenseState.REJECTED.value,
        )

    # -- one order --------------------------------------------------------------------------

    def file(self, actor: AnyActor, order_id: uuid.UUID) -> OrderFile:
        """Everything recorded about the order, in the order it happened."""
        actor.require("report.view")
        order = self._db.get(SalesOrder, order_id)
        if order is None or order.business_id != _business_of(actor):
            raise NotFoundError("Order not found.")
        entries = [
            *self._quoting(order),
            *self._supplying(order),
            *self._delivering(order),
            *self._paying(order),
        ]
        costs = self._costs(order)
        by_kind: dict[str, Decimal] = {}
        for cost in costs:
            kind = cost.cost_kind or OrderCostKind.OTHER.value
            by_kind[kind] = by_kind.get(kind, ZERO) + cost.net
            entries.append(
                Entry(
                    on=cost.incurred_on,
                    stage="cost",
                    label=OrderCostKind(kind).label,
                    record="expense",
                    record_id=cost.id,
                    number=cost.number,
                    party=cost.payee_name,
                    amount=cost.total,
                    state=_words(ExpenseState(cost.state)),
                )
            )
        self._attach_papers(order.business_id, entries, costs)
        entries.sort(key=lambda entry: (entry.on, _STAGES.index(entry.stage)))
        return OrderFile(
            summary=self._summary(order),
            costs=[
                CostByKind(kind=kind, label=OrderCostKind(kind).label, amount=money(amount))
                for kind, amount in sorted(by_kind.items(), key=lambda item: -item[1])
            ],
            entries=entries,
        )

    def _quoting(self, order: SalesOrder) -> Iterable[Entry]:
        quotation = self._db.get(Quotation, order.quotation_fk) if order.quotation_fk else None
        if quotation is not None:
            request = (
                self._db.get(QuotationRequest, quotation.request_fk)
                if quotation.request_fk
                else None
            )
            if request is not None:
                yield Entry(
                    on=request.received_on,
                    stage="quote",
                    label="Request received",
                    record="request",
                    record_id=request.id,
                    number=request.number,
                    party=self._party(request.customer_fk),
                )
            for made in self._all(
                Quotation,
                Quotation.business_id == order.business_id,
                Quotation.number == quotation.number,
            ):
                yield Entry(
                    on=made.quoted_on,
                    stage="quote",
                    label="Quotation"
                    if made.revision <= 1
                    else f"Quotation, version {made.revision}",
                    record="quotation",
                    record_id=made.id,
                    number=made.number,
                    party=self._party(made.customer_fk),
                    amount=made.total_payable,
                    currency=made.currency_code,
                    state=_words(made.state),
                )
            for accepted in self._all(
                CustomerAcceptance, CustomerAcceptance.quotation_fk == quotation.id
            ):
                yield Entry(
                    on=accepted.accepted_on,
                    stage="quote",
                    label="Accepted by the customer",
                    record="acceptance",
                    record_id=accepted.id,
                    number=accepted.reference or quotation.number,
                    party=self._party(quotation.customer_fk),
                )
        yield Entry(
            on=order.ordered_on,
            stage="quote",
            label="Order",
            record="sales_order",
            record_id=order.id,
            number=order.number,
            party=self._party(order.customer_fk),
            amount=order.total_payable,
            currency=order.currency_code,
            state=_words(order.state),
        )

    def _supplying(self, order: SalesOrder) -> Iterable[Entry]:
        purchases = self._all(PurchaseOrder, PurchaseOrder.sales_order_fk == order.id)
        quotation = self._db.get(Quotation, order.quotation_fk) if order.quotation_fk else None
        request_id = quotation.request_fk if quotation else None
        chosen = {item.supplier_quotation_fk for item in purchases if item.supplier_quotation_fk}
        if request_id is not None:
            for asked in self._all(SupplierRequest, SupplierRequest.request_fk == request_id):
                if asked.issued_on is None:
                    continue
                yield Entry(
                    on=asked.issued_on,
                    stage="supply",
                    label="Price requested",
                    record="supplier_request",
                    record_id=asked.id,
                    number=asked.number,
                    party=self._party(asked.supplier_fk),
                )
        for offered in self._all(
            SupplierQuotation,
            or_(
                SupplierQuotation.id.in_(chosen),
                SupplierQuotation.request_fk == request_id
                if request_id is not None
                else SupplierQuotation.id.in_(chosen),
            ),
        ):
            yield Entry(
                on=offered.received_on,
                stage="supply",
                label="Supplier quotation",
                record="supplier_quotation",
                record_id=offered.id,
                number=offered.reference,
                party=self._party(offered.supplier_fk),
            )
        for purchase in purchases:
            supplier = self._party(purchase.supplier_fk)
            yield Entry(
                on=purchase.ordered_on,
                stage="supply",
                label="Purchase order",
                record="purchase_order",
                record_id=purchase.id,
                number=purchase.number,
                party=supplier,
                amount=purchase.total,
                currency=purchase.currency_code,
                state=_words(purchase.state),
            )
            for receipt in self._all(GoodsReceipt, GoodsReceipt.purchase_order_fk == purchase.id):
                yield Entry(
                    on=receipt.received_on,
                    stage="supply",
                    label="Goods received",
                    record="goods_receipt",
                    record_id=receipt.id,
                    number=receipt.number,
                    party=supplier,
                    amount=receipt.accepted_value,
                )
        bills = self._all(
            SupplierInvoice,
            SupplierInvoice.purchase_order_fk.in_([item.id for item in purchases]),
        )
        for bill in bills:
            yield Entry(
                on=bill.invoiced_on,
                stage="supply",
                label="Supplier bill",
                record="supplier_invoice",
                record_id=bill.id,
                number=bill.supplier_reference or bill.number,
                party=self._party(bill.supplier_fk),
                amount=bill.total,
                currency=bill.currency_code,
                state=_words(bill.state),
            )
        for note in self._all(
            SupplierCreditNote, SupplierCreditNote.invoice_fk.in_([bill.id for bill in bills])
        ):
            yield Entry(
                on=note.credited_on,
                stage="supply",
                label="Supplier credit",
                record="supplier_invoice",
                record_id=note.invoice_fk or note.id,
                number=note.supplier_reference or "",
                party=self._party(note.supplier_fk),
                amount=note.amount,
            )
        paid: dict[uuid.UUID, Decimal] = {}
        for share in self._all(
            SupplierPaymentAllocation,
            SupplierPaymentAllocation.invoice_fk.in_([bill.id for bill in bills]),
        ):
            paid[share.payment_fk] = paid.get(share.payment_fk, ZERO) + share.amount
        for payment in self._all(SupplierPayment, SupplierPayment.id.in_(paid)):
            yield Entry(
                on=payment.paid_on,
                stage="supply",
                label="Supplier paid",
                record="supplier_payment",
                record_id=payment.id,
                number=payment.number,
                party=self._party(payment.supplier_fk),
                amount=paid[payment.id],
            )

    def _delivering(self, order: SalesOrder) -> Iterable[Entry]:
        for shipment in self._all(Shipment, Shipment.sales_order_fk == order.id):
            to = shipment.destination or self._party(shipment.customer_fk)
            yield Entry(
                on=shipment.dispatched_on or shipment.prepared_on,
                stage="delivery",
                label="Dispatched" if shipment.dispatched_on else "Shipment prepared",
                record="shipment",
                record_id=shipment.id,
                number=shipment.number,
                party=to,
                state=_words(shipment.state),
            )
            if shipment.delivered_on is not None:
                yield Entry(
                    on=shipment.delivered_on,
                    stage="delivery",
                    label="Delivered",
                    record="shipment",
                    record_id=shipment.id,
                    number=shipment.number,
                    party=to,
                )
            for problem in shipment.exceptions:
                yield Entry(
                    on=problem.occurred_on,
                    stage="delivery",
                    label=f"{_words(problem.kind)}: {problem.reason}",
                    record="shipment",
                    record_id=shipment.id,
                    number=shipment.number,
                    party=to,
                )

    def _paying(self, order: SalesOrder) -> Iterable[Entry]:
        customer = self._party(order.customer_fk)
        for deposit in self._all(CustomerDeposit, CustomerDeposit.sales_order_fk == order.id):
            yield Entry(
                on=deposit.received_on,
                stage="payment",
                label="Payment received",
                record="customer_deposit",
                record_id=deposit.id,
                number=deposit.number,
                party=customer,
                amount=money(deposit.amount - deposit.refunded),
            )
        invoices = self._all(SalesInvoice, SalesInvoice.sales_order_fk == order.id)
        for invoice in invoices:
            yield Entry(
                on=invoice.issued_on,
                stage="payment",
                label="Amount due",
                record="sales_invoice",
                record_id=invoice.id,
                number=invoice.number,
                party=customer,
                amount=invoice.total,
                currency=invoice.currency_code,
                state=InvoiceState(invoice.state).label,
            )
        known = [invoice.id for invoice in invoices]
        for note in self._all(CustomerCreditNote, CustomerCreditNote.invoice_fk.in_(known)):
            yield Entry(
                on=note.issued_on,
                stage="payment",
                label="Credit note",
                record="customer_credit_note",
                record_id=note.id,
                number=note.number,
                party=customer,
                amount=note.total,
            )
        received: dict[uuid.UUID, Decimal] = {}
        for share in self._all(ReceiptAllocation, ReceiptAllocation.invoice_fk.in_(known)):
            received[share.receipt_fk] = received.get(share.receipt_fk, ZERO) + share.amount
        for receipt in self._all(CustomerReceipt, CustomerReceipt.id.in_(received)):
            yield Entry(
                on=receipt.received_on,
                stage="payment",
                label="Payment received",
                record="customer_receipt",
                record_id=receipt.id,
                number=receipt.number,
                party=customer,
                amount=received[receipt.id],
            )

    # -- papers -----------------------------------------------------------------------------

    def _attach_papers(
        self, business_id: uuid.UUID, entries: list[Entry], costs: Sequence[Expense]
    ) -> None:
        """Put each document issued and file attached on the entry it belongs to."""
        homes: dict[uuid.UUID, Entry] = {}
        for entry in entries:
            homes.setdefault(entry.record_id, entry)
        documents = self._db.execute(
            select(IssuedDocument.id, IssuedDocument.source_id, IssuedDocument.number, DocumentType)
            .join(DocumentType, DocumentType.id == IssuedDocument.type_fk)
            .where(
                IssuedDocument.business_id == business_id,
                IssuedDocument.source_id.in_(homes),
                IssuedDocument.cancelled_at.is_(None),
                IssuedDocument.replaced_at.is_(None),
                IssuedDocument.kind != DocumentKind.HONOUR_CERTIFICATE.value,
            )
            .order_by(IssuedDocument.issued_at)
        ).all()
        for document_id, source_id, number, made_as in documents:
            other = homes[source_id].record not in ("customer_receipt", "customer_deposit")
            name = made_as.name if other else "Payment receipt"
            homes[source_id].papers.append(
                Paper(id=document_id, label=f"{name} {number}", kind="document")
            )
        for cost in costs:
            if cost.certificate_fk is None:
                continue
            certificate = self._db.get(IssuedDocument, cost.certificate_fk)
            if certificate is not None and certificate.cancelled_at is None:
                homes[cost.id].papers.append(
                    Paper(
                        id=certificate.id,
                        label=f"Certificate of Honour {certificate.number}",
                        kind="document",
                    )
                )
        evidence = {
            row.evidence_attachment_fk: homes[row.id]
            for model in (CustomerAcceptance, SupplierInvoice, SupplierPayment, Expense)
            for row in self._all(model, model.id.in_(homes))
            if row.evidence_attachment_fk
        }
        for kept in self._all(
            Attachment,
            Attachment.business_id == business_id,
            or_(Attachment.owner_id.in_(homes), Attachment.id.in_(evidence)),
        ):
            home = evidence.get(kept.id) or homes.get(kept.owner_id)
            if home is not None:
                home.papers.append(Paper(id=kept.id, label=kept.original_filename, kind="file"))

    # -- reading ----------------------------------------------------------------------------

    def _all(self, model: Any, *conditions: Any) -> list[Any]:
        return list(self._db.scalars(select(model).where(*conditions)))

    def _party(self, party_id: uuid.UUID | None) -> str | None:
        party = self._db.get(Party, party_id) if party_id else None
        return party.name if party else None


_STAGES = ("quote", "supply", "delivery", "cost", "payment")


def _words(state: Any) -> str:
    label = getattr(state, "label", None)
    return label if isinstance(label, str) else str(state).replace("_", " ").capitalize()


def _business_of(actor: AnyActor) -> uuid.UUID:
    if actor.business_id is None:
        raise ConflictError("The business has not been provisioned.")
    return actor.business_id
