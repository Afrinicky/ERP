"""Editing a record after it was issued or posted, under its own number.

The owner's rule of 2026-12-20: an issued or posted document is edited in place,
keeping its number; the books and stock move with it; and the copy printed before the
edit is kept, marked as replaced by the copy printed after it. Each test edits a real
record and then holds the books to their invariants: every entry balances, the trial
balance balances, and each control account agrees with its subledger.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.dispatch import DispatchDraft, DispatchService
from nickland.application.services.receivables import (
    InvoiceAmendment,
    InvoiceDraft,
    InvoiceLineAmendment,
    ReceiptDraft,
    ReceivablesService,
)
from nickland.documents.service import DocumentRenderService
from nickland.domain.documents import DocumentKind
from nickland.domain.errors import ConflictError, ValidationError
from nickland.persistence.document_models import IssuedDocument
from nickland.persistence.finance_models import SalesInvoice
from nickland.persistence.ledger_models import JournalEntry
from nickland.persistence.models import AuditEvent
from nickland.persistence.order_models import SalesOrder
from nickland.platform.clock import FixedClock
from tests.integration.test_dispatch import SIGNATURE, dispatch, ship, world  # noqa: F401
from tests.integration.test_purge import deliver_all, whole

D = Decimal


def invoiced(
    db: Session, clock: FixedClock, admin: Actor, scene: dict, sender: DispatchService
) -> SalesInvoice:
    shipment = ship(
        sender,
        admin,
        scene,
        [("gloves", "10"), ("reagent", "6"), ("analyser", "2", ["SN-0001", "SN-0002"])],
    )
    deliver_all(sender, admin, shipment)
    invoice = ReceivablesService(db, clock=clock).issue_invoice(
        admin, InvoiceDraft(sales_order_id=scene["order"].id, basis="delivered")
    )
    db.flush()
    return invoice


def amendment(invoice: SalesInvoice, **changes: tuple[str, str]) -> InvoiceAmendment:
    """The invoice's lines as they stand, with ``changes`` by product line: (qty, price)."""
    lines = []
    for line in invoice.lines:
        quantity, price = changes.get(str(line.position), (str(line.quantity), None))
        lines.append(
            InvoiceLineAmendment(
                line_id=line.id,
                quantity=D(quantity),
                unit_price=D(price) if price is not None else line.unit_price,
                description=line.description,
            )
        )
    return InvoiceAmendment(lines=lines)


def copies(db: Session, source_id: object) -> list[IssuedDocument]:
    return list(
        db.scalars(
            select(IssuedDocument)
            .where(IssuedDocument.source_id == source_id)
            .order_by(IssuedDocument.copy_number)
        )
    )


