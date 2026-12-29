"""Sales orders: acceptance, conversion from the quotation, position and cost variance.

PRD §6.8, AC-07. The order is converted from the quotation without anybody typing it
again, which is both the convenience the requirement asks for and the control: the
figures on the order are the figures that were offered, because they were copied.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor
from nickland.application.services.inventory import InventoryService, open_quantity
from nickland.application.services.organisation import OrganisationService
from nickland.application.services.quotations import QuotationService
from nickland.application.services.receivables import withholding_due
from nickland.application.services.stock import holds_stock, ships
from nickland.domain.errors import ConflictError, NotFoundError, ValidationError
from nickland.domain.finance import InvoiceState
from nickland.domain.inventory import MovementType, ReservationState
from nickland.domain.money import ZERO, divide, money, present, rounding_allowance
from nickland.domain.orders import (
    AcceptanceMethod,
    CostVariance,
    LinePosition,
    SalesOrderLineState,
    SalesOrderState,
    SourceKind,
    order_state,
)
from nickland.domain.pricing import QuotationState
from nickland.persistence.base import as_dict
from nickland.persistence.catalogue_models import Product
from nickland.persistence.finance_models import CustomerDeposit, SalesInvoice
from nickland.persistence.inventory_models import StockReservation
from nickland.persistence.models import Business
from nickland.persistence.order_models import (
    CustomerAcceptance,
    PurchaseOrder,
    PurchaseOrderLine,
    SalesOrder,
    SalesOrderLine,
)
from nickland.persistence.pricing_models import Quotation, QuotationLine
from nickland.platform.clock import Clock, SystemClock, business_date


@dataclass(frozen=True, slots=True)
class AcceptanceDraft:
    """The customer's confirmation, as it arrived."""

    method: AcceptanceMethod | str = AcceptanceMethod.PURCHASE_ORDER
    reference: str | None = None
    accepted_on: date | None = None
    evidence_attachment_id: uuid.UUID | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class OrderLineAmendment:
    """One line of an order as edited. ``line_id`` names the line it amends."""

    description: str
    quantity: Decimal
    unit_price: Decimal
    line_id: uuid.UUID | None = None
    product_id: uuid.UUID | None = None
    specification: str | None = None
    unit_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class OrderAmendment:
    lines: list[OrderLineAmendment]
    customer_reference: str | None = None
    required_by: date | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class Settlement:
    """What the customer has paid towards an order, and what is left."""

    paid: Decimal
    """Deposits taken against it, or once it is invoiced, what its invoices have had."""
    balance: Decimal
    """The order's total less what has been paid, never below nothing."""
    owed: Decimal
    """Outstanding on the order's invoices."""
    withholding: Decimal = ZERO
    """Of what remains, what the customer is expected to withhold rather than pay."""


@dataclass(frozen=True, slots=True)
class LineVariance:
    """Expected against actual procurement cost on one order line."""

    line_id: uuid.UUID
    position: int
    description: str
    quantity: Decimal
    expected_unit_cost: Decimal
    actual_unit_cost: Decimal | None
    per_unit: Decimal | None
    total: Decimal | None


@dataclass(frozen=True, slots=True)
class OrderVariance:
    """The cost variance report for one order. The fourth exit criterion."""

    order_id: uuid.UUID
    number: str
    lines: list[LineVariance]
    expected_total: Decimal
    actual_total: Decimal | None
    variance_total: Decimal | None
    lines_known: int


