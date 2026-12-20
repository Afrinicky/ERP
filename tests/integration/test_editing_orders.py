"""Editing purchase and sales orders after they were issued, under their own numbers.

What the supplier already sent, and what was already sourced, shipped or invoiced for
the customer, holds an edit back: a line cannot go below it, and a line with goods
against it keeps its product. What a purchase order procures for a customer's order
moves with its quantities.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.orders import (
    OrderAmendment,
    OrderLineAmendment,
    SalesOrderService,
)
from nickland.application.services.procurement import (
    ProcurementService,
    PurchaseLineDraft,
    PurchaseOrderDraft,
)
from nickland.documents.service import DocumentRenderService
from nickland.domain.errors import ConflictError
from nickland.persistence.order_models import PurchaseOrder, SalesOrder
from nickland.platform.clock import FixedClock
from tests.integration.test_procurement import (  # noqa: F401
    accepted_order,
    issued_purchase_orders,
    orders,
    procurement,
    received_gamma,
    world,
)
from tests.integration.test_purge import whole

D = Decimal


def as_draft(order: PurchaseOrder, **quantities: str) -> PurchaseOrderDraft:
    """The order as it stands, with new quantities by line position."""
    return PurchaseOrderDraft(
        supplier_id=order.supplier_fk,
        sales_order_id=order.sales_order_fk,
        warehouse_id=order.warehouse_fk,
        currency_code=order.currency_code,
        exchange_rate=order.exchange_rate,
        expected_on=order.expected_on,
        supplier_reference=order.supplier_reference,
        lines=[
            PurchaseLineDraft(
                description=line.description,
                quantity=D(quantities.get(str(line.position), str(line.quantity_ordered))),
                unit_cost=line.unit_cost,
                product_id=line.product_fk,
                sales_order_line_id=line.sales_order_line_fk,
                discount_rate=line.discount_rate,
                unit_id=line.unit_fk,
                line_id=line.id,
            )
            for line in order.lines
        ],
    )


class TestPurchaseOrders:
    def test_an_issued_order_is_edited_and_the_customer_order_follows(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        procurement: ProcurementService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order, raised = issued_purchase_orders(db, orders, procurement, admin, world)
        gamma = next(item for item in raised if item.supplier_fk == world["gamma"].id)
        number = gamma.number
        served = next(line for line in order.lines if line.id == gamma.lines[0].sales_order_line_fk)
        assert served.quantity_procured == D("40")
        draft = as_draft(gamma, **{"1": "30"})
        draft.supplier_reference = "GL-PO-9"
        procurement.amend(admin, gamma.id, draft)
        db.flush()
        assert gamma.number == number and gamma.state == "issued"
        assert gamma.supplier_reference == "GL-PO-9"
        assert gamma.lines[0].quantity_ordered == D("30")
        assert gamma.total == gamma.lines[0].line_total
        assert served.quantity_procured == D("30")

    def test_a_line_added_is_procured_and_one_removed_is_not(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        procurement: ProcurementService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        _order, raised = issued_purchase_orders(db, orders, procurement, admin, world)
        gamma = next(item for item in raised if item.supplier_fk == world["gamma"].id)
        draft = as_draft(gamma)
        draft.lines.append(
            PurchaseLineDraft(
                description="Courier to the hospital", quantity=D("1"), unit_cost=D("150")
            )
        )
        procurement.amend(admin, gamma.id, draft)
        db.flush()
        assert [line.description for line in gamma.lines][-1] == "Courier to the hospital"
        draft = as_draft(gamma)
        draft.lines = draft.lines[:1]
        procurement.amend(admin, gamma.id, draft)
        db.flush()
        assert len(gamma.lines) == 1

    def test_what_arrived_holds_the_quantity_and_the_product(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        procurement: ProcurementService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        _order, gamma = received_gamma(db, orders, procurement, admin, world, quantity="25")
        with pytest.raises(ConflictError, match="already been received"):
            procurement.amend(admin, gamma.id, as_draft(gamma, **{"1": "20"}))
        draft = as_draft(gamma, **{"1": "25"})
        procurement.amend(admin, gamma.id, draft)
        db.flush()
        assert gamma.state == "received"
        draft = as_draft(gamma, **{"1": "50"})
        procurement.amend(admin, gamma.id, draft)
        db.flush()
        assert gamma.state == "partially_received"
        draft = as_draft(gamma)
        draft.lines[0].product_id = world["analyser"].id
        with pytest.raises(ConflictError, match="product stays"):
            procurement.amend(admin, gamma.id, draft)
        draft = as_draft(gamma)
        draft.supplier_id = world["beta"].id
        with pytest.raises(ConflictError, match="supplier stays"):
            procurement.amend(admin, gamma.id, draft)
        whole(db, clock, admin)

    def test_the_copy_sent_to_the_supplier_is_printed_again(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        procurement: ProcurementService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        _order, raised = issued_purchase_orders(db, orders, procurement, admin, world)
        gamma = raised[0]
        documents = DocumentRenderService(db, clock=clock)
        sent = documents.issue_from_purchase_order(admin, gamma.id)
        procurement.amend(admin, gamma.id, as_draft(gamma, **{"1": "12"}))
        reprinted = documents.reprint_after_edit(admin, "purchase_order", gamma.id)
        db.flush()
        assert [item.number for item in reprinted] == [gamma.number]
        assert sent.replaced_by_fk == reprinted[0].id
        assert documents.issue_from_purchase_order(admin, gamma.id).id == reprinted[0].id

    def test_a_draft_takes_another_supplier(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        procurement: ProcurementService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order = accepted_order(db, orders, admin, world)
        draft = next(iter(procurement.suggest_from_order(admin, order.id).values()))
        purchase = procurement.raise_order(admin, draft)
        db.flush()
        changed = as_draft(purchase)
        changed.supplier_id = world["beta"].id
        procurement.amend(admin, purchase.id, changed)
        db.flush()
        assert purchase.supplier_fk == world["beta"].id


class TestSalesOrders:
    def test_an_order_is_edited_and_its_totals_move_by_the_difference(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order = accepted_order(db, orders, admin, world)
        number, total = order.number, order.total_payable
        reagent = next(line for line in order.lines if line.product_fk == world["reagent"].id)
        lines = [
            OrderLineAmendment(
                description=line.description,
                quantity=D("50") if line is reagent else line.quantity_ordered,
                unit_price=line.unit_price,
                line_id=line.id,
                product_id=line.product_fk,
            )
            for line in order.lines
        ]
        lines.append(
            OrderLineAmendment(description="Installation", quantity=D("1"), unit_price=D("500"))
        )
        orders.amend(
            admin,
            order.id,
            OrderAmendment(lines=lines, customer_reference="BH-PO-2026-0441/A"),
        )
        db.flush()
        assert order.number == number
        assert order.customer_reference == "BH-PO-2026-0441/A"
        assert reagent.quantity_ordered == D("50")
        assert len(order.lines) == 3
        added = order.lines[-1].line_total + order.lines[-1].tax_amount
        assert order.total_payable > total + added
        assert order.net_total == sum(line.line_total for line in order.lines)

    def test_what_was_sourced_holds_a_line(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        procurement: ProcurementService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order, _raised = issued_purchase_orders(db, orders, procurement, admin, world)
        reagent = next(line for line in order.lines if line.product_fk == world["reagent"].id)

        def edit(quantity: str, *, drop: bool = False) -> None:
            orders.amend(
                admin,
                order.id,
                OrderAmendment(
                    lines=[
                        OrderLineAmendment(
                            description=line.description,
                            quantity=D(quantity) if line is reagent else line.quantity_ordered,
                            unit_price=line.unit_price,
                            line_id=line.id,
                            product_id=line.product_fk,
                        )
                        for line in order.lines
                        if not (drop and line is reagent)
                    ]
                ),
            )

        with pytest.raises(ConflictError, match="cannot go below"):
            edit("30")
        with pytest.raises(ConflictError, match="the line stays"):
            edit("40", drop=True)

    def test_a_cancelled_order_is_not_edited(
        self,
        db: Session,
        clock: FixedClock,
        orders: SalesOrderService,  # noqa: F811
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order = accepted_order(db, orders, admin, world)
        order.state = "cancelled"
        db.flush()
        assert isinstance(order, SalesOrder)
        with pytest.raises(ConflictError, match="cancelled"):
            orders.amend(admin, order.id, OrderAmendment(lines=[]))