class TestInvoices:
    def test_a_posted_invoice_is_edited_under_its_number_and_the_books_follow(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        invoice = invoiced(db, clock, admin, world, dispatch)
        number, total, first_entry = invoice.number, invoice.total, invoice.journal_entry_fk
        gloves = next(
            line for line in invoice.lines if line.product_fk == world["gloves"].product_fk
        )
        edited = ReceivablesService(db, clock=clock).amend_invoice(
            admin, invoice.id, amendment(invoice, **{str(gloves.position): ("10", "30")})
        )
        db.flush()
        assert edited.number == number
        assert edited.total != total
        assert edited.journal_entry_fk != first_entry
        original = db.get(JournalEntry, first_entry)
        assert original is not None and original.state == "reversed"
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "sales_invoice_amended"))
        whole(db, clock, admin)

    def test_a_line_taken_off_can_be_invoiced_again(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        invoice = invoiced(db, clock, admin, world, dispatch)
        receivables = ReceivablesService(db, clock=clock)
        kept = [line for line in invoice.lines if line.product_fk != world["reagent"].product_fk]
        receivables.amend_invoice(
            admin,
            invoice.id,
            InvoiceAmendment(
                lines=[
                    InvoiceLineAmendment(
                        line_id=line.id,
                        quantity=line.quantity,
                        unit_price=line.unit_price,
                        description=line.description,
                    )
                    for line in kept
                ]
            ),
        )
        db.flush()
        assert len(invoice.lines) == 2
        assert world["reagent"].quantity_invoiced == 0
        again = receivables.issue_invoice(
            admin, InvoiceDraft(sales_order_id=world["order"].id, basis="delivered")
        )
        assert [line.product_fk for line in again.lines] == [world["reagent"].product_fk]
        whole(db, clock, admin)

    def test_the_printed_copy_is_kept_and_a_revised_one_printed(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        invoice = invoiced(db, clock, admin, world, dispatch)
        documents = DocumentRenderService(db, clock=clock)
        first = documents.issue_from_invoice(admin, invoice.id)
        receivables = ReceivablesService(db, clock=clock)
        receivables.amend_invoice(admin, invoice.id, amendment(invoice, **{"1": ("10", "25")}))
        reprinted = documents.reprint_after_edit(admin, "sales_invoice", invoice.id)
        db.flush()
        assert len(reprinted) == 1
        earlier, later = copies(db, invoice.id)
        assert earlier.id == first.id and earlier.replaced_by_fk == later.id
        assert earlier.replaced_at is not None
        assert (later.number, later.copy_number) == (invoice.number, 2)
        assert later.content_hash != earlier.content_hash
        assert invoice.document_fk == later.id
        # Asking for the invoice's document now serves the revised copy, and the earlier
        # copy still reprints as it was sent.
        assert documents.issue_from_invoice(admin, invoice.id).id == later.id
        assert documents.reprint(admin, earlier.id).content == earlier.content

    def test_what_was_received_holds_the_total_up(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        invoice = invoiced(db, clock, admin, world, dispatch)
        receivables = ReceivablesService(db, clock=clock)
        receivables.receive(
            admin, ReceiptDraft(customer_id=invoice.customer_fk, amount=invoice.total)
        )
        db.flush()
        with pytest.raises(ConflictError, match="received against"):
            receivables.amend_invoice(admin, invoice.id, amendment(invoice, **{"1": ("1", None)}))

    def test_no_more_is_billed_than_was_ordered(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        invoice = invoiced(db, clock, admin, world, dispatch)
        with pytest.raises(ConflictError, match="on the order"):
            ReceivablesService(db, clock=clock).amend_invoice(
                admin, invoice.id, amendment(invoice, **{"1": ("11", None)})
            )

    def test_an_invoice_keeps_a_line(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        invoice = invoiced(db, clock, admin, world, dispatch)
        with pytest.raises(ValidationError):
            ReceivablesService(db, clock=clock).amend_invoice(
                admin, invoice.id, InvoiceAmendment(lines=[])
            )


class TestShipments:
    def test_the_carriage_details_are_corrected_and_the_waybill_reprinted(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        shipment = ship(dispatch, admin, world, [("gloves", "10")])
        waybill = shipment.waybill_fk
        dispatch.amend_details(
            admin,
            shipment.id,
            DispatchDraft(
                mode="own_vehicle",
                package_count=4,
                driver="A. Tetteh",
                vehicle="GT 5521-25",
                destination="Ridge Hospital\nAccra",
            ),
            notes="Gate 2",
        )
        reprinted = DocumentRenderService(db, clock=clock).reprint_after_edit(
            admin, "shipment", shipment.id
        )
        db.flush()
        assert (shipment.driver, shipment.package_count, shipment.mode) == (
            "A. Tetteh",
            4,
            "own_vehicle",
        )
        assert [item.kind for item in reprinted] == [DocumentKind.WAYBILL.value]
        assert shipment.waybill_fk == reprinted[0].id != waybill
        earlier = db.get(IssuedDocument, waybill)
        assert earlier is not None and earlier.replaced_by_fk == reprinted[0].id
        whole(db, clock, admin)

    def test_a_dispatched_shipment_still_names_its_driver(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        shipment = ship(dispatch, admin, world, [("gloves", "10")])
        with pytest.raises(ValidationError):
            dispatch.amend_details(
                admin,
                shipment.id,
                DispatchDraft(mode="own_vehicle", package_count=2, destination="Accra"),
                notes=None,
            )


class TestPrintedCopies:
    def test_a_copy_already_replaced_is_not_replaced_again(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        shipment = ship(dispatch, admin, world, [("gloves", "10")])
        documents = DocumentRenderService(db, clock=clock)
        earlier = db.get(IssuedDocument, shipment.waybill_fk)
        assert earlier is not None
        documents.reprint_copy(admin, earlier)
        db.flush()
        with pytest.raises(ValidationError, match="already replaced"):
            documents.reprint_copy(admin, earlier)

    def test_an_order_untouched_by_an_edit_prints_nothing(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
    ) -> None:
        order = db.get(SalesOrder, world["order"].id)
        assert order is not None
        assert (
            DocumentRenderService(db, clock=clock).reprint_after_edit(
                admin, "sales_order", order.id
            )
            == []
        )


__all__ = ["SIGNATURE"]