class SalesOrderService:
    """Acceptance, conversion, the fulfilment position, substitution and variance."""

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._audit = AuditRecorder(session, self._clock)
        self._quotations = QuotationService(session, clock=self._clock)

    # -- acceptance -------------------------------------------------------------------

    def record_acceptance(
        self, actor: AnyActor, quotation_id: uuid.UUID, draft: AcceptanceDraft
    ) -> CustomerAcceptance:
        """Keep the customer's confirmation against the quotation, and mark it accepted.

        A verbal acceptance is admitted and recorded as such, because the alternative
        is a clerk inventing a purchase order number. It is still evidence of a kind: who
        took the call, when, and what was said.
        """
        actor.require("sales_order.manage")
        quotation = self._quotations.require(actor, quotation_id)
        method = AcceptanceMethod(str(draft.method))
        reference = (draft.reference or "").strip() or None
        if (
            method is not AcceptanceMethod.VERBAL
            and not reference
            and not draft.evidence_attachment_id
        ):
            raise ValidationError(
                "An acceptance by purchase order, signed quotation or email carries the "
                "customer's reference or the document itself. Record it as verbal if "
                "neither exists.",
                field="reference",
            )
        if method is AcceptanceMethod.VERBAL and not (draft.notes or "").strip():
            raise ValidationError(
                "A verbal acceptance records who confirmed it and what was said.",
                field="notes",
            )
        if quotation.state == QuotationState.ISSUED.value:
            self._quotations.decide(
                actor, quotation_id, state=QuotationState.ACCEPTED, on=draft.accepted_on
            )
        elif quotation.state != QuotationState.ACCEPTED.value:
            raise ConflictError(
                f"Quotation {quotation.number} is {quotation.state.replace('_', ' ')}; only "
                "an issued quotation can be accepted.",
                state=quotation.state,
            )

        acceptance = CustomerAcceptance(
            business_id=quotation.business_id,
            quotation_fk=quotation.id,
            method=method.value,
            reference=reference,
            accepted_on=draft.accepted_on or self._today(actor),
            evidence_attachment_fk=draft.evidence_attachment_id,
            notes=(draft.notes or "").strip() or None,
            recorded_by_id=actor.user_id,
        )
        self._db.add(acceptance)
        self._db.flush()
        self._audit.record(
            actor,
            "quotation_acceptance_recorded",
            entity_type="quotation",
            entity_id=quotation.id,
            entity_label=quotation.number,
            after={
                "method": method.value,
                "reference": reference,
                "evidence": str(draft.evidence_attachment_id)
                if draft.evidence_attachment_id
                else None,
            },
        )
        return acceptance

    def acceptances(self, actor: AnyActor, quotation_id: uuid.UUID) -> list[CustomerAcceptance]:
        actor.require("sales_order.view")
        return list(
            self._db.scalars(
                select(CustomerAcceptance)
                .where(
                    CustomerAcceptance.business_id == _business_of(actor),
                    CustomerAcceptance.quotation_fk == quotation_id,
                )
                .order_by(CustomerAcceptance.accepted_on)
            ).all()
        )

    # -- conversion -------------------------------------------------------------------

    def convert(
        self,
        actor: AnyActor,
        quotation_id: uuid.UUID,
        *,
        required_by: date | None = None,
        notes: str | None = None,
    ) -> SalesOrder:
        """The accepted quotation as an order, every figure carried across.

        Refused without an acceptance on record: an order with no evidence that the
        customer agreed to it is a quotation somebody promoted, and the evidence is the
        point of AC-07.
        """
        actor.require("sales_order.manage")
        quotation = self._quotations.require(actor, quotation_id)
        if quotation.state != QuotationState.ACCEPTED.value:
            raise ConflictError(
                f"Quotation {quotation.number} has not been accepted. Record the "
                "customer's acceptance first.",
                state=quotation.state,
            )
        acceptance = self._db.scalar(
            select(CustomerAcceptance)
            .where(CustomerAcceptance.quotation_fk == quotation.id)
            .order_by(CustomerAcceptance.accepted_on.desc())
        )
        if acceptance is None:
            raise ConflictError(
                "No acceptance is on record for this quotation. Record the customer's "
                "purchase order or confirmation before converting it."
            )
        existing = self._db.scalar(
            select(SalesOrder).where(
                SalesOrder.quotation_fk == quotation.id,
                SalesOrder.state != SalesOrderState.CANCELLED.value,
            )
        )
        if existing is not None:
            raise ConflictError(
                f"Quotation {quotation.number} has already been converted to order "
                f"{existing.number}.",
                order_id=str(existing.id),
            )

        number = OrganisationService(self._db, clock=self._clock).allocate_number(
            actor, "sales_order", branch_id=actor.branch_id
        )
        order = SalesOrder(
            business_id=quotation.business_id,
            branch_id=actor.branch_id,
            number=number.number,
            quotation_fk=quotation.id,
            acceptance_fk=acceptance.id,
            customer_fk=quotation.customer_fk,
            customer_reference=acceptance.reference or quotation.customer_reference,
            state=SalesOrderState.OPEN.value,
            ordered_on=acceptance.accepted_on,
            required_by=required_by,
            currency_code=quotation.currency_code,
            precision=quotation.precision,
            payment_plan=quotation.payment_plan,
            net_total=money(quotation.net_total),
            tax_total=money(quotation.tax_total),
            total_payable=money(quotation.total_payable),
            tax_exclusions=quotation.tax_exclusions,
            expected_cost_total=money(quotation.landed_cost_total),
            notes=(notes or "").strip() or quotation.notes,
            converted_by_id=actor.user_id,
        )
        for line in quotation.lines:
            order.lines.append(self._line_from(line))
        self._db.add(order)
        self._db.flush()
        order.withholding_expected = self._expected_withholding(actor, order)
        self._reserve_stock_part(actor, quotation, order)
        self.refresh_position(order)
        self._audit.record(
            actor,
            "sales_order_converted",
            entity_type="sales_order",
            entity_id=order.id,
            entity_label=order.number,
            after={
                "quotation": quotation.number,
                "lines": len(order.lines),
                "total_payable": str(order.total_payable),
            },
        )
        return order

    def _line_from(self, line: QuotationLine) -> SalesOrderLine:
        # The part of a line sourced from stock is reserved as the order is converted,
        # and counts as procured and received only once it is held. A line split between
        # stock and a supplier carries its supplier part forward to procurement.
        from_stock = money(
            sum(
                (
                    source.quantity
                    for source in line.sources
                    if source.kind == SourceKind.STOCK.value
                ),
                ZERO,
            )
        )
        from_stock = min(from_stock, line.quantity)
        source_kind = SourceKind.STOCK if from_stock >= line.quantity else SourceKind.SUPPLIER
        expected_unit_cost = (
            divide(line.landed_cost, line.quantity) if line.quantity > ZERO else ZERO
        )
        return SalesOrderLine(
            business_id=line.business_id,
            position=line.position,
            quotation_line_fk=line.id,
            product_fk=line.product_fk,
            description=line.description,
            specification=line.specification,
            unit_fk=line.unit_fk,
            source_kind=source_kind.value,
            quantity_ordered=line.quantity,
            quantity_procured=ZERO,
            quantity_received=ZERO,
            unit_price=line.unit_net_price,
            line_total=money(line.net_price),
            tax_amount=money(line.tax_amount),
            expected_unit_cost=expected_unit_cost,
        )

    def _reserve_stock_part(self, actor: AnyActor, quotation: Quotation, order: SalesOrder) -> None:
        """Hold what the quotation said would come from stock, as far as stock allows.

        What cannot be held now stays unprocured, so the order shows it as still to be
        found rather than claiming stock that is not on the shelf.
        """
        inventory = InventoryService(self._db, clock=self._clock)
        wanted: list[tuple[SalesOrderLine, Product, Decimal]] = []
        for quoted, line in zip(quotation.lines, order.lines, strict=True):
            from_stock = money(
                sum(
                    (
                        source.quantity
                        for source in quoted.sources
                        if source.kind == SourceKind.STOCK.value
                    ),
                    ZERO,
                )
            )
            from_stock = min(from_stock, line.quantity_ordered)
            product = self._db.get(Product, line.product_fk) if line.product_fk else None
            if from_stock > ZERO and product is not None and holds_stock(product):
                wanted.append((line, product, from_stock))
        if not wanted:
            return
        warehouse = inventory.default_warehouse(order.business_id, order.branch_id)
        today = self._today(actor)
        operation = inventory.engine.begin(
            actor,
            MovementType.RESERVATION,
            occurred_on=today,
            source_type="sales_order",
            source_id=order.id,
            reference=order.number,
        )
        for line, product, quantity in wanted:
            free = inventory.engine.available(order.business_id, product.id, warehouse.id, today)
            held = min(free, quantity)
            if held <= ZERO:
                continue
            inventory.reserve_for_line(operation, product, warehouse.id, line, held)
            line.quantity_procured = line.quantity_procured + held
            line.quantity_received = line.quantity_received + held
        operation.finish(f"Stock reserved for {order.number}")

    # -- reading ----------------------------------------------------------------------

    def require(self, actor: AnyActor, order_id: uuid.UUID) -> SalesOrder:
        actor.require("sales_order.view")
        order = self._db.get(SalesOrder, order_id)
        if order is None or order.business_id != _business_of(actor):
            raise NotFoundError("Sales order not found.")
        return order

    def orders(
        self,
        actor: AnyActor,
        *,
        state: str | None = None,
        customer_id: uuid.UUID | None = None,
        limit: int = 50,
    ) -> list[SalesOrder]:
        actor.require("sales_order.view")
        query = select(SalesOrder).where(SalesOrder.business_id == _business_of(actor))
        if state:
            query = query.where(SalesOrder.state == state)
        if customer_id:
            query = query.where(SalesOrder.customer_fk == customer_id)
        return list(
            self._db.scalars(
                query.order_by(SalesOrder.ordered_on.desc(), SalesOrder.number.desc()).limit(
                    max(min(limit, 200), 1)
                )
            ).all()
        )

    def purchase_orders_for(self, actor: AnyActor, order_id: uuid.UUID) -> list[PurchaseOrder]:
        """Every purchase order serving this order. Several may, per PRD §6.8."""
        order = self.require(actor, order_id)
        return list(
            self._db.scalars(
                select(PurchaseOrder)
                .where(PurchaseOrder.sales_order_fk == order.id)
                .order_by(PurchaseOrder.ordered_on, PurchaseOrder.created_at)
            ).all()
        )

    def quotation_of(self, order: SalesOrder) -> Quotation | None:
        """The quotation the order was converted from, for the order to name it."""
        return self._db.get(Quotation, order.quotation_fk)

    def settlement(self, order: SalesOrder) -> Settlement:
        """The customer's payments towards the order, from deposits to settled invoices.

        Before an invoice, the deposits are the payment. Once invoiced, a deposit applied
        is part of what the invoice has had, so only the part still held is added.
        """
        invoices = list(
            self._db.scalars(select(SalesInvoice).where(SalesInvoice.sales_order_fk == order.id))
        )
        deposits = list(
            self._db.scalars(
                select(CustomerDeposit).where(CustomerDeposit.sales_order_fk == order.id)
            )
        )
        if invoices:
            paid = sum((item.total - item.outstanding for item in invoices), ZERO) + sum(
                (item.held for item in deposits), ZERO
            )
        else:
            paid = sum((item.amount - item.refunded for item in deposits), ZERO)
        owed = sum((max(item.outstanding, ZERO) for item in invoices), ZERO)
        if invoices:
            withholding = sum(
                (withholding_due(self._db, item) for item in invoices),
                ZERO,
            )
        else:
            # Before an invoice, deposits are cash alone: the customer will still deduct
            # its withholding, recognised once the invoice is issued.
            withholding = min(
                order.withholding_expected,
                max(order.total_payable - order.never_billed[1] - paid, ZERO),
            )
        payable = order.total_payable - order.never_billed[1]
        balance = max(payable - paid, ZERO)
        if (
            invoices
            and all(
                line.quantity_invoiced >= line.quantity_ordered - line.quantity_cancelled
                for line in order.lines
            )
            and abs(balance - owed) <= rounding_allowance(len(order.lines), 2)
        ):
            # All of it billed: what is owed is what the bills say, not a stray pesewa.
            balance = owed
        return Settlement(
            paid=money(paid),
            balance=money(balance),
            owed=money(owed),
            withholding=money(withholding),
        )

    def payment_due(self, order: SalesOrder) -> date | None:
        """The earliest date something the order owes falls due, else the date agreed."""
        return (
            self._db.scalar(
                select(func.min(SalesInvoice.due_on)).where(
                    SalesInvoice.sales_order_fk == order.id,
                    SalesInvoice.state.in_(
                        (InvoiceState.OPEN.value, InvoiceState.PART_SETTLED.value)
                    ),
                )
            )
            or order.payment_due_on
        )

    def stage(self, order: SalesOrder) -> str:
        """Where the order stands, from sourcing through to its last payment.

        It is completed once every line is delivered, invoiced and paid; an order billed
        in advance stays open until its goods arrive. Goods are shipped, whether stocked
        or bought in for the order; a service is not, so it counts as delivered once
        received.
        """
        if order.state == SalesOrderState.CANCELLED.value:
            return "cancelled"
        live = [line for line in order.lines if line.quantity_ordered - line.quantity_cancelled > 0]
        if not live:
            return "cancelled"

        def wanted(line: SalesOrderLine) -> Decimal:
            return line.quantity_ordered - line.quantity_cancelled

        def travels(line: SalesOrderLine) -> bool:
            product = self._db.get(Product, line.product_fk) if line.product_fk else None
            return ships(product)

        positions = dict(zip((line.id for line in order.lines), self.position(order), strict=True))
        shipped = [line for line in live if travels(line)]
        delivered = all(line.quantity_delivered >= wanted(line) for line in shipped) and all(
            positions[line.id].outstanding <= ZERO for line in live if line not in shipped
        )
        if delivered and all(line.quantity_invoiced >= wanted(line) for line in live):
            outstanding = sum(
                (
                    invoice.outstanding
                    for invoice in self._db.scalars(
                        select(SalesInvoice).where(SalesInvoice.sales_order_fk == order.id)
                    )
                    if invoice.state != InvoiceState.WRITTEN_OFF.value
                ),
                ZERO,
            )
            return "completed" if outstanding <= 0 else "awaiting_payment"
        if delivered:
            return "to_invoice"
        if any(line.quantity_dispatched > line.quantity_delivered for line in shipped):
            return "in_transit"
        if all(positions[line.id].outstanding <= ZERO for line in live):
            return "ready_to_ship"
        if any(line.quantity_procured > line.quantity_received for line in live):
            return "awaiting_supplier"
        return "to_source"

    def position(self, order: SalesOrder) -> list[LinePosition]:
        """Where each line stands. Goods held from stock for a line, or sent out on it,
        need no buying, whichever purchase brought them in."""
        held = self._held_for(order)
        return [
            LinePosition(
                ordered=line.quantity_ordered,
                cancelled=line.quantity_cancelled,
                procured=line.quantity_procured,
                received=line.quantity_received,
                supplied=money(line.quantity_dispatched + held.get(line.id, ZERO)),
            )
            for line in order.lines
        ]

    def _held_for(self, order: SalesOrder) -> dict[uuid.UUID, Decimal]:
        """Stock reserved for each line that is not already covered without it."""
        short = [
            line.id
            for line in order.lines
            if max(line.quantity_received, line.quantity_dispatched)
            < line.quantity_ordered - line.quantity_cancelled
        ]
        if not short:
            return {}
        held: dict[uuid.UUID, Decimal] = {}
        for reservation in self._db.scalars(
            select(StockReservation).where(
                StockReservation.sales_order_line_fk.in_(short),
                StockReservation.state == ReservationState.ACTIVE.value,
            )
        ):
            assert reservation.sales_order_line_fk is not None
            held[reservation.sales_order_line_fk] = held.get(
                reservation.sales_order_line_fk, ZERO
            ) + open_quantity(reservation)
        return held

    # -- changes ----------------------------------------------------------------------

    def cancel_line_quantity(
        self,
        actor: AnyActor,
        order_id: uuid.UUID,
        line_id: uuid.UUID,
        *,
        quantity: Decimal,
        reason: str,
    ) -> SalesOrder:
        """Take part or all of a line off the order, never below what has arrived."""
        actor.require("sales_order.manage")
        order = self.require(actor, order_id)
        line = self._line_of(order, line_id)
        if quantity <= ZERO:
            raise ValidationError("The cancelled quantity is above zero.", field="quantity")
        if not reason.strip():
            raise ValidationError("A cancellation records why.", field="reason")
        remaining = (
            line.quantity_ordered
            - line.quantity_cancelled
            - max(line.quantity_received, line.quantity_dispatched)
        )
        if quantity > remaining:
            raise ConflictError(
                f"Only {remaining} of line {line.position} is still outstanding; what has "
                "been received or sent out cannot be cancelled.",
                outstanding=str(remaining),
            )
        before = as_dict(line)
        line.quantity_cancelled = line.quantity_cancelled + quantity
        self.refresh_position(order)
        self._audit.record(
            actor,
            "sales_order_line_cancelled",
            entity_type="sales_order",
            entity_id=order.id,
            entity_label=f"{order.number} line {line.position}",
            reason=reason,
            before=before,
            after=as_dict(line),
        )
        return order

    def amend(self, actor: AnyActor, order_id: uuid.UUID, draft: OrderAmendment) -> SalesOrder:
        """Edit an order in place, under its own number.

        A line cannot be cut below what was procured, received, dispatched or invoiced
        against it, and a line with any of those keeps its product. Invoices already
        raised keep their figures; what is billed from now on is billed at the prices
        here. The order's totals move by what the edit changed, so anything the
        quotation carried beyond its lines is kept.
        """
        from nickland.application.services.tax_postings import SaleLine, tax_sale

        actor.require("sales_order.manage")
        order = self.require(actor, order_id)
        if order.state == SalesOrderState.CANCELLED.value:
            raise ConflictError(f"Order {order.number} is cancelled.")
        if not draft.lines:
            raise ValidationError("An order carries at least one line.", field="lines")
        before = self._amendable(order)
        order.customer_reference = (draft.customer_reference or "").strip() or None
        order.required_by = draft.required_by
        order.notes = (draft.notes or "").strip() or None

        existing = {line.id: line for line in order.lines}
        kept = {item.line_id for item in draft.lines if item.line_id in existing}
        net_change = ZERO
        tax_change = ZERO
        cost_change = ZERO
        added: list[SalesOrderLine] = []
        for line_id, dropped in existing.items():
            if line_id in kept:
                continue
            if (
                max(
                    dropped.quantity_procured,
                    dropped.quantity_received,
                    dropped.quantity_dispatched,
                    dropped.quantity_invoiced,
                )
                > ZERO
            ):
                raise ConflictError(
                    f"{dropped.description}: it has been sourced, shipped or invoiced, so the "
                    "line stays. Cancel what is outstanding on it instead.",
                    field="lines",
                )
            net_change -= dropped.line_total
            tax_change -= dropped.tax_amount
            cost_change -= dropped.quantity_ordered * dropped.expected_unit_cost
            order.lines.remove(dropped)
        vacate_places(
            self._db, order.lines, [item.line_id for item in draft.lines], len(kept) < len(existing)
        )
        for position, item in enumerate(draft.lines, start=1):
            description = item.description.strip()
            if not description:
                raise ValidationError(
                    f"Line {position}: a description is required.", field="description"
                )
            if item.quantity <= ZERO:
                raise ValidationError(
                    f"Line {position}: the quantity is above zero.", field="quantity"
                )
            if item.unit_price < ZERO:
                raise ValidationError(
                    f"Line {position}: the price is not negative.", field="unit_price"
                )
            if item.product_id is not None:
                product = self._db.get(Product, item.product_id)
                if product is None or product.business_id != order.business_id:
                    raise NotFoundError("Product not found.")
            line_total = present(item.unit_price * item.quantity, order.precision)
            found = existing.get(item.line_id) if item.line_id is not None else None
            if found is None:
                line = SalesOrderLine(
                    business_id=order.business_id,
                    position=position,
                    product_fk=item.product_id,
                    description=description,
                    specification=(item.specification or "").strip() or None,
                    unit_fk=item.unit_id,
                    source_kind="supplier",
                    quantity_ordered=item.quantity,
                    unit_price=item.unit_price,
                    line_total=money(line_total),
                    tax_amount=ZERO,
                    expected_unit_cost=ZERO,
                )
                order.lines.append(line)
                added.append(line)
                net_change += line.line_total
                continue
            line = found
            floor = max(
                line.quantity_procured,
                line.quantity_received,
                line.quantity_dispatched,
                line.quantity_invoiced,
            )
            if item.quantity - line.quantity_cancelled < floor:
                raise ConflictError(
                    f"Line {position}: {floor.normalize():f} has already been sourced, "
                    "shipped or invoiced, so the quantity cannot go below "
                    f"{(floor + line.quantity_cancelled).normalize():f}.",
                    field="quantity",
                )
            if item.product_id != line.product_fk and floor > ZERO:
                raise ConflictError(
                    f"Line {position}: it has been sourced, so its product stays. "
                    "Substitute the product instead.",
                    field="product_id",
                )
            had_basis = line.line_total > ZERO
            new_total = money(line_total)
            new_tax = (
                money(line.tax_amount * new_total / line.line_total)
                if line.line_total > ZERO
                else ZERO
            )
            net_change += new_total - line.line_total
            tax_change += new_tax - line.tax_amount
            cost_change += (item.quantity - line.quantity_ordered) * line.expected_unit_cost
            line.position = position
            line.product_fk = item.product_id
            line.description = description
            line.specification = (item.specification or "").strip() or None
            line.unit_fk = item.unit_id
            line.quantity_ordered = item.quantity
            line.unit_price = item.unit_price
            line.line_total = new_total
            line.tax_amount = new_tax
            if not had_basis and line.line_total > ZERO:
                added.append(line)
        self._db.flush()

        # Lines with no tax to scale from are taxed as the invoice will tax them.
        priced = [line for line in added if line.line_total > ZERO]
        if priced:
            taxes = tax_sale(
                self._db,
                self._clock,
                order.business_id,
                [
                    SaleLine(str(line.id), line.line_total, line.quantity_ordered, line.product_fk)
                    for line in priced
                ],
                customer_id=order.customer_fk,
                transaction_kind="sales_invoice",
                on=self._today(actor),
                currency_code=order.currency_code,
                precision=order.precision,
                excluded_rules=order.tax_exclusions,
            )
            for line in priced:
                charged = taxes.get(str(line.id))
                line.tax_amount = money(charged.total) if charged else ZERO
                tax_change += line.tax_amount
        order.net_total = money(order.net_total + net_change)
        order.tax_total = money(order.tax_total + tax_change)
        order.total_payable = money(order.total_payable + net_change + tax_change)
        order.withholding_expected = self._expected_withholding(actor, order)
        order.expected_cost_total = money(order.expected_cost_total + cost_change)
        self.refresh_position(order)
        self._audit.record(
            actor,
            "sales_order_amended",
            entity_type="sales_order",
            entity_id=order.id,
            entity_label=order.number,
            before=before,
            after=self._amendable(order),
        )
        return order

    def _expected_withholding(self, actor: AnyActor, order: SalesOrder) -> Decimal:
        """What the customer will deduct when paying the order, whether its quotation
        priced the withholding in or had it switched off."""
        from nickland.application.services.tax_postings import SaleLine, tax_sale

        lines = [
            SaleLine(str(line.id), line.line_total, line.quantity_ordered, line.product_fk)
            for line in order.lines
            if line.line_total > ZERO
        ]
        if not lines:
            return ZERO
        business = self._db.get(Business, order.business_id)
        # Kept to the currency line by line, as the invoice will keep it.
        taxes = tax_sale(
            self._db,
            self._clock,
            order.business_id,
            lines,
            customer_id=order.customer_fk,
            transaction_kind="sales_invoice",
            on=self._today(actor),
            currency_code=order.currency_code,
            precision=business.currency_precision if business else 2,
            excluded_rules=order.tax_exclusions,
        )
        return money(sum((item.deducted for item in taxes.values()), ZERO))

    def _amendable(self, order: SalesOrder) -> dict[str, Any]:
        return {
            "customer_reference": order.customer_reference,
            "required_by": str(order.required_by) if order.required_by else None,
            "total_payable": str(order.total_payable),
            "lines": [
                f"{line.description}: {line.quantity_ordered.normalize():f} @ "
                f"{line.unit_price.normalize():f}"
                for line in order.lines
            ],
        }

    def cancel(self, actor: AnyActor, order_id: uuid.UUID, *, reason: str) -> SalesOrder:
        """Cancel what is outstanding on every line."""
        actor.require("sales_order.manage")
        order = self.require(actor, order_id)
        if not reason.strip():
            raise ValidationError("A cancellation records why.", field="reason")
        if any(
            max(line.quantity_received, line.quantity_dispatched) > ZERO for line in order.lines
        ):
            raise ConflictError(
                f"Order {order.number} has goods received or sent out, so it cannot be cancelled. "
                "Cancel the outstanding quantity line by line.",
            )
        for line in order.lines:
            line.quantity_cancelled = line.quantity_ordered
        order.cancelled_at = self._clock.now()
        order.cancellation_reason = reason.strip()
        self.refresh_position(order)
        self._audit.record(
            actor,
            "sales_order_cancelled",
            entity_type="sales_order",
            entity_id=order.id,
            entity_label=order.number,
            reason=reason,
        )
        return order

    def substitute(
        self,
        actor: AnyActor,
        order_id: uuid.UUID,
        line_id: uuid.UUID,
        *,
        product_id: uuid.UUID,
        reason: str,
    ) -> SalesOrder:
        """Replace the product on a line with an approved alternative. PRD §6.8.

        The original product is kept on the line, so the order still says what the
        customer asked for and the substitution is visible beside it.
        """
        actor.require("sales_order.manage")
        order = self.require(actor, order_id)
        line = self._line_of(order, line_id)
        if not reason.strip():
            raise ValidationError("A substitution records why.", field="reason")
        if line.quantity_received > ZERO:
            raise ConflictError(
                f"Line {line.position} has received goods; what arrived cannot be "
                "substituted after the fact."
            )
        product = self._db.get(Product, product_id)
        if product is None or product.business_id != order.business_id:
            raise NotFoundError("Product not found.")
        if product.id == line.product_fk:
            raise ValidationError("That is already the product on the line.", field="product_id")
        before = as_dict(line)
        line.substituted_from_product_fk = line.substituted_from_product_fk or line.product_fk
        line.product_fk = product.id
        line.description = product.name
        line.substitution_reason = reason.strip()
        line.substitution_approved_by_id = actor.user_id
        line.substitution_approved_at = self._clock.now()
        self._db.flush()
        self._audit.record(
            actor,
            "sales_order_line_substituted",
            entity_type="sales_order",
            entity_id=order.id,
            entity_label=f"{order.number} line {line.position}",
            reason=reason,
            before=before,
            after=as_dict(line),
        )
        return order

    # -- position maintenance, called by procurement ----------------------------------

    def record_procured(self, line: SalesOrderLine, quantity: Decimal) -> None:
        """A purchase order line was issued against this line."""
        line.quantity_procured = line.quantity_procured + quantity
        self.refresh_position(line.order)

    def record_received(self, line: SalesOrderLine, quantity: Decimal) -> None:
        """Goods for this line arrived and were accepted."""
        line.quantity_received = line.quantity_received + quantity
        self.refresh_position(line.order)

    def record_actual_cost(self, line: SalesOrderLine, unit_cost: Decimal) -> None:
        """The supplier's invoice is posted, so the cost is now known."""
        line.actual_unit_cost = unit_cost

    def refresh_position(self, order: SalesOrder) -> None:
        """Work out again where each line, and so the order, stands."""
        positions = self.position(order)
        for line, position in zip(order.lines, positions, strict=True):
            line.state = position.state.value
        if order.cancelled_at is None or any(
            line.state != SalesOrderLineState.CANCELLED.value for line in order.lines
        ):
            order.state = order_state(positions).value
        else:
            order.state = SalesOrderState.CANCELLED.value
        self._db.flush()

    # -- cost variance ----------------------------------------------------------------

    def cost_variance(self, actor: AnyActor, order_id: uuid.UUID) -> OrderVariance:
        """Quoted landed cost against what procurement actually cost. PRD §6.8."""
        actor.require("costing.view")
        order = self.require(actor, order_id)
        lines: list[LineVariance] = []
        expected_total = ZERO
        actual_total = ZERO
        known = 0
        for line in order.lines:
            live = line.quantity_ordered - line.quantity_cancelled
            variance = CostVariance(
                expected_unit_cost=line.expected_unit_cost,
                actual_unit_cost=line.actual_unit_cost,
                quantity=live,
            )
            lines.append(
                LineVariance(
                    line_id=line.id,
                    position=line.position,
                    description=line.description,
                    quantity=live,
                    expected_unit_cost=line.expected_unit_cost,
                    actual_unit_cost=line.actual_unit_cost,
                    per_unit=variance.per_unit,
                    total=variance.total,
                )
            )
            expected_total = money(expected_total + line.expected_unit_cost * live)
            if line.actual_unit_cost is not None:
                known += 1
                actual_total = money(actual_total + line.actual_unit_cost * live)
        complete = known == len(order.lines) and bool(order.lines)
        # Presented at the money precision the report is read at. Each line's unit cost
        # is a quotient held at working precision, and multiplying it back leaves a
        # residue in the sixth place that is arithmetic, not information.
        return OrderVariance(
            order_id=order.id,
            number=order.number,
            lines=[
                LineVariance(
                    line_id=line.line_id,
                    position=line.position,
                    description=line.description,
                    quantity=line.quantity,
                    expected_unit_cost=present(line.expected_unit_cost, 2),
                    actual_unit_cost=(
                        present(line.actual_unit_cost, 2)
                        if line.actual_unit_cost is not None
                        else None
                    ),
                    per_unit=present(line.per_unit, 2) if line.per_unit is not None else None,
                    total=present(line.total, 2) if line.total is not None else None,
                )
                for line in lines
            ],
            expected_total=present(expected_total, 2),
            actual_total=present(actual_total, 2) if complete else None,
            variance_total=present(money(actual_total - expected_total), 2) if complete else None,
            lines_known=known,
        )

    # -- helpers ----------------------------------------------------------------------

    def _line_of(self, order: SalesOrder, line_id: uuid.UUID) -> SalesOrderLine:
        for line in order.lines:
            if line.id == line_id:
                return line
        raise NotFoundError("Order line not found.")

    def _today(self, actor: AnyActor) -> date:
        business = self._db.get(Business, actor.business_id)
        timezone = business.timezone if business is not None else "UTC"
        return business_date(self._clock.now(), timezone)


