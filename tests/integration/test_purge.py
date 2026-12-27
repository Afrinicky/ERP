"""Permanent deletion: a record and everything made from it, with the books and stock whole.

The owner's rule of 2026-12-20: any record may be deleted permanently, whatever it
posted or moved; what was made from it goes too; the confirmation is a typed sentence.
Each test builds a real chain, deletes from the top or the middle, and then holds the
service to its invariants: every posted entry balances, the trial balance balances, the
control accounts agree with their subledgers, and stock agrees with its movements and
layers.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.archive import ReinstateService
from nickland.application.services.attachments import AttachmentService
from nickland.application.services.dispatch import DeliveryDraft, DispatchService, OutcomeDraft
from nickland.application.services.integrity import IntegrityService
from nickland.application.services.purge import PurgeService
from nickland.application.services.receivables import (
    InvoiceDraft,
    ReceiptDraft,
    ReceivablesService,
)
from nickland.domain.errors import ConflictError, PermissionDeniedError
from nickland.persistence.archive_models import DeletedRecord
from nickland.persistence.catalogue_models import Party, Product
from nickland.persistence.dispatch_models import Shipment
from nickland.persistence.finance_models import CustomerReceipt, SalesInvoice
from nickland.persistence.inventory_models import StockMovement, StockPosition
from nickland.persistence.ledger_models import JournalEntry
from nickland.persistence.models import Attachment, AuditEvent
from nickland.persistence.order_models import SalesOrder
from nickland.persistence.pricing_models import Quotation
from nickland.platform.clock import FixedClock
from tests.conftest import make_actor
from tests.integration.test_dispatch import SIGNATURE, agrees, dispatch, ship, world  # noqa: F401

D = Decimal


def whole(db: Session, clock: FixedClock, admin: Actor) -> None:
    report = IntegrityService(db, clock=clock).check(admin)
    assert report.whole, report.problems
    agrees(db, clock, admin)


def deliver_all(sender: DispatchService, admin: Actor, shipment: Shipment) -> None:
    sender.confirm_delivery(
        admin,
        shipment.id,
        DeliveryDraft(
            outcomes=[
                OutcomeDraft(shipment_line_id=line.id, delivered=line.quantity)
                for line in shipment.lines
            ],
            recipient_name="Sister A. Mensah",
            evidence=SIGNATURE,
            media_type="image/png",
        ),
    )


def full_chain(
    db: Session, clock: FixedClock, admin: Actor, scene: dict, sender: DispatchService
) -> tuple[Shipment, SalesInvoice, CustomerReceipt]:
    shipment = ship(
        sender,
        admin,
        scene,
        [("gloves", "10"), ("reagent", "6"), ("analyser", "2", ["SN-0001", "SN-0002"])],
    )
    deliver_all(sender, admin, shipment)
    receivables = ReceivablesService(db, clock=clock)
    invoice = receivables.issue_invoice(
        admin, InvoiceDraft(sales_order_id=scene["order"].id, basis="delivered")
    )
    db.flush()
    receipt = receivables.receive(
        admin, ReceiptDraft(customer_id=scene["order"].customer_fk, amount=invoice.total)
    )
    db.flush()
    return shipment, invoice, receipt


def purge(db: Session, clock: FixedClock, admin: Actor, kind: str, record_id: uuid.UUID) -> None:
    service = PurgeService(db, clock=clock)
    plan = service.plan(admin, kind, record_id)
    service.purge(admin, kind, record_id, confirmation=plan.sentence)
    db.flush()


def reinstate(db: Session, clock: FixedClock, admin: Actor) -> None:
    """Undo the latest deletion still standing."""
    record = db.scalars(
        select(DeletedRecord)
        .where(DeletedRecord.reinstated_at.is_(None))
        .order_by(DeletedRecord.deleted_at.desc(), DeletedRecord.id.desc())
    ).first()
    assert record is not None
    ReinstateService(db, clock=clock).reinstate(admin, record.id)
    db.flush()
    db.expire_all()


def count(db: Session, model: type, **where: object) -> int:
    query = select(func.count()).select_from(model)
    for key, value in where.items():
        query = query.where(getattr(model, key) == value)
    return int(db.scalar(query) or 0)


def usable(db: Session, product_id: uuid.UUID) -> Decimal:
    position = db.scalar(select(StockPosition).where(StockPosition.product_fk == product_id))
    return position.usable if position is not None else D("0")


class TestConfirmation:
    def test_the_plan_names_what_goes_and_the_sentence(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        full_chain(db, clock, admin, world, dispatch)
        quotation = db.get(Quotation, world["order"].quotation_fk)
        assert quotation is not None
        plan = PurgeService(db, clock=clock).plan(admin, "quotation", quotation.id)
        assert plan.sentence == f"Delete {quotation.number} permanently"
        nouns = {item.noun for item in plan.items}
        assert {"Quotation", "Order", "Shipment", "Invoice", "Receipt"} <= nouns
        labels = {count.label for count in plan.counts}
        assert {"Journal entries", "Stock movements", "Printed documents"} <= labels
        # Planning changes nothing.
        assert db.get(Quotation, quotation.id) is not None

    def test_a_wrong_sentence_deletes_nothing(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order = world["order"]
        with pytest.raises(ConflictError):
            PurgeService(db, clock=clock).purge(
                admin, "sales-order", order.id, confirmation="delete it"
            )
        assert db.get(SalesOrder, order.id) is not None

    def test_only_those_allowed_may_delete_permanently(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        clerk = make_actor(admin.business_id, permissions={"quotation.view"})
        with pytest.raises(PermissionDeniedError):
            PurgeService(db, clock=clock).plan(clerk, "sales-order", world["order"].id)


class TestWholeChains:
    def test_a_customer_goes_with_everything_done_with_them(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        full_chain(db, clock, admin, world, dispatch)
        customer = world["order"].customer_fk
        gloves = world["gloves"].product_fk
        plan = PurgeService(db, clock=clock).plan(admin, "party", customer)
        # The party is named once, by what it is to the business.
        assert plan.items[0].root and plan.items[0].noun.startswith("Customer")
        assert [item.reference for item in plan.items].count(plan.reference) == 1
        purge(db, clock, admin, "party", customer)

        assert db.get(Party, customer) is None
        assert count(db, SalesOrder) == 0
        assert count(db, Quotation) == 0
        assert count(db, Shipment) == 0
        assert count(db, SalesInvoice) == 0
        assert count(db, CustomerReceipt) == 0
        # The products and their opening stock stay; the stock is back on the shelf.
        assert db.get(Product, gloves) is not None
        assert usable(db, gloves) == D("10")
        whole(db, clock, admin)
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "record_purged")).all()
        assert len(events) == 1

    def test_every_revision_of_a_quotation_goes_together(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        full_chain(db, clock, admin, world, dispatch)
        quotation = db.get(Quotation, world["order"].quotation_fk)
        assert quotation is not None
        purge(db, clock, admin, "quotation", quotation.id)
        assert count(db, Quotation) == 0
        assert count(db, SalesOrder) == 0
        assert count(db, Party) >= 1
        whole(db, clock, admin)

    def test_a_product_takes_what_was_sold_of_it(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        full_chain(db, clock, admin, world, dispatch)
        gloves = world["gloves"].product_fk
        purge(db, clock, admin, "product", gloves)
        assert db.get(Product, gloves) is None
        assert count(db, StockMovement, product_fk=gloves) == 0
        whole(db, clock, admin)


class TestMidChain:
    def test_an_invoice_goes_and_the_order_can_be_invoiced_again(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        _shipment, invoice, _receipt = full_chain(db, clock, admin, world, dispatch)
        invoice_id, total = invoice.id, invoice.total
        purge(db, clock, admin, "invoice", invoice_id)
        assert db.get(SalesInvoice, invoice_id) is None
        order = db.get(SalesOrder, world["order"].id)
        assert order is not None
        assert all(line.quantity_invoiced == 0 for line in order.lines)
        assert all(line.quantity_delivered == line.quantity_ordered for line in order.lines)
        whole(db, clock, admin)
        again = ReceivablesService(db, clock=clock).issue_invoice(
            admin, InvoiceDraft(sales_order_id=order.id, basis="delivered")
        )
        assert again.total == total
        whole(db, clock, admin)

    def test_a_shipment_goes_and_the_goods_can_be_sent_again(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        shipment = ship(dispatch, admin, world, [("gloves", "10"), ("reagent", "6")])
        gloves_line, reagent_line = shipment.lines
        dispatch.confirm_delivery(
            admin,
            shipment.id,
            DeliveryDraft(
                outcomes=[
                    OutcomeDraft(
                        shipment_line_id=gloves_line.id,
                        delivered=D("7"),
                        lost=D("3"),
                        reason="One carton missing",
                    ),
                    OutcomeDraft(
                        shipment_line_id=reagent_line.id,
                        delivered=D("4"),
                        damaged=D("2"),
                        reason="Two bottles cracked",
                    ),
                ],
                recipient_name="J. Owusu",
            ),
        )
        db.flush()
        purge(db, clock, admin, "shipment", shipment.id)
        db.expire_all()
        gloves = world["gloves"]
        assert (gloves.quantity_dispatched, gloves.quantity_delivered) == (0, 0)
        assert dispatch.shippable(gloves) == D("10")
        whole(db, clock, admin)
        again = ship(dispatch, admin, world, [("gloves", "10"), ("reagent", "6")])
        deliver_all(dispatch, admin, again)
        whole(db, clock, admin)

    def test_a_receipt_goes_and_the_invoice_is_owed_again(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        _shipment, invoice, receipt = full_chain(db, clock, admin, world, dispatch)
        purge(db, clock, admin, "receipt", receipt.id)
        db.expire_all()
        kept = db.get(SalesInvoice, invoice.id)
        assert kept is not None
        assert kept.amount_received == 0
        assert kept.state != "paid"
        whole(db, clock, admin)

    def test_a_posting_takes_its_document_with_it(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        _shipment, invoice, _receipt = full_chain(db, clock, admin, world, dispatch)
        entry_id, invoice_id = invoice.journal_entry_fk, invoice.id
        assert entry_id is not None
        purge(db, clock, admin, "journal", entry_id)
        assert db.get(JournalEntry, entry_id) is None
        assert db.get(SalesInvoice, invoice_id) is None
        whole(db, clock, admin)


class TestReviewedEdges:
    def test_a_list_that_grew_since_it_was_shown_deletes_nothing(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        order_id = world["order"].id
        service = PurgeService(db, clock=clock)
        shown = service.plan(admin, "sales-order", order_id)
        ship(dispatch, admin, world, [("gloves", "2")])
        db.flush()
        with pytest.raises(ConflictError):
            service.purge(
                admin,
                "sales-order",
                order_id,
                confirmation=shown.sentence,
                fingerprint=shown.fingerprint,
            )
        assert db.get(SalesOrder, order_id) is not None
        again = service.plan(admin, "sales-order", order_id)
        assert again.fingerprint != shown.fingerprint
        service.purge(
            admin,
            "sales-order",
            order_id,
            confirmation=again.sentence,
            fingerprint=again.fingerprint,
        )
        db.flush()
        assert db.get(SalesOrder, order_id) is None

    def test_the_stored_file_of_an_attachment_is_kept_to_reinstate_it(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order_id = world["order"].id
        store = AttachmentService(db, clock=clock)
        kept = store.store(
            admin,
            content=b"%PDF-1.4 purchase order from the customer",
            filename="lpo.pdf",
            media_type="application/pdf",
            owner_type="sales_order",
            owner_id=order_id,
        )
        kept_id, path = kept.id, store._path_for(kept.storage_key)
        assert path.exists()
        purge(db, clock, admin, "sales-order", order_id)
        assert count(db, Attachment, id=kept_id) == 0
        assert path.exists()
        reinstate(db, clock, admin)
        assert store.read(admin, kept_id).content.startswith(b"%PDF-1.4 purchase order")
