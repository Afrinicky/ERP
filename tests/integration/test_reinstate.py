"""Undoing a permanent deletion: everything back exactly where it stood.

The strongest statement of "reinstated" is that nothing differs. So each test takes a
picture of every table, deletes a record out of a finished chain, reinstates it, and
compares the two pictures row by row.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.archive import ReinstateService
from nickland.application.services.dispatch import DispatchService
from nickland.application.services.profile import ProfileService
from nickland.application.services.receivables import ReceiptDraft, ReceivablesService
from nickland.documents.service import DocumentRenderService
from nickland.domain.errors import ConflictError, PermissionDeniedError
from nickland.persistence.archive_models import DeletedDocument, DeletedRecord
from nickland.persistence.base import Base
from nickland.persistence.document_models import IssuedDocument
from nickland.persistence.finance_models import SalesInvoice
from nickland.persistence.models import AuditEvent
from nickland.persistence.order_models import SalesOrder
from nickland.platform.clock import FixedClock
from tests.conftest import make_actor
from tests.integration.test_dispatch import dispatch, ship, world  # noqa: F401
from tests.integration.test_documents import SIGNATURE_PNG
from tests.integration.test_purge import (
    deliver_all,
    full_chain,
    purge,
    reinstate,
    whole,
)

UNCOMPARED = {"audit_events", "deleted_records", "deleted_documents", "sessions"}
REBUILT = {"stock_balances"}
"""Summed again from the movements, so the rows are new and only their content is held to."""


def picture(db: Session) -> dict[str, Any]:
    db.flush()
    db.expire_all()
    taken: dict[str, Any] = {}
    for table in Base.metadata.sorted_tables:
        if table.name in UNCOMPARED:
            continue
        rows = [
            {key: value for key, value in row._mapping.items() if key != "updated_at"}
            for row in db.execute(select(table)).all()
        ]
        if table.name in REBUILT:
            content = [
                tuple(sorted((k, str(v)) for k, v in row.items() if k not in ("id", "created_at")))
                for row in rows
                if row["quantity"] != 0
            ]
            taken[table.name] = sorted(content)
        else:
            taken[table.name] = {
                row.get("id") or tuple(str(value) for value in row.values()): row for row in rows
            }
    return taken


def differences(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for table, was in before.items():
        now = after[table]
        if isinstance(was, list):
            if was != now:
                found.append(f"{table} differs")
            continue
        for key in was.keys() - now.keys():
            found.append(f"{table} lost {key}")
        for key in now.keys() - was.keys():
            found.append(f"{table} gained {key}")
        for key in was.keys() & now.keys():
            for column, value in was[key].items():
                if value != now[key][column]:
                    found.append(f"{table}.{column}: {value!r} -> {now[key][column]!r}")
    return found


@pytest.fixture
def finished(
    db: Session,
    clock: FixedClock,
    admin: Actor,
    world: dict,  # noqa: F811
    dispatch: DispatchService,  # noqa: F811
) -> dict[str, Any]:
    """An order delivered, billed and paid, with its papers issued."""
    ProfileService(db, clock=clock).set_signature(admin, SIGNATURE_PNG, "image/png")
    shipment, invoice, receipt = full_chain(db, clock, admin, world, dispatch)
    papers = DocumentRenderService(db, clock=clock)
    order = world["order"]
    papers.issue_from_quotation(admin, "pro_forma", order.quotation_fk)
    papers.issue_for_customer_receipt(admin, receipt.id)
    db.flush()
    return {
        **world,
        "ids": {
            "party": order.customer_fk,
            "quotation": order.quotation_fk,
            "sales-order": order.id,
            "shipment": shipment.id,
            "invoice": invoice.id,
            "receipt": receipt.id,
            "product": world["gloves"].product_fk,
            "journal": invoice.journal_entry_fk,
        },
    }


class TestNothingDiffers:
    @pytest.mark.parametrize(
        "kind",
        [
            "party",
            "quotation",
            "sales-order",
            "shipment",
            "invoice",
            "receipt",
            "product",
            "journal",
        ],
    )
    def test_after_a_deletion_is_undone(
        self, db: Session, clock: FixedClock, admin: Actor, finished: dict[str, Any], kind: str
    ) -> None:
        before = picture(db)
        purge(db, clock, admin, kind, finished["ids"][kind])
        assert differences(before, picture(db))
        whole(db, clock, admin)
        reinstate(db, clock, admin)
        assert differences(before, picture(db)) == []
        whole(db, clock, admin)


class TestWhatWasDoneSince:
    def test_a_payment_recorded_since_is_kept_and_refuses_the_old_one(
        self, db: Session, clock: FixedClock, admin: Actor, finished: dict[str, Any]
    ) -> None:
        ids = finished["ids"]
        purge(db, clock, admin, "receipt", ids["receipt"])
        invoice = db.get(SalesInvoice, ids["invoice"])
        assert invoice is not None
        ReceivablesService(db, clock=clock).receive(
            admin, ReceiptDraft(customer_id=ids["party"], amount=invoice.total)
        )
        db.flush()
        settled = picture(db)
        with pytest.raises(ConflictError, match="settled by another payment"):
            reinstate(db, clock, admin)
        assert differences(settled, picture(db)) == []

    def test_goods_sent_elsewhere_since_refuse_the_old_shipment(
        self,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        world: dict,  # noqa: F811
        dispatch: DispatchService,  # noqa: F811
    ) -> None:
        first = ship(dispatch, admin, world, [("gloves", "10")])
        deliver_all(dispatch, admin, first)
        purge(db, clock, admin, "shipment", first.id)
        deliver_all(dispatch, admin, ship(dispatch, admin, world, [("gloves", "10")]))
        sent = picture(db)
        with pytest.raises(ConflictError):
            reinstate(db, clock, admin)
        assert differences(sent, picture(db)) == []
        whole(db, clock, admin)

    def test_a_record_comes_back_with_the_order_deleted_after_it(
        self, db: Session, clock: FixedClock, admin: Actor, finished: dict[str, Any]
    ) -> None:
        ids = finished["ids"]
        before = picture(db)
        purge(db, clock, admin, "receipt", ids["receipt"])
        clock.advance(seconds=5)
        purge(db, clock, admin, "sales-order", ids["sales-order"])
        assert db.get(SalesOrder, ids["sales-order"]) is None
        receipt = db.scalars(select(DeletedRecord).where(DeletedRecord.kind == "receipt")).one()
        done = ReinstateService(db, clock=clock).reinstate(admin, receipt.id)
        assert [item.kind for item in done] == ["sales-order", "receipt"]
        assert differences(before, picture(db)) == []


class TestTheRegister:
    def test_a_deleted_document_stays_listed_and_opens(
        self, db: Session, clock: FixedClock, admin: Actor, finished: dict[str, Any]
    ) -> None:
        service = ReinstateService(db, clock=clock)
        listed, total = service.documents(admin)
        numbers = {item.number for item in listed}
        assert total == len(listed) and {item.status for item in listed} == {"current"}
        pro_forma = db.scalars(
            select(IssuedDocument).where(IssuedDocument.kind == "pro_forma")
        ).one()
        content, document_id = pro_forma.content, pro_forma.id
        purge(db, clock, admin, "quotation", finished["ids"]["quotation"])
        listed, _total = service.documents(admin)
        assert {item.number for item in listed} == numbers
        gone = next(item for item in listed if item.id == document_id)
        assert gone.status == "deleted" and gone.record_id is not None and gone.party
        assert service.document(admin, document_id).content == content
        service.reinstate(admin, gone.record_id)
        assert db.scalar(select(DeletedDocument.id)) is None
        back = db.get(IssuedDocument, document_id)
        assert back is not None and back.content == content

    def test_it_is_recorded_and_happens_once(
        self, db: Session, clock: FixedClock, admin: Actor, finished: dict[str, Any]
    ) -> None:
        purge(db, clock, admin, "sales-order", finished["ids"]["sales-order"])
        service = ReinstateService(db, clock=clock)
        (row, by, _undone), *_rest = service.deletions(admin)[0]
        assert by == admin.full_name and row.summary["items"]
        service.reinstate(admin, row.id)
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "record_reinstated")).one()
        assert (
            event.entity_id == str(finished["ids"]["sales-order"])
            or event.entity_id == (finished["ids"]["sales-order"])
        )
        with pytest.raises(ConflictError, match="already reinstated"):
            service.reinstate(admin, row.id)

    def test_only_those_who_may_delete_may_reinstate(
        self, db: Session, clock: FixedClock, admin: Actor, finished: dict[str, Any]
    ) -> None:
        purge(db, clock, admin, "receipt", finished["ids"]["receipt"])
        record = db.scalars(select(DeletedRecord)).one()
        clerk = make_actor(admin.business_id, permissions={"audit.view"})
        with pytest.raises(PermissionDeniedError):
            ReinstateService(db, clock=clock).reinstate(clerk, record.id)
