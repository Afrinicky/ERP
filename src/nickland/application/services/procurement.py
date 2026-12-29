"""Purchase orders and goods receipts. PRD §6.8.

A purchase order is raised against the lines of a sales order, from the supplier the
quotation chose, or for the shelf. Several may serve one customer order. A goods
receipt records what arrived and posts the inventory accrual; the supplier's invoice,
in supplier_billing, later replaces the accrual with the supplier's own figure.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor
from nickland.application.services.inventory import InventoryService
from nickland.application.services.orders import SalesOrderService, vacate_places
from nickland.application.services.organisation import OrganisationService
from nickland.application.services.stock import holds_stock
from nickland.domain.errors import ConflictError, NotFoundError, ValidationError
from nickland.domain.inventory import COST_OF_GOODS_SOLD, MovementType, StockState
from nickland.domain.ledger import JournalSource
from nickland.domain.money import ZERO, money, multiply
from nickland.domain.orders import (
    GOODS_RECEIVED_NOT_INVOICED,
    RECEIVABLE_STATES,
    GoodsReceiptState,
    PurchaseOrderState,
    SourceKind,
    assert_purchase_order_transition,
    purchase_order_state_after_receipt,
)
from nickland.persistence.base import as_dict
from nickland.persistence.catalogue_models import Product
from nickland.persistence.models import Business, Party, Warehouse
from nickland.persistence.order_models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    SalesOrder,
    SalesOrderLine,
)
from nickland.persistence.pricing_models import (
    QuotationLine,
    QuotationLineSource,
    SupplierQuotationLine,
)
from nickland.platform.clock import Clock, SystemClock, business_date


@dataclass(slots=True)
class PurchaseLineDraft:
    """One line to buy, typed or taken from a sales order line."""

    description: str
    quantity: Decimal
    unit_cost: Decimal
    product_id: uuid.UUID | None = None
    sales_order_line_id: uuid.UUID | None = None
    supplier_quotation_line_id: uuid.UUID | None = None
    discount_rate: Decimal = ZERO
    unit_id: uuid.UUID | None = None
    expected_on: date | None = None
    notes: str | None = None
    line_id: uuid.UUID | None = None
    """The order line this amends, when amending; left out for a line added."""


@dataclass(slots=True)
class PurchaseOrderDraft:
    supplier_id: uuid.UUID
    lines: list[PurchaseLineDraft] = field(default_factory=list)
    sales_order_id: uuid.UUID | None = None
    supplier_quotation_id: uuid.UUID | None = None
    warehouse_id: uuid.UUID | None = None
    purpose: str = "order"
    currency_code: str | None = None
    exchange_rate: Decimal = Decimal("1")
    expected_on: date | None = None
    supplier_reference: str | None = None
    notes: str | None = None


@dataclass(slots=True)
class ReceiptLineDraft:
    purchase_order_line_id: uuid.UUID
    quantity_received: Decimal
    quantity_rejected: Decimal = ZERO
    rejection_reason: str | None = None
    batch: str | None = None
    expiry: date | None = None
    serials: str | None = None
    manufacturer: str | None = None


@dataclass(slots=True)
class ReceiptDraft:
    purchase_order_id: uuid.UUID
    lines: list[ReceiptLineDraft] = field(default_factory=list)
    received_on: date | None = None
    warehouse_id: uuid.UUID | None = None
    delivery_reference: str | None = None
    inspection_pending: bool = False
    notes: str | None = None


class ProcurementService:
    """Purchase orders and goods receipts."""

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._audit = AuditRecorder(session, self._clock)
        self._orders = SalesOrderService(session, clock=self._clock)

    # -- raising ----------------------------------------------------------------------

    def suggest_from_order(
        self, actor: AnyActor, order_id: uuid.UUID
    ) -> dict[uuid.UUID, PurchaseOrderDraft]:
        """A draft per supplier, from the sources the quotation chose, for what is not
        yet procured. The buyer reviews and raises each; nothing is raised here."""
        actor.require("purchase_order.manage")
        order = self._orders.require(actor, order_id)
        drafts: dict[uuid.UUID, PurchaseOrderDraft] = {}
        for line, wanted in self._to_buy(order):
            for source, share in self._shares(line, wanted):
                supplier_id = source.supplier_fk
                if supplier_id is None or share <= ZERO:
                    continue
                draft = drafts.get(supplier_id)
                if draft is None:
                    draft = PurchaseOrderDraft(
                        supplier_id=supplier_id,
                        sales_order_id=order.id,
                        currency_code=source.currency_code,
                        exchange_rate=source.exchange_rate,
                        expected_on=order.required_by,
                    )
                    drafts[supplier_id] = draft
                draft.lines.append(
                    PurchaseLineDraft(
                        description=line.description,
                        quantity=share,
                        unit_cost=source.unit_cost,
                        product_id=line.product_fk,
                        sales_order_line_id=line.id,
                        supplier_quotation_line_id=source.supplier_quotation_line_fk,
                        unit_id=line.unit_fk,
                    )
                )
                if source.supplier_quotation_line_fk and draft.supplier_quotation_id is None:
                    offered = self._db.get(SupplierQuotationLine, source.supplier_quotation_line_fk)
                    if offered is not None:
                        draft.supplier_quotation_id = offered.supplier_quotation_fk
        return drafts

    def without_supplier(self, actor: AnyActor, order_id: uuid.UUID) -> list[PurchaseLineDraft]:
        """What is still to buy that no supplier was chosen for: quoted from a typed cost,
        or meant for stock that was not there. The buyer names the supplier."""
        actor.require("purchase_order.manage")
        order = self._orders.require(actor, order_id)
        found: list[PurchaseLineDraft] = []
        for line, wanted in self._to_buy(order):
            if self._supplier_sources(line):
                continue
            quoted = (
                self._db.get(QuotationLine, line.quotation_line_fk)
                if line.quotation_line_fk is not None
                else None
            )
            found.append(
                PurchaseLineDraft(
                    description=line.description,
                    quantity=wanted,
                    unit_cost=quoted.unit_cost if quoted is not None else line.expected_unit_cost,
                    product_id=line.product_fk,
                    sales_order_line_id=line.id,
                    unit_id=line.unit_fk,
                )
            )
        return found

    def _to_buy(self, order: SalesOrder) -> list[tuple[SalesOrderLine, Decimal]]:
        """Each line's quantity that is neither supplied, on order nor on a draft."""
        drafted: dict[uuid.UUID | None, Decimal] = defaultdict(lambda: ZERO)
        for item in self._placed(line.id for line in order.lines):
            if item.order.state in self.UNSENT_STATES:
                drafted[item.sales_order_line_fk] += item.quantity_ordered
        found = []
        for line, position in zip(order.lines, self._orders.position(order), strict=True):
            wanted = money(position.unprocured - drafted[line.id])
            if wanted > ZERO:
                found.append((line, wanted))
        return found

    def _placed(self, line_ids: Iterable[uuid.UUID]) -> list[PurchaseOrderLine]:
        """The purchase order lines, sent or in draft, serving these order lines."""
        return list(
            self._db.scalars(
                select(PurchaseOrderLine)
                .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_fk)
                .where(
                    PurchaseOrderLine.sales_order_line_fk.in_(list(line_ids)),
                    PurchaseOrder.state != PurchaseOrderState.CANCELLED.value,
                )
            ).all()
        )

    def _supplier_sources(self, line: SalesOrderLine) -> list[QuotationLineSource]:
        return [
            source
            for source in self._sources_of(line)
            if source.kind == SourceKind.SUPPLIER.value and source.supplier_fk is not None
        ]

    def _shares(
        self, line: SalesOrderLine, wanted: Decimal
    ) -> list[tuple[QuotationLineSource, Decimal]]:
        """What is still to buy, among the suppliers the quotation chose, by what each has
        yet to be asked for. The stock part of a split line was drawn on the day the order
        was converted, so only the suppliers share."""
        sources = self._supplier_sources(line)
        if len(sources) == 1:
            return [(sources[0], wanted)]
        asked: dict[uuid.UUID | None, Decimal] = defaultdict(lambda: ZERO)
        for item in self._placed([line.id]):
            asked[item.order.supplier_fk] += (
                item.quantity_received
                if item.order.state == PurchaseOrderState.CLOSED.value
                else item.quantity_ordered
            )
        weights: list[Decimal] = []
        for source in sources:
            used = min(asked[source.supplier_fk], source.quantity)
            asked[source.supplier_fk] -= used
            weights.append(source.quantity - used)
        if sum(weights, ZERO) <= ZERO:
            weights = [source.quantity for source in sources]
        total = sum(weights, ZERO) or Decimal("1")
        return [
            (source, money(wanted * weight / total))
            for source, weight in zip(sources, weights, strict=True)
        ]

    def raise_order(self, actor: AnyActor, draft: PurchaseOrderDraft) -> PurchaseOrder:
        """A purchase order in draft. Issue allocates its number."""
        actor.require("purchase_order.manage")
        business_id = _business_of(actor)
        supplier = self._db.get(Party, draft.supplier_id)
        if supplier is None or supplier.business_id != business_id or not supplier.is_supplier:
            raise NotFoundError("Supplier not found.")
        if not draft.lines:
            raise ValidationError("A purchase order carries at least one line.", field="lines")
        if draft.purpose not in ("order", "replenishment"):
            raise ValidationError(
                "A purchase order is for an order or for replenishment.", field="purpose"
            )
        if draft.exchange_rate <= ZERO:
            raise ValidationError("The exchange rate is above zero.", field="exchange_rate")
        sales_order: SalesOrder | None = None
        if draft.sales_order_id is not None:
            sales_order = self._orders.require(actor, draft.sales_order_id)
        if draft.warehouse_id is not None:
            warehouse = self._db.get(Warehouse, draft.warehouse_id)
            if warehouse is None or warehouse.business_id != business_id:
                raise NotFoundError("Warehouse not found.")

        business = self._db.get(Business, business_id)
        order = PurchaseOrder(
            business_id=business_id,
            branch_id=actor.branch_id,
            supplier_fk=supplier.id,
            sales_order_fk=sales_order.id if sales_order else None,
            supplier_quotation_fk=draft.supplier_quotation_id,
            warehouse_fk=draft.warehouse_id,
            purpose=draft.purpose,
            state=PurchaseOrderState.DRAFT.value,
            ordered_on=self._today(actor),
            expected_on=draft.expected_on,
            supplier_reference=(draft.supplier_reference or "").strip() or None,
            currency_code=draft.currency_code
            or supplier.currency_code
            or (business.base_currency if business else "GHS"),
            exchange_rate=draft.exchange_rate,
            tax_total=ZERO,
            notes=(draft.notes or "").strip() or None,
        )
        self._serve(sales_order, draft.lines)
        for position, item in enumerate(draft.lines, start=1):
            order.lines.append(self._line_from(actor, item, position, sales_order))
        self._total(order)
        self._db.add(order)
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_raised",
            entity_type="purchase_order",
            entity_id=order.id,
            entity_label=f"draft for {supplier.name}",
            after={"lines": len(order.lines), "total": str(order.total)},
        )
        return order

    def _serve(self, sales_order: SalesOrder | None, items: list[PurchaseLineDraft]) -> None:
        """Tie each item bought for an order to the order's line for the same product, where
        the buyer did not name one, so that what is bought is counted against the order."""
        if sales_order is None:
            return
        taken = {item.sales_order_line_id for item in items}
        for item in items:
            if item.sales_order_line_id is not None or item.product_id is None:
                continue
            match = next(
                (
                    line
                    for line in sales_order.lines
                    if line.product_fk == item.product_id
                    and line.id not in taken
                    and line.quantity_ordered > line.quantity_cancelled
                ),
                None,
            )
            if match is not None:
                item.sales_order_line_id = match.id
                taken.add(match.id)

    def _line_from(
        self,
        actor: AnyActor,
        item: PurchaseLineDraft,
        position: int,
        sales_order: SalesOrder | None,
    ) -> PurchaseOrderLine:
        if item.quantity <= ZERO:
            raise ValidationError(f"Line {position}: the quantity is above zero.", field="quantity")
        if item.unit_cost < ZERO:
            raise ValidationError(
                f"Line {position}: the unit cost is not negative.", field="unit_cost"
            )
        if not (item.description or "").strip():
            raise ValidationError(
                f"Line {position}: a description is required.", field="description"
            )
        if not ZERO <= item.discount_rate < Decimal("1"):
            raise ValidationError("A discount rate is between 0 and 1.", field="discount_rate")
        sales_line: SalesOrderLine | None = None
        if item.sales_order_line_id is not None:
            if sales_order is None:
                raise ValidationError(
                    "A line placed against a sales order line needs the sales order on the "
                    "purchase order.",
                    field="sales_order_id",
                )
            sales_line = next(
                (line for line in sales_order.lines if line.id == item.sales_order_line_id), None
            )
            if sales_line is None:
                raise NotFoundError("Sales order line not found on that order.")
        if item.product_id is not None:
            product = self._db.get(Product, item.product_id)
            if product is None or product.business_id != _business_of(actor):
                raise NotFoundError("Product not found.")
        net_unit = money(item.unit_cost * (Decimal("1") - item.discount_rate))
        return PurchaseOrderLine(
            business_id=_business_of(actor),
            position=position,
            sales_order_line_fk=sales_line.id if sales_line else None,
            supplier_quotation_line_fk=item.supplier_quotation_line_id,
            product_fk=item.product_id,
            description=item.description.strip(),
            unit_fk=item.unit_id,
            quantity_ordered=item.quantity,
            unit_cost=item.unit_cost,
            discount_rate=item.discount_rate,
            net_unit_cost=net_unit,
            line_total=money(net_unit * item.quantity),
            expected_on=item.expected_on,
            notes=(item.notes or "").strip() or None,
        )

    def _total(self, order: PurchaseOrder) -> None:
        order.net_total = money(sum((line.line_total for line in order.lines), ZERO))
        order.total = money(order.net_total + order.tax_total)

    # -- amending ----------------------------------------------------------------------

    def amend(
        self, actor: AnyActor, order_id: uuid.UUID, draft: PurchaseOrderDraft
    ) -> PurchaseOrder:
        """Edit an order in place, under its own number, until it is closed or cancelled.

        After issue, what the supplier already sent is fixed: a line cannot be cut below
        what was received or invoiced against it, a line with goods received keeps its
        product, and the supplier and warehouse stay once anything arrived. What the
        order procures for a customer's order moves with its quantities.
        """
        actor.require("purchase_order.manage")
        order = self.require(actor, order_id)
        label = order.number or "This purchase order"
        if order.state in (PurchaseOrderState.CANCELLED.value, PurchaseOrderState.CLOSED.value):
            raise ConflictError(f"{label} is {order.state}.")
        if not draft.lines:
            raise ValidationError("A purchase order carries at least one line.", field="lines")
        if draft.exchange_rate <= ZERO:
            raise ValidationError("The exchange rate is above zero.", field="exchange_rate")
        before = self._amendable(order)
        issued = order.state not in self.UNSENT_STATES
        settled = any(
            line.quantity_received > ZERO or line.quantity_invoiced > ZERO for line in order.lines
        )

        if draft.supplier_id != order.supplier_fk:
            if settled:
                raise ConflictError(
                    f"{label} has goods received or invoiced, so its supplier stays.",
                    field="supplier_id",
                )
            supplier = self._db.get(Party, draft.supplier_id)
            if (
                supplier is None
                or supplier.business_id != order.business_id
                or not supplier.is_supplier
            ):
                raise NotFoundError("Supplier not found.")
            order.supplier_fk = supplier.id
        if draft.warehouse_id != order.warehouse_fk:
            if settled:
                raise ConflictError(
                    f"{label} has goods received, so they stay in the warehouse they reached.",
                    field="warehouse_id",
                )
            if draft.warehouse_id is not None:
                warehouse = self._db.get(Warehouse, draft.warehouse_id)
                if warehouse is None or warehouse.business_id != order.business_id:
                    raise NotFoundError("Warehouse not found.")
            order.warehouse_fk = draft.warehouse_id
        if draft.currency_code and draft.currency_code != order.currency_code:
            if settled:
                raise ConflictError(
                    f"{label} has goods received or invoiced, so its currency stays.",
                    field="currency_code",
                )
            order.currency_code = draft.currency_code
        if draft.exchange_rate != order.exchange_rate and settled:
            raise ConflictError(
                f"{label} has goods received or invoiced, so its exchange rate stays.",
                field="exchange_rate",
            )
        order.exchange_rate = draft.exchange_rate
        order.expected_on = draft.expected_on
        order.supplier_reference = (draft.supplier_reference or "").strip() or None
        order.notes = (draft.notes or "").strip() or None

        joining = order.sales_order_fk is None and draft.sales_order_id is not None
        sales_order_id = order.sales_order_fk or draft.sales_order_id
        sales_order = self._orders.require(actor, sales_order_id) if sales_order_id else None
        self._serve(sales_order, draft.lines)
        if joining and sales_order is not None:
            # Bought before it was said who for: it now counts against that order.
            if sales_order.cancelled_at is not None:
                raise ConflictError(
                    f"Order {sales_order.number} is cancelled.", field="sales_order_id"
                )
            if all(item.sales_order_line_id is None for item in draft.lines):
                raise ConflictError(
                    f"Nothing on {label} is on order {sales_order.number}.",
                    field="sales_order_id",
                )
            order.sales_order_fk = sales_order.id
            order.purpose = "order"
        existing = {line.id: line for line in order.lines}
        kept = {item.line_id for item in draft.lines if item.line_id in existing}
        for line_id, dropped in existing.items():
            if line_id in kept:
                continue
            if dropped.quantity_received > ZERO or dropped.quantity_invoiced > ZERO:
                raise ConflictError(
                    f"{dropped.description}: goods were received or invoiced against it, so "
                    "the line stays.",
                    field="lines",
                )
            if issued:
                self._procure(dropped, -dropped.quantity_ordered)
            order.lines.remove(dropped)
        vacate_places(
            self._db, order.lines, [item.line_id for item in draft.lines], len(kept) < len(existing)
        )
        for position, item in enumerate(draft.lines, start=1):
            line = existing.get(item.line_id) if item.line_id is not None else None
            if line is None:
                added = self._line_from(actor, item, position, sales_order)
                order.lines.append(added)
                if issued:
                    self._procure(added, added.quantity_ordered)
                continue
            fresh = self._line_from(actor, item, position, sales_order)
            floor = max(line.quantity_received, line.quantity_invoiced)
            if fresh.quantity_ordered < floor:
                raise ConflictError(
                    f"Line {position}: {floor.normalize():f} has already been received or "
                    "invoiced, so the quantity cannot go below it.",
                    field="quantity",
                )
            if fresh.product_fk != line.product_fk and line.quantity_received > ZERO:
                raise ConflictError(
                    f"Line {position}: goods were received against it, so its product stays.",
                    field="product_id",
                )
            if fresh.sales_order_line_fk != line.sales_order_line_fk:
                if issued:
                    self._procure(line, -line.quantity_ordered, -line.quantity_accepted)
                line.sales_order_line_fk = fresh.sales_order_line_fk
                if issued:
                    self._procure(line, fresh.quantity_ordered, line.quantity_accepted)
            elif issued:
                self._procure(line, fresh.quantity_ordered - line.quantity_ordered)
            line.position = position
            line.product_fk = fresh.product_fk
            line.description = fresh.description
            line.unit_fk = fresh.unit_fk
            line.quantity_ordered = fresh.quantity_ordered
            line.unit_cost = fresh.unit_cost
            line.discount_rate = fresh.discount_rate
            line.net_unit_cost = fresh.net_unit_cost
            line.line_total = fresh.line_total
            line.expected_on = fresh.expected_on
            line.notes = fresh.notes
        self._total(order)
        if order.state in (
            PurchaseOrderState.ISSUED.value,
            PurchaseOrderState.PARTIALLY_RECEIVED.value,
            PurchaseOrderState.RECEIVED.value,
        ):
            ordered = sum((line.quantity_ordered for line in order.lines), ZERO)
            received = sum((line.quantity_received or ZERO for line in order.lines), ZERO)
            order.state = (
                PurchaseOrderState.RECEIVED
                if received >= ordered
                else PurchaseOrderState.PARTIALLY_RECEIVED
                if received > ZERO
                else PurchaseOrderState.ISSUED
            ).value
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_amended",
            entity_type="purchase_order",
            entity_id=order.id,
            entity_label=order.number or f"draft for {self._supplier_name(order)}",
            before=before,
            after=self._amendable(order),
        )
        return order

    def _procure(
        self, line: PurchaseOrderLine, quantity: Decimal, received: Decimal = ZERO
    ) -> None:
        """Count ``quantity`` more (or less) as procured on the sales line it serves, and
        ``received`` more (or less) as arrived."""
        if line.sales_order_line_fk is None:
            return
        sales_line = self._db.get(SalesOrderLine, line.sales_order_line_fk)
        if sales_line is None:
            return
        if quantity != ZERO:
            self._orders.record_procured(sales_line, quantity)
        if received != ZERO:
            self._orders.record_received(sales_line, received)

    def _amendable(self, order: PurchaseOrder) -> dict[str, object]:
        return {
            "supplier": str(order.supplier_fk),
            "sales_order": str(order.sales_order_fk) if order.sales_order_fk else None,
            "expected_on": str(order.expected_on) if order.expected_on else None,
            "supplier_reference": order.supplier_reference,
            "total": str(order.total),
            "lines": [
                f"{line.description}: {line.quantity_ordered.normalize():f} @ "
                f"{line.net_unit_cost.normalize():f}"
                for line in order.lines
            ],
        }

    # -- lifecycle --------------------------------------------------------------------

    def approve(self, actor: AnyActor, order_id: uuid.UUID) -> PurchaseOrder:
        actor.require("purchase_order.approve")
        order = self.require(actor, order_id)
        assert_purchase_order_transition(
            PurchaseOrderState(order.state), PurchaseOrderState.APPROVED
        )
        order.state = PurchaseOrderState.APPROVED.value
        order.approved_by_id = actor.user_id
        order.approved_at = self._clock.now()
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_approved",
            entity_type="purchase_order",
            entity_id=order.id,
            entity_label=order.number or "draft",
        )
        return order

    def issue(self, actor: AnyActor, order_id: uuid.UUID) -> PurchaseOrder:
        """Number the order, freeze its lines and record what it procures."""
        actor.require("purchase_order.approve")
        order = self.require(actor, order_id)
        assert_purchase_order_transition(PurchaseOrderState(order.state), PurchaseOrderState.ISSUED)
        allocated = OrganisationService(self._db, clock=self._clock).allocate_number(
            actor, "purchase_order", branch_id=actor.branch_id
        )
        order.number = allocated.number
        order.state = PurchaseOrderState.ISSUED.value
        order.issued_by_id = actor.user_id
        order.issued_at = self._clock.now()
        for line in order.lines:
            if line.sales_order_line_fk is not None:
                sales_line = self._db.get(SalesOrderLine, line.sales_order_line_fk)
                if sales_line is not None:
                    self._orders.record_procured(sales_line, line.quantity_ordered)
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_issued",
            entity_type="purchase_order",
            entity_id=order.id,
            entity_label=order.number,
            after={"total": str(order.total), "lines": len(order.lines)},
        )
        return order

    def cancel(self, actor: AnyActor, order_id: uuid.UUID, *, reason: str) -> PurchaseOrder:
        actor.require("purchase_order.manage")
        order = self.require(actor, order_id)
        if not reason.strip():
            raise ValidationError("A cancellation records why.", field="reason")
        if any(line.quantity_received > ZERO for line in order.lines):
            raise ConflictError(
                f"Purchase order {order.number} has received goods and cannot be cancelled."
            )
        was_issued = order.state == PurchaseOrderState.ISSUED.value
        assert_purchase_order_transition(
            PurchaseOrderState(order.state), PurchaseOrderState.CANCELLED
        )
        order.state = PurchaseOrderState.CANCELLED.value
        order.cancelled_at = self._clock.now()
        order.cancellation_reason = reason.strip()
        if was_issued:
            for line in order.lines:
                if line.sales_order_line_fk is not None:
                    sales_line = self._db.get(SalesOrderLine, line.sales_order_line_fk)
                    if sales_line is not None:
                        self._orders.record_procured(sales_line, -line.quantity_ordered)
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_cancelled",
            entity_type="purchase_order",
            entity_id=order.id,
            entity_label=order.number or "draft",
            reason=reason,
        )
        return order

    #: States in which the supplier has never seen the order, so nothing rests on it.
    UNSENT_STATES = frozenset({PurchaseOrderState.DRAFT.value, PurchaseOrderState.APPROVED.value})

    def delete(self, actor: AnyActor, order_id: uuid.UUID) -> None:
        """Delete an order never sent to the supplier. The audit trail keeps what it held.

        An issued order is kept and cancelled instead: the supplier has a copy, its number
        has been used, and what it procured is counted against the customer's order.
        """
        actor.require("purchase_order.manage")
        order = self.require(actor, order_id)
        if order.state not in self.UNSENT_STATES:
            raise ConflictError(
                f"{order.number or 'This purchase order'} has been sent to the supplier, so "
                "it is kept. Cancel it instead."
            )
        before = as_dict(order)
        before["lines"] = len(order.lines)
        label = f"draft for {self._supplier_name(order)}"
        self._db.delete(order)
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_deleted",
            entity_type="purchase_order",
            entity_id=order_id,
            entity_label=label,
            before=before,
            after=None,
        )

    def _supplier_name(self, order: PurchaseOrder) -> str:
        supplier = self._db.get(Party, order.supplier_fk)
        return supplier.name if supplier else "a supplier"

    def close(self, actor: AnyActor, order_id: uuid.UUID) -> PurchaseOrder:
        """Close a short-delivered order: what did not arrive will not."""
        actor.require("purchase_order.manage")
        order = self.require(actor, order_id)
        assert_purchase_order_transition(PurchaseOrderState(order.state), PurchaseOrderState.CLOSED)
        for line in order.lines:
            short = line.quantity_ordered - line.quantity_received
            if short > ZERO and line.sales_order_line_fk is not None:
                sales_line = self._db.get(SalesOrderLine, line.sales_order_line_fk)
                if sales_line is not None:
                    self._orders.record_procured(sales_line, -short)
        order.state = PurchaseOrderState.CLOSED.value
        self._db.flush()
        self._audit.record(
            actor,
            "purchase_order_closed",
            entity_type="purchase_order",
            entity_id=order.id,
            entity_label=order.number or "draft",
        )
        return order

    # -- reading ----------------------------------------------------------------------

    def require(self, actor: AnyActor, order_id: uuid.UUID) -> PurchaseOrder:
        actor.require("purchase_order.view")
        order = self._db.get(PurchaseOrder, order_id)
        if order is None or order.business_id != _business_of(actor):
            raise NotFoundError("Purchase order not found.")
        return order

    def orders(
        self,
        actor: AnyActor,
        *,
        state: str | None = None,
        supplier_id: uuid.UUID | None = None,
        sales_order_id: uuid.UUID | None = None,
        limit: int = 50,
    ) -> list[PurchaseOrder]:
        actor.require("purchase_order.view")
        query = select(PurchaseOrder).where(PurchaseOrder.business_id == _business_of(actor))
        if state:
            query = query.where(PurchaseOrder.state == state)
        if supplier_id:
            query = query.where(PurchaseOrder.supplier_fk == supplier_id)
        if sales_order_id:
            query = query.where(PurchaseOrder.sales_order_fk == sales_order_id)
        return list(
            self._db.scalars(
                query.order_by(PurchaseOrder.created_at.desc()).limit(max(min(limit, 200), 1))
            ).all()
        )

    # -- receiving --------------------------------------------------------------------

    def receive(self, actor: AnyActor, draft: ReceiptDraft) -> GoodsReceipt:
        """Record what arrived and post the inventory accrual, in one step.

        A receipt is posted as it is recorded: the goods are on the floor, and a draft
        receipt would be stock that exists in the warehouse and not in the ledger.
        """
        actor.require("goods_receipt.manage")
        order = self.require(actor, draft.purchase_order_id)
        if PurchaseOrderState(order.state) not in RECEIVABLE_STATES:
            raise ConflictError(
                f"Purchase order {order.number or 'in draft'} is "
                f"{order.state.replace('_', ' ')}; goods are received against an issued order.",
                state=order.state,
            )
        if not draft.lines:
            raise ValidationError("A receipt carries at least one line.", field="lines")

        receipt = GoodsReceipt(
            business_id=order.business_id,
            branch_id=actor.branch_id,
            purchase_order_fk=order.id,
            supplier_fk=order.supplier_fk,
            warehouse_fk=draft.warehouse_id or order.warehouse_fk,
            state=GoodsReceiptState.DRAFT.value,
            received_on=draft.received_on or self._today(actor),
            delivery_reference=(draft.delivery_reference or "").strip() or None,
            inspection_pending=draft.inspection_pending,
            notes=(draft.notes or "").strip() or None,
        )
        accepted_value = ZERO
        for position, item in enumerate(draft.lines, start=1):
            line = next(
                (
                    candidate
                    for candidate in order.lines
                    if candidate.id == item.purchase_order_line_id
                ),
                None,
            )
            if line is None:
                raise NotFoundError(f"Receipt line {position}: that line is not on this order.")
            if item.quantity_received < ZERO or item.quantity_rejected < ZERO:
                raise ValidationError("Quantities are not negative.", field="quantity_received")
            if item.quantity_rejected > item.quantity_received:
                raise ValidationError(
                    "More cannot be rejected than was received.", field="quantity_rejected"
                )
            if item.quantity_rejected > ZERO and not (item.rejection_reason or "").strip():
                raise ValidationError("A rejection records why.", field="rejection_reason")
            outstanding = line.quantity_ordered - line.quantity_received
            if item.quantity_received > outstanding:
                raise ConflictError(
                    f"Line {line.position}: only {outstanding} is outstanding on the order; "
                    f"{item.quantity_received} was offered. Over-delivery is refused rather "
                    "than quietly accepted.",
                    outstanding=str(outstanding),
                )
            accepted = item.quantity_received - item.quantity_rejected
            base_unit_cost = money(multiply(line.net_unit_cost, order.exchange_rate))
            receipt.lines.append(
                GoodsReceiptLine(
                    business_id=order.business_id,
                    position=position,
                    purchase_order_line_fk=line.id,
                    quantity_received=item.quantity_received,
                    quantity_accepted=accepted,
                    quantity_rejected=item.quantity_rejected,
                    rejection_reason=(item.rejection_reason or "").strip() or None,
                    unit_cost=base_unit_cost,
                    batch=(item.batch or "").strip() or None,
                    expiry=item.expiry,
                    serials=(item.serials or "").strip() or None,
                    manufacturer=(item.manufacturer or "").strip() or None,
                )
            )
            line.quantity_received = line.quantity_received + item.quantity_received
            line.quantity_accepted = line.quantity_accepted + accepted
            line.quantity_rejected = line.quantity_rejected + item.quantity_rejected
            accepted_value = money(accepted_value + money(base_unit_cost * accepted))
            if line.sales_order_line_fk is not None and accepted > ZERO:
                sales_line = self._db.get(SalesOrderLine, line.sales_order_line_fk)
                if sales_line is not None:
                    self._orders.record_received(sales_line, accepted)

        receipt.accepted_value = accepted_value
        self._db.add(receipt)
        self._db.flush()

        allocated = OrganisationService(self._db, clock=self._clock).allocate_number(
            actor, "goods_receipt", branch_id=actor.branch_id
        )
        receipt.number = allocated.number

        self._take_in(actor, order, receipt)
        receipt.state = GoodsReceiptState.POSTED.value
        receipt.posted_by_id = actor.user_id
        receipt.posted_at = self._clock.now()
        ordered = sum((line.quantity_ordered for line in order.lines), ZERO)
        received = sum((line.quantity_received for line in order.lines), ZERO)
        order.state = purchase_order_state_after_receipt(
            ordered, received, PurchaseOrderState(order.state)
        ).value
        self._db.flush()
        self._audit.record(
            actor,
            "goods_receipt_posted",
            entity_type="goods_receipt",
            entity_id=receipt.id,
            entity_label=receipt.number,
            after={
                "purchase_order": order.number,
                "accepted_value": str(accepted_value),
                "lines": len(receipt.lines),
            },
        )
        return receipt

    def _take_in(self, actor: AnyActor, order: PurchaseOrder, receipt: GoodsReceipt) -> None:
        """What was accepted enters stock, into quarantine where inspection is pending.

        Stock items arrive as movements with layers, Dr 12000 or 12100; an item that holds
        no stock is cost of sales at once, Dr 50000. Either way, Cr 20150 until the
        supplier's invoice replaces the accrual. Goods bought for an order line are held
        for it as soon as they are usable.
        """
        inventory = InventoryService(self._db, clock=self._clock)
        engine = inventory.engine
        if receipt.warehouse_fk is None:
            receipt.warehouse_fk = inventory.default_warehouse(
                receipt.business_id, actor.branch_id
            ).id
        warehouse_id = receipt.warehouse_fk
        state = StockState.QUARANTINE if receipt.inspection_pending else StockState.USABLE
        operation = engine.begin(
            actor,
            MovementType.RECEIPT,
            occurred_on=receipt.received_on,
            source_type="goods_receipt",
            source_id=receipt.id,
            reference=receipt.number,
        )
        for line in receipt.lines:
            if line.quantity_accepted <= ZERO:
                continue
            ordered = self._db.get(PurchaseOrderLine, line.purchase_order_line_fk)
            assert ordered is not None
            product = self._db.get(Product, ordered.product_fk) if ordered.product_fk else None
            value = money(line.unit_cost * line.quantity_accepted)
            if not holds_stock(product):
                operation.debit(COST_OF_GOODS_SOLD, value)
                operation.credit(GOODS_RECEIVED_NOT_INVOICED, value)
                continue
            assert product is not None
            batch = engine.batch_for(
                product,
                line.batch,
                expires_on=line.expiry,
                manufacturer=line.manufacturer,
            )
            operation.add(
                product,
                warehouse_id,
                state,
                line.quantity_accepted,
                value,
                batch=batch,
                serials=(line.serials or "").splitlines(),
                source_line_id=line.id,
                counter=GOODS_RECEIVED_NOT_INVOICED,
            )
            if state is StockState.USABLE and ordered.sales_order_line_fk is not None:
                sales_line = self._db.get(SalesOrderLine, ordered.sales_order_line_fk)
                if sales_line is not None:
                    inventory.reserve_for_line(
                        operation, product, warehouse_id, sales_line, line.quantity_accepted
                    )
        entry = operation.finish(
            f"Goods received {receipt.number} against {order.number}",
            source=JournalSource.PURCHASES,
            idempotency_key=f"goods_receipt:{receipt.id}",
        )
        receipt.journal_entry_fk = entry.id if entry is not None else None

    def receipts(
        self, actor: AnyActor, *, order_id: uuid.UUID | None = None, limit: int = 50
    ) -> list[GoodsReceipt]:
        actor.require("purchase_order.view")
        query = select(GoodsReceipt).where(GoodsReceipt.business_id == _business_of(actor))
        if order_id:
            query = query.where(GoodsReceipt.purchase_order_fk == order_id)
        return list(
            self._db.scalars(
                query.order_by(
                    GoodsReceipt.received_on.desc(), GoodsReceipt.created_at.desc()
                ).limit(max(min(limit, 200), 1))
            ).all()
        )

    def require_receipt(self, actor: AnyActor, receipt_id: uuid.UUID) -> GoodsReceipt:
        actor.require("purchase_order.view")
        receipt = self._db.get(GoodsReceipt, receipt_id)
        if receipt is None or receipt.business_id != _business_of(actor):
            raise NotFoundError("Goods receipt not found.")
        return receipt

    # -- helpers ----------------------------------------------------------------------

    def _sources_of(self, line: SalesOrderLine) -> list[QuotationLineSource]:
        if line.quotation_line_fk is None:
            return []
        return list(
            self._db.scalars(
                select(QuotationLineSource)
                .where(QuotationLineSource.quotation_line_fk == line.quotation_line_fk)
                .order_by(QuotationLineSource.position)
            ).all()
        )

    def _today(self, actor: AnyActor) -> date:
        business = self._db.get(Business, actor.business_id)
        timezone = business.timezone if business is not None else "UTC"
        return business_date(self._clock.now(), timezone)


def _business_of(actor: AnyActor) -> uuid.UUID:
    if actor.business_id is None:
        raise ConflictError("The business has not been provisioned.")
    return actor.business_id
