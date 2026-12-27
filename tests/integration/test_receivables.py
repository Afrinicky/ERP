"""Receivables against a real database: invoices, receipts, deposits, credit notes,
provisions, write-offs, ageing and collection. PRD §20.3, AC-18.

The exit criteria this file holds:

1. A credit sale creates a receivable; its later collection reduces the receivable and
   increases cash without recognising revenue a second time.
3. A customer deposit is not recognised as earned revenue before its condition is met.
5. Cash received is never equated with revenue.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.catalogue import CatalogueService, ProductDraft
from nickland.application.services.document_sources import DocumentSourceService
from nickland.application.services.inventory import (
    InventoryService,
    OpeningDraft,
    StockLineDraft,
)
from nickland.application.services.ledger_reports import LedgerReportService
from nickland.application.services.orders import AcceptanceDraft, SalesOrderService
from nickland.application.services.parties import PartyDraft, PartyService
from nickland.application.services.quotations import (
    LineDraft,
    QuotationDraft,
    QuotationService,
    SourceDraft,
)
from nickland.application.services.receivables import (
    CreditDraft,
    CreditLineDraft,
    DepositDraft,
    InvoiceDraft,
    InvoiceLineDraft,
    ReceiptDraft,
    ReceivablesService,
)
from nickland.application.services.units import UnitService
from nickland.documents.service import DocumentRenderService
from nickland.domain.documents import DocumentKind
from nickland.domain.errors import ConflictError, PermissionDeniedError, ValidationError
from nickland.domain.finance import InvoiceState
from nickland.domain.money import money, rounding_allowance
from nickland.domain.orders import AgeingBucket
from nickland.persistence.catalogue_models import Party
from nickland.persistence.ledger_models import Account
from nickland.persistence.order_models import SalesOrder
from nickland.platform.clock import FixedClock
from tests.conftest import make_actor

D = Decimal
LATER = date(2027, 12, 31)


@pytest.fixture
def world(db: Session, clock: FixedClock, admin: Actor, provisioned: dict[str, uuid.UUID]) -> dict:
    """A converted order for gloves and reagent, to a customer on 30-day terms."""
    return build_world(db, clock, admin, provisioned)


@pytest.fixture
def waived(db: Session, clock: FixedClock, admin: Actor, provisioned: dict[str, uuid.UUID]) -> dict:
    """The same order, quoted with the withholding switched off."""
    return build_world(db, clock, admin, provisioned, exclusions=["wht_suffered"])


def build_world(
    db: Session,
    clock: FixedClock,
    admin: Actor,
    provisioned: dict[str, uuid.UUID],
    *,
    exclusions: list[str] | None = None,
) -> dict:
    warehouse = provisioned["warehouse_id"]
    customer = PartyService(db, clock=clock).create(
        admin,
        PartyDraft(
            name="Korle Bu Teaching Hospital",
            is_customer=True,
            payment_term_kind="net_days",
            payment_term_days=30,
        ),
    )
    unit = UnitService(db, clock=clock).units(admin)[0]
    catalogue = CatalogueService(db, clock=clock)
    gloves = catalogue.create_product(
        admin, ProductDraft(sku="GLV-100", name="Nitrile gloves", stock_unit_id=unit.id)
    )
    reagent = catalogue.create_product(
        admin, ProductDraft(sku="RGT-200", name="Glucose reagent", stock_unit_id=unit.id)
    )
    db.flush()
    InventoryService(db, clock=clock).open_stock(
        admin,
        OpeningDraft(
            warehouse_id=warehouse,
            lines=[
                StockLineDraft(product_id=gloves.id, quantity=D("10"), unit_cost=D("20")),
                StockLineDraft(product_id=reagent.id, quantity=D("6"), unit_cost=D("300")),
            ],
        ),
    )

    def stock_line(product, quantity: str, cost: str) -> LineDraft:  # type: ignore[no-untyped-def]
        return LineDraft(
            description=product.name,
            quantity=D(quantity),
            product_id=product.id,
            sources=[
                SourceDraft(
                    kind="stock", quantity=D(quantity), unit_cost=D(cost), warehouse_id=warehouse
                )
            ],
        )

    quotations = QuotationService(db, clock=clock)
    quotation = quotations.create(
        admin,
        QuotationDraft(
            customer_id=customer.id,
            lines=[stock_line(gloves, "10", "20"), stock_line(reagent, "6", "300")],
            tax_exclusions=exclusions,
        ),
    )
    db.flush()
    quotations.issue(admin, quotation.id)
    orders = SalesOrderService(db, clock=clock)
    orders.record_acceptance(admin, quotation.id, AcceptanceDraft(reference="KBTH-PO-118"))
    order = orders.convert(admin, quotation.id)
    db.flush()
    lines = {line.product_fk: line for line in order.lines}
    return {
        "order": order,
        "customer": customer,
        "gloves": lines[gloves.id],
        "reagent": lines[reagent.id],
    }


@pytest.fixture
def receivables(db: Session, clock: FixedClock) -> ReceivablesService:
    return ReceivablesService(db, clock=clock)


def balance(db: Session, clock: FixedClock, admin: Actor, code: str) -> Decimal:
    account = db.scalar(
        select(Account).where(Account.business_id == admin.business_id, Account.code == code)
    )
    assert account is not None
    return LedgerReportService(db, clock=clock).account_balance(
        admin.business_id,  # type: ignore[arg-type]
        account.id,
        as_at=LATER,
    )


def revenue(db: Session, clock: FixedClock, admin: Actor) -> Decimal:
    return (
        LedgerReportService(db, clock=clock)
        .profit_and_loss(admin, start=date(2026, 1, 1), end=LATER)
        .total_revenue
    )


def bill_ordered(receivables: ReceivablesService, admin: Actor, world: dict):  # type: ignore[no-untyped-def]
    return receivables.issue_invoice(
        admin, InvoiceDraft(sales_order_id=world["order"].id, basis="ordered")
    )


class TestInvoices:
    def test_a_credit_sale_creates_a_receivable_and_earns_its_revenue_once(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        # The bill for the whole order is the total agreed, not a pesewa beside it.
        assert invoice.total == world["order"].total_payable.quantize(D("0.01"))
        assert invoice.net_total == sum(line.net for line in invoice.lines)
        summed = (world["gloves"].unit_price * 10) + (world["reagent"].unit_price * 6)
        assert abs(invoice.net_total - summed) <= rounding_allowance(2, 2)
        assert invoice.tax_total > D("0")
        assert invoice.due_on == invoice.issued_on + timedelta(days=30)
        assert balance(db, clock, admin, "11000") == invoice.total
        earned = revenue(db, clock, admin)
        assert earned == invoice.net_total
        assert world["gloves"].quantity_invoiced == D("10")

        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=world["customer"].id, amount=invoice.total)
        )
        assert receipt.allocated == invoice.total and invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11000") == D("0")
        assert balance(db, clock, admin, "10200") == invoice.total
        assert revenue(db, clock, admin) == earned  # cash received is not revenue

    def test_only_what_was_delivered_is_billed_by_default(
        self, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        with pytest.raises(ConflictError, match="delivered"):
            receivables.issue_invoice(admin, InvoiceDraft(sales_order_id=world["order"].id))
        world["gloves"].quantity_delivered = D("4")
        invoice = receivables.issue_invoice(admin, InvoiceDraft(sales_order_id=world["order"].id))
        assert [line.quantity for line in invoice.lines] == [D("4")]
        with pytest.raises(ConflictError):
            receivables.issue_invoice(
                admin,
                InvoiceDraft(
                    sales_order_id=world["order"].id,
                    lines=[InvoiceLineDraft(world["gloves"].id, D("1"))],
                ),
            )

    def test_the_credit_limit_needs_approval_and_a_reason(
        self, db: Session, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        customer = db.get(Party, world["customer"].id)
        assert customer is not None
        customer.credit_limit = D("100")
        clerk = make_actor(admin.business_id, permissions={"sales_invoice.issue"})
        with pytest.raises(ConflictError, match="credit limit"):
            receivables.issue_invoice(
                clerk,
                InvoiceDraft(
                    sales_order_id=world["order"].id, basis="ordered", credit_override_reason="x"
                ),
            )
        invoice = receivables.issue_invoice(
            admin,
            InvoiceDraft(
                sales_order_id=world["order"].id,
                basis="ordered",
                credit_override_reason="Hospital PO confirmed by the director",
            ),
        )
        assert invoice.credit_override_reason

    def test_issuing_needs_its_permission(
        self, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        viewer = make_actor(admin.business_id, permissions={"receivable.view"})
        with pytest.raises(PermissionDeniedError):
            receivables.issue_invoice(
                viewer, InvoiceDraft(sales_order_id=world["order"].id, basis="ordered")
            )


class TestReceipts:
    def test_a_part_payment_leaves_the_balance_owed(
        self, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        receivables.receive(admin, ReceiptDraft(customer_id=world["customer"].id, amount=D("100")))
        assert invoice.state == InvoiceState.PART_SETTLED
        assert money(invoice.outstanding) == money(invoice.total - D("100"))

    def test_an_overpayment_stays_as_credit_and_can_be_refunded(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        receipt = receivables.receive(
            admin,
            ReceiptDraft(customer_id=world["customer"].id, amount=money(invoice.total + D("50"))),
        )
        assert receipt.unapplied == D("50")
        assert receivables.customer_balance(admin, world["customer"].id) == D("-50")
        receivables.refund_credit(admin, receipt.id, amount=D("50"), reason="Overpaid")
        assert receivables.customer_balance(admin, world["customer"].id) == D("0")

    def test_a_receipt_allocated_later(
        self, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=world["customer"].id, amount=D("200"))
        )
        assert receipt.unapplied == D("200")
        invoice = bill_ordered(receivables, admin, world)
        receivables.allocate(admin, receipt.id, invoice.id, D("200"))
        assert receipt.unapplied == D("0") and invoice.amount_received == D("200")


class TestDeposits:
    def test_a_deposit_is_a_liability_not_revenue_until_its_condition_is_met(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        deposit = receivables.take_deposit(
            admin,
            DepositDraft(
                customer_id=world["customer"].id,
                amount=D("500"),
                sales_order_id=world["order"].id,
                condition="on_delivery",
            ),
        )
        assert balance(db, clock, admin, "22000") == D("500")
        assert revenue(db, clock, admin) == D("0")

        invoice = bill_ordered(receivables, admin, world)  # billed ahead of delivery
        assert deposit.applied == D("0")
        with pytest.raises(ConflictError, match="delivered"):
            receivables.apply_deposit(admin, deposit.id, invoice.id)

        world["gloves"].quantity_delivered = D("10")
        world["reagent"].quantity_delivered = D("6")
        receivables.apply_deposit(admin, deposit.id, invoice.id)
        assert deposit.state == "applied"
        assert balance(db, clock, admin, "22000") == D("0")
        assert balance(db, clock, admin, "11000") == money(invoice.total - D("500"))
        assert revenue(db, clock, admin) == invoice.net_total

    def test_a_deposit_on_invoice_is_applied_when_the_invoice_is_issued(
        self, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        deposit = receivables.take_deposit(
            admin,
            DepositDraft(
                customer_id=world["customer"].id, amount=D("300"), sales_order_id=world["order"].id
            ),
        )
        invoice = bill_ordered(receivables, admin, world)
        assert deposit.applied == D("300") and invoice.amount_received == D("300")

    def test_a_held_deposit_can_be_refunded(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        deposit = receivables.take_deposit(
            admin, DepositDraft(customer_id=world["customer"].id, amount=D("120"))
        )
        receivables.refund_deposit(admin, deposit.id, amount=D("120"), reason="Order withdrawn")
        assert deposit.state == "refunded"
        assert balance(db, clock, admin, "22000") == D("0")


class TestCreditsAndWriteOffs:
    def test_a_credit_note_reverses_its_share_of_revenue_and_tax(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        gloves = next(line for line in invoice.lines if line.description == "Nitrile gloves")
        note = receivables.credit(
            admin,
            CreditDraft(
                invoice_id=invoice.id,
                lines=[CreditLineDraft(gloves.id, D("10"))],
                reason="Wrong size supplied",
            ),
        )
        assert note.net == gloves.net and note.tax == gloves.tax
        assert balance(db, clock, admin, "11000") == money(invoice.total - gloves.total)
        assert balance(db, clock, admin, "40950") == -gloves.net  # a contra-revenue debit
        with pytest.raises(ConflictError, match="remains to credit"):
            receivables.credit(
                admin,
                CreditDraft(
                    invoice_id=invoice.id, lines=[CreditLineDraft(gloves.id, D("1"))], reason="x"
                ),
            )

    def test_a_provision_is_used_first_on_write_off(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        receivables.provide(admin, invoice.id, amount=D("1000"), reason="Ninety days overdue")
        assert balance(db, clock, admin, "11010") == D("-1000")
        receivables.write_off(admin, invoice.id, reason="Customer insolvent")
        assert invoice.state == InvoiceState.WRITTEN_OFF
        assert balance(db, clock, admin, "11000") == D("0")
        assert balance(db, clock, admin, "11010") == D("0")
        assert balance(db, clock, admin, "72000") == invoice.total

    def test_writing_off_needs_its_permission(
        self, receivables: ReceivablesService, admin: Actor, world: dict
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        clerk = make_actor(admin.business_id, permissions={"receivable.view", "receipt.manage"})
        with pytest.raises(PermissionDeniedError):
            receivables.write_off(clerk, invoice.id, reason="x")


class TestCollection:
    def test_ageing_worklist_and_statement(
        self,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        later = invoice.due_on + timedelta(days=45)
        rows = receivables.ageing(admin, as_at=later)
        assert rows[0].buckets[AgeingBucket.DAYS_31_60] == invoice.total

        receivables.note(
            admin,
            world["customer"].id,
            kind="promise",
            note="Accounts officer promised payment",
            invoice_id=invoice.id,
            promised_on=later + timedelta(days=5),
        )
        item = receivables.worklist(admin, as_at=later)[0]
        assert item.days_overdue == 45 and not item.reminder_due
        receivables.note(
            admin,
            world["customer"].id,
            kind="dispute",
            note="Short delivery",
            invoice_id=invoice.id,
        )
        assert invoice.disputed
        assert not receivables.worklist(admin, as_at=later + timedelta(days=10))[0].reminder_due
        with pytest.raises(ValidationError):
            receivables.note(admin, world["customer"].id, kind="promise", note="Soon")

        receivables.receive(admin, ReceiptDraft(customer_id=world["customer"].id, amount=D("100")))
        statement = receivables.statement(
            admin, world["customer"].id, start=date(2026, 1, 1), end=LATER
        )
        assert statement.opening == D("0")
        assert statement.entries[0].debit == invoice.total
        assert statement.closing == money(invoice.total - D("100"))


class TestAnInvoiceOnPaper:
    """PRD 6.6: an invoice is issued from the transaction, never typed afresh.

    The customer's copy has to carry the figures that were posted to the ledger, so
    these tests check the document against the invoice rather than against arithmetic
    of their own.
    """

    def test_an_invoice_is_issued_as_a_document(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        db.flush()

        issued = DocumentRenderService(db, clock=clock).issue_from_invoice(admin, invoice.id)

        assert issued.kind == DocumentKind.INVOICE.value
        assert issued.source_type == "sales_invoice"
        assert issued.source_id == invoice.id
        assert issued.party_fk == world["customer"].id
        assert issued.byte_count > 0
        assert issued.content_hash

    def test_the_document_carries_the_invoice_s_own_number(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        """An invoice is numbered when it is raised; the paper carries that number."""
        invoice = bill_ordered(receivables, admin, world)
        db.flush()

        issued = DocumentRenderService(db, clock=clock).issue_from_invoice(admin, invoice.id)

        assert issued.number == invoice.number
        assert invoice.document_fk == issued.id

    def test_asking_again_returns_the_copy_kept(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        """A reprint is the invoice the customer was given, not a fresh render."""
        invoice = bill_ordered(receivables, admin, world)
        db.flush()
        documents = DocumentRenderService(db, clock=clock)

        first = documents.issue_from_invoice(admin, invoice.id)
        again = documents.issue_from_invoice(admin, invoice.id)

        assert again.id == first.id
        assert again.content_hash == first.content_hash

    def test_the_document_carries_the_figures_that_were_posted(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        db.flush()

        context = DocumentSourceService(db, clock=clock).context_for_invoice(
            admin, invoice.id, DocumentKind.INVOICE, number="INV-TEST-1"
        )

        assert context.totals.grand_total == invoice.total
        assert context.totals.subtotal == invoice.net_total
        assert context.totals.tax == invoice.tax_total
        assert context.totals.balance_due == invoice.outstanding
        assert context.due_on == invoice.due_on
        assert len(context.lines) == len(invoice.lines)
        assert context.our_reference == invoice.number

    def test_each_tax_prints_under_its_own_name_and_rate(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        db.flush()

        context = DocumentSourceService(db, clock=clock).context_for_invoice(
            admin, invoice.id, DocumentKind.INVOICE, number="INV-TEST-3"
        )

        components = context.totals.components
        assert components
        assert sum((item.amount for item in components), D("0")) == invoice.tax_total
        for item in components:
            assert item.name != item.name.lower(), item.name
            assert item.rate > D("0"), item

    def test_an_order_paid_in_advance_stays_open_until_delivered(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        orders = SalesOrderService(db, clock=clock)
        order = world["order"]
        assert orders.stage(order) == "ready_to_ship"
        invoice = bill_ordered(receivables, admin, world)
        receivables.receive(
            admin, ReceiptDraft(customer_id=world["customer"].id, amount=invoice.total)
        )
        db.flush()
        assert orders.stage(order) == "ready_to_ship"

    def test_a_part_paid_invoice_says_what_is_left(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, world)
        receivables.receive(admin, ReceiptDraft(customer_id=world["customer"].id, amount=D("100")))
        db.flush()

        context = DocumentSourceService(db, clock=clock).context_for_invoice(
            admin, invoice.id, DocumentKind.INVOICE, number="INV-TEST-2"
        )

        assert context.totals.paid == D("100")
        assert context.totals.balance_due == invoice.outstanding
        assert context.totals.balance_due < context.totals.grand_total

    def test_a_sales_person_may_not_put_an_invoice_on_paper(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        """Issuing allocates a number and keeps the bytes, so it is a privileged act."""
        invoice = bill_ordered(receivables, admin, world)
        db.flush()
        seller = make_actor(admin.business_id, permissions={"receivable.view"})

        with pytest.raises(PermissionDeniedError):
            DocumentRenderService(db, clock=clock).issue_from_invoice(seller, invoice.id)


class TestWithholdingSuffered:
    """An organisation pays the invoice less the tax it withholds, which becomes a credit
    against our own tax rather than a debt it still owes."""

    def test_the_invoice_shows_the_deduction_and_the_receipt_settles_it(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        from nickland.documents.render import render_html

        invoice = bill_ordered(receivables, admin, world)
        withheld = invoice.withholding_total
        # Seeded at 7.5%, charged on each line's net and kept to the currency.
        assert withheld > D("0")
        assert abs(withheld - money(invoice.net_total * D("0.075"))) <= D("0.02")

        context = DocumentSourceService(db, clock=clock).context_for_invoice(
            admin, invoice.id, DocumentKind.INVOICE, number=invoice.number
        )
        markup = render_html(context)
        assert "Less withholding tax 7.5%" in markup
        assert "Net payable" in markup

        cash = money(invoice.total - withheld)
        receipt = receivables.receive(
            admin,
            ReceiptDraft(customer_id=world["customer"].id, amount=cash, withheld=withheld),
        )
        assert receipt.amount == invoice.total and receipt.withheld == withheld
        assert invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11000") == D("0")
        assert balance(db, clock, admin, "10200") == cash
        assert balance(db, clock, admin, "11300") == withheld
        from nickland.application.services.integrity import IntegrityService

        report = IntegrityService(db, clock=clock).check(admin)
        assert report.whole, report.problems


class TestReceiptDocument:
    """The customer is handed a receipt for what they paid."""

    def test_a_payment_prints_as_a_receipt_under_its_own_number(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        from nickland.documents.render import render_html
        from nickland.documents.service import DocumentRenderService

        invoice = bill_ordered(receivables, admin, waived)
        cash = money(invoice.total - invoice.withholding_unbilled)
        receipt = receivables.receive(
            admin,
            ReceiptDraft(customer_id=waived["customer"].id, amount=cash, reference="CHQ 0042"),
        )
        db.flush()
        context = DocumentSourceService(db, clock=clock).context_for_customer_receipt(
            admin, receipt.id
        )
        assert context.kind is DocumentKind.RECEIPT
        order = db.get(SalesOrder, invoice.sales_order_fk)
        assert order is not None
        assert [line.name for line in context.lines] == [f"Payment for order {order.number}"]
        assert context.totals.grand_total == cash
        assert ("Reference", "CHQ 0042") in context.terms
        assert any(label == "Tax withheld by customer" for label, _ in context.terms)
        markup = render_html(context)
        assert f"Payment for order {order.number}" in markup
        assert '<h2 class="title">Payment Receipt</h2>' in markup

        documents = DocumentRenderService(db, clock=clock)
        issued = documents.issue_for_customer_receipt(admin, receipt.id)
        assert issued.number == receipt.number
        assert issued.content[:4] == b"%PDF"
        # Asked again, the copy the customer was handed.
        assert documents.issue_for_customer_receipt(admin, receipt.id).id == issued.id

    def test_money_left_on_account_is_receipted_too(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=world["customer"].id, amount=D("250"))
        )
        db.flush()
        context = DocumentSourceService(db, clock=clock).context_for_customer_receipt(
            admin, receipt.id
        )
        assert [(line.name, line.line_total) for line in context.lines] == [
            ("Paid on account", D("250"))
        ]

    def test_withholding_left_on_account_is_not_counted_as_cash(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        receipt = receivables.receive(
            admin,
            ReceiptDraft(customer_id=world["customer"].id, amount=D("250"), withheld=D("10")),
        )
        db.flush()
        context = DocumentSourceService(db, clock=clock).context_for_customer_receipt(
            admin, receipt.id
        )
        assert [(line.name, line.line_total) for line in context.lines] == [
            ("Paid on account", D("250"))
        ]
        assert context.totals.grand_total == D("250")


class TestWithholdingNotApplied:
    """A quotation sent with the withholding switched off: the customer deducts it all the
    same, so the payment comes short by it, and the shortfall is the tax withheld rather
    than a debt still owed."""

    def test_the_invoice_expects_the_deduction_without_showing_it(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        from nickland.documents.render import render_html

        invoice = bill_ordered(receivables, admin, waived)
        assert invoice.withholding_total == D("0")
        assert abs(invoice.withholding_unbilled - money(invoice.net_total * D("0.075"))) <= D(
            "0.02"
        )
        assert invoice.withholding_expected == invoice.withholding_unbilled
        context = DocumentSourceService(db, clock=clock).context_for_invoice(
            admin, invoice.id, DocumentKind.INVOICE, number=invoice.number
        )
        markup = render_html(context)
        assert "Less withholding tax" not in markup
        assert "Net payable" not in markup

    def test_a_payment_short_by_the_withholding_settles_the_invoice(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        withheld = invoice.withholding_unbilled
        cash = money(invoice.total - withheld)
        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=waived["customer"].id, amount=cash)
        )
        assert receipt.withheld == withheld and receipt.amount == invoice.total
        assert receipt.allocations[0].withheld == withheld
        assert invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11000") == D("0")
        assert balance(db, clock, admin, "10200") == cash
        assert balance(db, clock, admin, "11300") == withheld
        assert receivables.withholding_due(invoice) == D("0")

    def test_a_payment_in_full_is_not_taken_for_withholding(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=waived["customer"].id, amount=invoice.total)
        )
        assert receipt.withheld == D("0") and receipt.unapplied == D("0")
        assert invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11300") == D("0")

    def test_a_shortfall_beyond_the_withholding_stays_owed(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        cash = money(invoice.total - invoice.withholding_unbilled - D("10"))
        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=waived["customer"].id, amount=cash)
        )
        assert receipt.withheld == D("0")
        assert invoice.outstanding == money(invoice.withholding_unbilled + D("10"))
        assert balance(db, clock, admin, "11300") == D("0")

    def test_part_payments_leave_the_withholding_to_the_last(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        withheld = invoice.withholding_unbilled
        first = money((invoice.total - withheld) / 2)
        receivables.receive(admin, ReceiptDraft(customer_id=waived["customer"].id, amount=first))
        assert invoice.state == InvoiceState.PART_SETTLED
        assert balance(db, clock, admin, "11300") == D("0")
        last = money(invoice.total - withheld - first)
        receipt = receivables.receive(
            admin, ReceiptDraft(customer_id=waived["customer"].id, amount=last)
        )
        assert receipt.withheld == withheld
        assert invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11300") == withheld

    def test_stating_no_withholding_keeps_the_shortfall_owed(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        cash = money(invoice.total - invoice.withholding_unbilled)
        receivables.receive(
            admin, ReceiptDraft(customer_id=waived["customer"].id, amount=cash, withheld=D("0"))
        )
        assert invoice.outstanding == invoice.withholding_unbilled
        assert balance(db, clock, admin, "11300") == D("0")

    def test_a_pro_forma_paid_less_its_withholding_settles_on_invoicing(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        order = waived["order"]
        orders = SalesOrderService(db, clock=clock)
        expected = order.withholding_expected
        assert expected > D("0")
        before = orders.settlement(order)
        assert before.withholding == expected
        cash = money(order.total_payable - expected)
        receivables.take_deposit(
            admin,
            DepositDraft(customer_id=waived["customer"].id, amount=cash, sales_order_id=order.id),
        )
        assert orders.settlement(order).withholding == expected

        invoice = bill_ordered(receivables, admin, waived)
        assert invoice.withholding_expected == expected
        assert invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11000") == D("0")
        assert balance(db, clock, admin, "11300") == expected
        assert orders.settlement(order).withholding == D("0")
        from nickland.application.services.integrity import IntegrityService

        report = IntegrityService(db, clock=clock).check(admin)
        assert report.whole, report.problems

    def test_an_applied_withholding_is_expected_on_the_order_too(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        world: dict,
    ) -> None:
        order = world["order"]
        invoice = bill_ordered(receivables, admin, world)
        assert invoice.withholding_unbilled == D("0")
        assert order.withholding_expected == invoice.withholding_total

    def test_an_allocated_part_payment_is_cash_alone(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        with pytest.raises(ConflictError):
            receivables.receive(
                admin,
                ReceiptDraft(
                    customer_id=waived["customer"].id,
                    amount=D("45"),
                    allocations=[(invoice.id, D("50"))],
                ),
            )
        db.rollback()

    def test_an_allocation_that_settles_takes_the_shortfall_as_withheld(
        self,
        db: Session,
        clock: FixedClock,
        receivables: ReceivablesService,
        admin: Actor,
        waived: dict,
    ) -> None:
        invoice = bill_ordered(receivables, admin, waived)
        withheld = invoice.withholding_unbilled
        receipt = receivables.receive(
            admin,
            ReceiptDraft(
                customer_id=waived["customer"].id,
                amount=money(invoice.total - withheld),
                allocations=[(invoice.id, invoice.total)],
            ),
        )
        assert receipt.withheld == withheld
        assert invoice.state == InvoiceState.SETTLED
        assert balance(db, clock, admin, "11300") == withheld
