"""Building a document context from a source transaction.

PRD §6.6 requires a document to be issued *from a transaction*, not typed afresh: the
pro forma a customer receives carries the figures that were quoted, and typing them
again would be the one place the two could disagree.

The figures come through the quotation service's own customer-facing projection rather
than off the line rows. That keeps the disclosure boundary in one place: a figure
becomes printable because PRD §14 says it is disclosable, not because this module
happened to read the column. A supplier cost cannot reach a page through here, because
it is never handed to here.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from nickland.application.context import AnyActor
from nickland.application.services.documents import DocumentRecordService
from nickland.application.services.quotations import QuotationService
from nickland.application.services.receivables import ReceivablesService
from nickland.domain.documents import (
    DocumentContext,
    DocumentKind,
    Line,
    Party,
    TaxComponent,
    Totals,
    amount_in_words,
)
from nickland.domain.errors import ConflictError, NotFoundError
from nickland.domain.money import ZERO, money
from nickland.domain.pricing import InstalmentFrequency, QuotationState
from nickland.persistence.catalogue_models import Product
from nickland.persistence.finance_models import CustomerReceipt, FinancialAccount, SalesInvoice
from nickland.persistence.models import Business, Contact
from nickland.persistence.models import Party as PartyRow
from nickland.persistence.order_models import PurchaseOrder
from nickland.persistence.pricing_models import Quotation
from nickland.persistence.tax_models import TaxRule, TaxRuleVersion
from nickland.platform.clock import Clock, SystemClock

ISSUABLE_STATES = frozenset(
    {
        QuotationState.ISSUED.value,
        QuotationState.ACCEPTED.value,
        QuotationState.EXPIRED.value,
        QuotationState.SUPERSEDED.value,
    }
)
"""The states from which a quotation may be put on paper.