def summary_of(order: SalesOrder, purchase_orders: list[PurchaseOrder]) -> dict[str, Any]:
    """The figures a list screen shows, computed once here."""
    ordered = sum((line.quantity_ordered - line.quantity_cancelled for line in order.lines), ZERO)
    received = sum((line.quantity_received for line in order.lines), ZERO)
    return {
        "units_ordered": ordered,
        "units_received": received,
        "purchase_orders": len(purchase_orders),
        "purchase_order_numbers": [item.number for item in purchase_orders if item.number],
    }


def vacate_places(
    db: DbSession,
    lines: Sequence[SalesOrderLine] | Sequence[PurchaseOrderLine],
    wanted: Sequence[uuid.UUID | None],
    dropped: bool,
) -> None:
    """Before an edit gives out the lines' places again, clear those that change hands: two
    lines may not hold one place, even on the way."""
    places = {line_id: place for place, line_id in enumerate(wanted, start=1)}
    if not dropped and all(line.position == places.get(line.id) for line in lines):
        return
    clear = len(wanted) + max((line.position for line in lines), default=0)
    for line in lines:
        line.position += clear
    db.flush()


def _business_of(actor: AnyActor) -> uuid.UUID:
    if actor.business_id is None:
        raise ConflictError("The business has not been provisioned.")
    return actor.business_id