A draft may be previewed but not issued: a document carries a number from the
numbering sequence and the stored bytes become the customer's copy, and handing one
out before the offer has been approved would make the approval decorative. An expired
or superseded quotation may still be reprinted, because the customer may have asked
for the copy they already hold.
"""

FREQUENCY_LABELS = {
    InstalmentFrequency.WEEKLY: "Weekly",
    InstalmentFrequency.FORTNIGHTLY: "Fortnightly",
    InstalmentFrequency.MONTHLY: "Monthly",
    InstalmentFrequency.QUARTERLY: "Quarterly",
}


class DocumentSourceService:
    """Assembles the context a renderer needs from the record it is issued against."""

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._records = DocumentRecordService(session, clock=self._clock)
        self._quotations = QuotationService(session, clock=self._clock)
        self._receivables = ReceivablesService(session, clock=self._clock)

    def quotation_of(self, actor: AnyActor, quotation_id: uuid.UUID) -> Quotation:
        """The quotation itself, for a caller that needs its customer or its state."""
        return self._quotations.require(actor, quotation_id)

    def context_for_quotation(
        self,
        actor: AnyActor,
        quotation_id: uuid.UUID,
        kind: DocumentKind,
        *,
        number: str,
        issuable_only: bool = True,
    ) -> DocumentContext:
        """The quotation as a document, at the figures that were quoted.

        ``issuable_only`` is relaxed for a preview, which may be drawn from a draft:
        a preview takes no number and keeps no bytes, so the reason a draft cannot be
        issued does not apply to looking at it.
        """
        quotation = self._quotations.require(actor, quotation_id)
        if issuable_only and quotation.state not in ISSUABLE_STATES:
            raise ConflictError(
                f"This quotation is {quotation.state.replace('_', ' ')}. A document is "
                "issued once the offer has been issued to the customer; until then the "
                "preview shows what it will look like.",
                state=quotation.state,
            )

        offer = self._quotations.offer(actor, quotation_id)
        business = self._db.get(Business, quotation.business_id)
        customer = self._party(quotation.customer_fk, quotation.contact_fk)

        catalogue = self._skus(quotation)
        lines = [self._line(row, catalogue) for row in offer["lines"]]
        units = sum((line.quantity for line in lines), Decimal("0"))
        grand = money(offer["total_payable"])
        tax = money(offer["tax_total"])

        return DocumentContext(
            kind=kind,
            number=number,
            issued_on=quotation.quoted_on,
            issuer=self._records.issuer_for(quotation.business_id),
            currency_code=quotation.currency_code,
            currency_symbol=business.currency_symbol if business else "GH₵",
            currency_precision=business.currency_precision if business else 2,
            bill_to=customer,
            ship_to=customer,
            valid_until=quotation.valid_until,
            customer_reference=quotation.customer_reference,
            our_reference=self._our_reference(quotation.number, quotation.revision),
            prepared_by=actor.full_name,
            lines=lines,
            totals=Totals(
                total_units=units,
                subtotal=money(offer["net_total"] + offer["discount_total"]),
                discount=money(offer["discount_total"]),
                other_charges=money(offer["finance_charge_total"]),
                tax=tax,
                grand_total=grand,
                amount_in_words=amount_in_words(grand),
                withholding=money(offer["withholding_total"]),
                withholding_rate=self._single(
                    set(self._quotations._withholding_rates(actor, quotation).values())
                ),
                # No tax summary. The quotation stores one tax total, not the
                # components behind it, and dividing that total by the basis to
                # recover a rate would print a rate nobody charged: a line taxed at
                # fifteen per cent beside one that is zero-rated averages to a figure
                # that appears on no rule. The breakdown arrives when the tax engine's
                # per-line components are kept on the quotation.
            ),
            terms=self._terms(quotation, offer),
            notes=[part for part in (quotation.notes,) if part],
        )

    def invoice_of(self, actor: AnyActor, invoice_id: uuid.UUID) -> SalesInvoice:
        """The invoice itself, for a caller that needs its customer."""
        return self._receivables.require_invoice(actor, invoice_id)

    def context_for_invoice(
        self,
        actor: AnyActor,
        invoice_id: uuid.UUID,
        kind: DocumentKind,
        *,
        number: str,
    ) -> DocumentContext:
        """A sales invoice as a document, at the figures that were posted.

        Every figure is read off the invoice. It was computed by the tax engine when
        the invoice was raised and posted to the ledger at those amounts, so a page
        that recomputed anything could disagree with the accounts. Amounts received
        and outstanding are shown: the customer's copy is the record they pay against.
        """
        invoice = self._receivables.require_invoice(actor, invoice_id)
        business = self._db.get(Business, invoice.business_id)
        customer = self._party(invoice.customer_fk, None)
        catalogue = self._invoice_skus(invoice)
        lines = [
            Line(
                sku=catalogue.get(row.product_fk, "") if row.product_fk else "",
                name=row.description,
                quantity=money(row.quantity),
                unit_price=money(row.unit_price),
                line_total=money(row.net),
            )
            for row in invoice.lines
        ]
        units = sum((line.quantity for line in lines), Decimal("0"))
        grand = money(invoice.total)

        return DocumentContext(
            kind=kind,
            number=number,
            issued_on=invoice.issued_on,
            issuer=self._records.issuer_for(invoice.business_id),
            currency_code=invoice.currency_code,
            currency_symbol=business.currency_symbol if business else "GH₵",
            currency_precision=business.currency_precision if business else 2,
            bill_to=customer,
            ship_to=customer,
            due_on=invoice.due_on,
            customer_reference=invoice.customer_reference,
            our_reference=invoice.number,
            prepared_by=actor.full_name,
            lines=lines,
            totals=Totals(
                total_units=units,
                subtotal=money(invoice.net_total),
                tax=money(invoice.tax_total),
                grand_total=grand,
                paid=money(invoice.amount_received),
                balance_due=money(invoice.outstanding),
                amount_in_words=amount_in_words(grand),
                components=self._tax_components(invoice),
                withholding=money(invoice.withholding_total),
                withholding_rate=self._single(self._withheld_rates(invoice)),
            ),
            terms=[("Payment due", _on(invoice.due_on))],
            notes=[part for part in (invoice.notes,) if part],
        )

    def customer_receipt_of(self, actor: AnyActor, receipt_id: uuid.UUID) -> CustomerReceipt:
        actor.require_any("receivable.view", "receipt.manage")
        receipt = self._db.get(CustomerReceipt, receipt_id)
        if receipt is None or receipt.business_id != actor.business_id:
            raise NotFoundError("Receipt not found.")
        return receipt

    def context_for_customer_receipt(
        self, actor: AnyActor, receipt_id: uuid.UUID
    ) -> DocumentContext:
        """Money received from a customer, as the receipt they are handed: one line for
        each invoice it settled, and what is left on their account."""
        receipt = self.customer_receipt_of(actor, receipt_id)
        business = self._db.get(Business, receipt.business_id)
        lines: list[Line] = []
        for allocation in receipt.allocations:
            invoice = self._db.get(SalesInvoice, allocation.invoice_fk)
            paid = money(allocation.amount - allocation.withheld)
            if paid <= ZERO:
                continue
            lines.append(
                Line(
                    sku="",
                    name=f"Payment against invoice {invoice.number if invoice else ''}".strip(),
                    quantity=Decimal("1"),
                    unit_price=paid,
                    line_total=paid,
                )
            )
        # What is unapplied holds any withholding not yet set against an invoice as well
        # as cash; only the cash was paid on account.
        withheld_unapplied = receipt.withheld - sum(
            (allocation.withheld for allocation in receipt.allocations), ZERO
        )
        on_account = money(receipt.unapplied - max(withheld_unapplied, ZERO))
        if on_account > ZERO:
            lines.append(
                Line(
                    sku="",
                    name="Paid on account",
                    quantity=Decimal("1"),
                    unit_price=on_account,
                    line_total=on_account,
                )
            )
        received = money(receipt.amount - receipt.withheld)
        if received <= ZERO:
            # Nothing came in but the customer's withholding: the receipt records that.
            received = money(receipt.amount)
            for allocation in receipt.allocations:
                invoice = self._db.get(SalesInvoice, allocation.invoice_fk)
                lines.append(
                    Line(
                        sku="",
                        name="Tax withheld against invoice " + (invoice.number if invoice else ""),
                        quantity=Decimal("1"),
                        unit_price=money(allocation.withheld),
                        line_total=money(allocation.withheld),
                    )
                )
        account = self._db.get(FinancialAccount, receipt.financial_account_fk)
        terms = [("Received on", _on(receipt.received_on))]
        if account is not None:
            terms.append(("Paid into", account.name))
        if receipt.reference:
            terms.append(("Reference", receipt.reference))
        if receipt.withheld > ZERO:
            symbol = business.currency_symbol if business else "GH₵"
            places = business.currency_precision if business else 2
            terms.append(("Tax withheld by customer", f"{symbol}{receipt.withheld:,.{places}f}"))
        return DocumentContext(
            kind=DocumentKind.RECEIPT,
            heading="Payment Receipt",
            number=receipt.number,
            issued_on=receipt.received_on,
            issuer=self._records.issuer_for(receipt.business_id),
            currency_code=business.base_currency if business else "GHS",
            currency_symbol=business.currency_symbol if business else "GH₵",
            currency_precision=business.currency_precision if business else 2,
            bill_to=self._party(receipt.customer_fk, None),
            customer_reference=receipt.reference,
            prepared_by=actor.full_name,
            lines=lines,
            totals=Totals(
                total_units=Decimal(len(lines)),
                subtotal=received,
                grand_total=received,
                amount_in_words=amount_in_words(received),
            ),
            terms=terms,
            notes=[part for part in (receipt.notes,) if part],
        )

    def purchase_order_of(self, actor: AnyActor, order_id: uuid.UUID) -> PurchaseOrder:
        """The purchase order itself, issued: a draft has no number to print."""
        actor.require("purchase_order.view")
        order = self._db.get(PurchaseOrder, order_id)
        if order is None or order.business_id != actor.business_id:
            raise NotFoundError("Purchase order not found.")
        if order.number is None or order.state in {"draft", "approved", "cancelled"}:
            raise ConflictError(
                "Only an issued purchase order is sent to the supplier. Issue it first."
            )
        return order

    def context_for_purchase_order(
        self, actor: AnyActor, order_id: uuid.UUID, kind: DocumentKind
    ) -> DocumentContext:
        """A purchase order as the supplier receives it, under its own number.

        The order was numbered when it was issued, so the page carries that number
        rather than a second one: the supplier quotes it on their invoice and the two
        must match. The customer the goods are for is not named; a supplier who sees
        who the end buyer is can sell to them direct.
        """
        order = self.purchase_order_of(actor, order_id)
        business = self._db.get(Business, order.business_id)
        issuer = self._records.issuer_for(order.business_id)
        product_ids = {line.product_fk for line in order.lines if line.product_fk is not None}
        skus = (
            {
                row.id: row.sku
                for row in self._db.scalars(select(Product).where(Product.id.in_(product_ids)))
            }
            if product_ids
            else {}
        )
        lines = [
            Line(
                sku=skus.get(line.product_fk, "") if line.product_fk else "",
                name=line.description,
                quantity=money(line.quantity_ordered),
                unit_price=money(line.unit_cost),
                line_total=money(line.line_total),
            )
            for line in sorted(order.lines, key=lambda row: row.position)
        ]
        grand = money(order.total)
        terms: list[tuple[str, str]] = []
        if order.expected_on is not None:
            terms.append(("Deliver by", _on(order.expected_on)))
        return DocumentContext(
            kind=kind,
            number=order.number or "",
            issued_on=order.ordered_on,
            issuer=issuer,
            currency_code=order.currency_code,
            currency_symbol=business.currency_symbol if business else "GH₵",
            currency_precision=business.currency_precision if business else 2,
            bill_to=self._party(order.supplier_fk, None),
            ship_to=Party(
                name=issuer.name,
                address_lines=issuer.branch_address_lines or issuer.address_lines,
                telephone=issuer.telephone,
            ),
            customer_reference=order.supplier_reference,
            our_reference=order.number,
            prepared_by=actor.full_name,
            lines=lines,
            totals=Totals(
                total_units=sum((line.quantity for line in lines), Decimal("0")),
                subtotal=money(order.net_total),
                tax=money(order.tax_total),
                grand_total=grand,
                amount_in_words=amount_in_words(grand),
            ),
            terms=terms,
            notes=[part for part in (order.notes,) if part],
        )

    # -- pieces -----------------------------------------------------------------------

    def _invoice_skus(self, invoice: SalesInvoice) -> dict[uuid.UUID, str]:
        """The catalogue code for each invoiced product that has one."""
        product_ids = {row.product_fk for row in invoice.lines if row.product_fk is not None}
        if not product_ids:
            return {}
        rows = self._db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
        return {row.id: row.sku for row in rows}

    @staticmethod
    def _single(rates: set[Decimal]) -> Decimal | None:
        """The one rate, where every line was withheld at it; otherwise none is printed."""
        return next(iter(rates)) if len(rates) == 1 else None

    def _withheld_rates(self, invoice: SalesInvoice) -> set[Decimal]:
        from nickland.persistence.tax_models import TaxAssessment

        return set(
            self._db.scalars(
                select(TaxAssessment.rate).where(
                    TaxAssessment.business_id == invoice.business_id,
                    TaxAssessment.source_type == "sales_invoice",
                    TaxAssessment.source_id == invoice.id,
                    TaxAssessment.is_withheld.is_(True),
                    TaxAssessment.amount > 0,
                )
            )
        )

    def _tax_components(self, invoice: SalesInvoice) -> tuple[TaxComponent, ...]:
        """The tax summary, assembled from what each line recorded.

        The engine kept each component by name against each line, so the summary is a
        sum of amounts under one name and never a rate recovered by division: a rate
        divided back out of a mixed total is a rate nobody was charged. A component
        whose name the line did not record is left out rather than guessed at.
        """
        gathered: dict[str, tuple[Decimal, Decimal]] = {}
        for row in invoice.lines:
            for name, amount in (row.tax_breakdown or {}).items():
                basis, total = gathered.get(name, (ZERO, ZERO))
                gathered[name] = (basis + money(row.net), total + money(amount))
        components: list[TaxComponent] = []
        for code, (base, charged) in sorted(gathered.items()):
            label, rate = self._tax_rule(invoice.business_id, code, invoice.issued_on)
            components.append(TaxComponent(name=label, rate=rate, basis=base, amount=charged))
        return tuple(components)

    def _tax_rule(self, business_id: uuid.UUID, code: str, on: date) -> tuple[str, Decimal]:
        """The tax's own name, and the percentage in force on the day, for its label.

        The amount is never derived from this rate; it is what the lines recorded. A rule
        no longer on file, or one charged by another method, keeps its code and no rate.
        """
        rule = self._db.scalar(
            select(TaxRule).where(TaxRule.business_id == business_id, TaxRule.code == code)
        )
        if rule is None:
            return code, ZERO
        version = self._db.scalar(
            select(TaxRuleVersion).where(
                TaxRuleVersion.rule_fk == rule.id,
                TaxRuleVersion.effective_from <= on,
                (TaxRuleVersion.effective_to.is_(None)) | (TaxRuleVersion.effective_to >= on),
            )
        )
        if version is None or version.method != "percentage":
            return rule.name, ZERO
        return rule.name, version.rate

    def _skus(self, quotation: Quotation) -> dict[int, str]:
        """The catalogue reference for each line that has one, by position.

        A line quoted against a product shows the customer the code they will order
        against. A line typed in free text shows nothing, rather than a row number
        dressed up as a reference.
        """
        product_ids = {
            line.position: line.product_fk
            for line in quotation.lines
            if line.product_fk is not None
        }
        if not product_ids:
            return {}
        rows = self._db.scalars(
            select(Product).where(Product.id.in_(set(product_ids.values())))
        ).all()
        by_id = {row.id: row.sku for row in rows}
        return {
            position: by_id[product_id]
            for position, product_id in product_ids.items()
            if product_id in by_id
        }

    def _line(self, row: dict[str, Any], catalogue: dict[int, str]) -> Line:
        """One table row, from the disclosed figures only.

        The unit price, not the list price: the page shows what is being charged, and
        a list price beside it would invite the question of which one the customer is
        paying. The amount is the line's net price rather than what it will cost with
        tax, so the column adds up to the subtotal printed beneath it.
        """
        position = int(row["position"])
        return Line(
            sku=catalogue.get(position, ""),
            name=str(row["description"]),
            quantity=money(row["quantity"]),
            unit_price=money(row["unit_price"]),
            line_total=money(row["net_price"]),
            note=row.get("specification"),
        )

    def party_block(self, customer_id: uuid.UUID, contact_id: uuid.UUID | None = None) -> Party:
        """A customer as a bill-to or ship-to block, for any document source."""
        return self._party(customer_id, contact_id)

    def _party(self, customer_id: uuid.UUID, contact_id: uuid.UUID | None) -> Party:
        party = self._db.get(PartyRow, customer_id)
        if party is None:
            raise NotFoundError("The customer on this record no longer exists.")
        address = party.address
        lines = address.lines() if address is not None else ()
        contact = self._db.get(Contact, contact_id) if contact_id else None
        return Party(
            name=party.name,
            reference=party.code,
            address_lines=lines,
            telephone=party.telephone,
            email=party.email,
            tax_identifier=party.tax_identifier,
            attention=contact.name if contact else None,
        )

    def _our_reference(self, number: str, revision: int) -> str:
        return number if revision <= 1 else f"{number} rev {revision}"

    def _terms(self, quotation: Any, offer: dict[str, Any]) -> list[tuple[str, str]]:
        """The terms block: the quotation's own text, plus what the plan commits to."""
        terms: list[tuple[str, str]] = []
        if quotation.valid_until:
            terms.append(("Quote validity", _on(quotation.valid_until)))
        if quotation.payment_plan == "instalment":
            frequency = (
                FREQUENCY_LABELS.get(InstalmentFrequency(quotation.instalment_frequency), "Monthly")
                if quotation.instalment_frequency
                else "Monthly"
            )
            instalments = len(offer.get("schedule") or ())
            terms.append(("Payment", f"{frequency}, {instalments} instalments"))
            if quotation.first_instalment_on:
                terms.append(("First instalment", _on(quotation.first_instalment_on)))
        else:
            terms.append(("Payment", "Due on acceptance"))
        if quotation.terms:
            terms.append(("Terms", quotation.terms))
        return terms


def _on(when: date) -> str:
    """The short form the rest of the document uses, which also fits the terms column."""
    return when.strftime("%d %b %Y")
