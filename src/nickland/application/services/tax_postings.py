"""Tax on a sale, evaluated line by line and posted rule by rule.

Shared by the register and by invoicing, so a sale taxes the same way whichever door it
comes through: each line's net is evaluated by the tax engine for the customer's
treatment, each charged rule is rounded to the currency, and each rule posts to its own
liability account on its authority's subledger.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from nickland.application.context import SystemActor
from nickland.application.services.taxation import TaxableLine, TaxContext, TaxService
from nickland.domain.errors import ConflictError
from nickland.domain.ledger import EntryLine, Side, SubledgerKind
from nickland.domain.money import ZERO, money, present
from nickland.domain.parties import withholds
from nickland.domain.taxation import TaxTreatment
from nickland.persistence.catalogue_models import Party, Product
from nickland.persistence.tax_models import TaxRule
from nickland.platform.clock import Clock


@dataclass(frozen=True, slots=True)
class SaleLine:
    reference: str
    net: Decimal
    quantity: Decimal
    product_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class LineTax:
    total: Decimal
    breakdown: dict[str, str]
    withheld: Decimal = ZERO
    """What the customer will withhold from this line and remit for us."""
    unbilled: Decimal = ZERO
    """What the customer will withhold all the same under a rule switched off for the
    document: not priced in, but deducted at payment, so the payment comes short by it."""

    @property
    def deducted(self) -> Decimal:
        """Everything the customer takes off this line when paying."""
        return money(self.withheld + self.unbilled)


def tax_sale(
    db: DbSession,
    clock: Clock,
    business_id: uuid.UUID,
    lines: list[SaleLine],
    *,
    customer_id: uuid.UUID | None,
    transaction_kind: str,
    on: date,
    currency_code: str,
    precision: int,
    record_as: tuple[str, uuid.UUID] | None = None,
    excluded_rules: frozenset[str] | list[str] | None = None,
) -> dict[str, LineTax]:
    """Each line's charged tax, by line reference. With ``record_as``, the evaluation is
    also recorded against that source."""
    actor = SystemActor(business_id=business_id, reason="Sales tax evaluation")
    party = db.get(Party, customer_id) if customer_id else None
    taxable = []
    for line in lines:
        product = db.get(Product, line.product_id) if line.product_id else None
        taxable.append(
            TaxableLine(
                reference=line.reference,
                net=line.net,
                quantity=line.quantity,
                product_tax_code=product.tax_code if product else None,
                product_category=str(product.category_fk)
                if product and product.category_fk
                else None,
                item_class=product.item_class if product else None,
                product_id=line.product_id,
            )
        )
    context = TaxContext(
        transaction_kind=transaction_kind,
        on=on,
        direction="sales",
        party_id=customer_id,
        party_tax_treatment=party.tax_treatment if party else None,
        party_tax_identifier=party.tax_identifier if party else None,
        party_is_withholding_agent=(
            withholds(party.party_type, party.tax_treatment) if party else False
        ),
        currency_code=currency_code,
        excluded_rules=frozenset(excluded_rules or ()),
    )
    service = TaxService(db, clock=clock)
    evaluation = service.evaluate(actor, taxable, context)
    if record_as is not None:
        service.record(actor, evaluation, source_type=record_as[0], source_id=record_as[1])
    # A withholding rule switched off for the document still binds the customer, who
    # deducts it when paying: asked of the engine again with it back on.
    unbilled: dict[str, Decimal] = {}
    waived = _withholding_rules(db, business_id, context.excluded_rules)
    if waived:
        again = service.evaluate(
            actor, taxable, replace(context, excluded_rules=context.excluded_rules - waived)
        )
        for assessed in again.lines:
            unbilled[assessed.line_reference] = money(
                sum(
                    (
                        present(item.amount, precision)
                        for item in assessed.assessments
                        if item.is_charged
                        and item.treatment is TaxTreatment.WITHHELD
                        and item.rule_code in waived
                    ),
                    ZERO,
                )
            )
    result: dict[str, LineTax] = {}
    for assessed in evaluation.lines:
        breakdown: dict[str, str] = {}
        total = ZERO
        withheld = ZERO
        for item in assessed.assessments:
            if item.is_charged and item.treatment is TaxTreatment.WITHHELD:
                withheld = money(withheld + present(item.amount, precision))
            elif item.is_charged:
                amount = present(item.amount, precision)
                breakdown[item.rule_code] = str(amount)
                total = money(total + amount)
        result[assessed.line_reference] = LineTax(
            total=total,
            breakdown=breakdown,
            withheld=withheld,
            unbilled=unbilled.get(assessed.line_reference, ZERO),
        )
    return result


def _withholding_rules(
    db: DbSession, business_id: uuid.UUID, codes: frozenset[str]
) -> frozenset[str]:
    """Of the codes given, those of rules the customer withholds."""
    if not codes:
        return frozenset()
    return frozenset(
        db.scalars(
            select(TaxRule.code).where(
                TaxRule.business_id == business_id,
                TaxRule.code.in_(sorted(codes)),
                TaxRule.treatment == TaxTreatment.WITHHELD.value,
            )
        ).all()
    )


def tax_entry_lines(
    db: DbSession, business_id: uuid.UUID, totals: dict[str, Decimal], side: Side
) -> list[EntryLine]:
    """One line per rule, to the rule's liability account on its authority's subledger."""
    lines: list[EntryLine] = []
    for code, amount in sorted(totals.items()):
        if amount <= ZERO:
            continue
        rule = db.scalar(
            select(TaxRule).where(TaxRule.business_id == business_id, TaxRule.code == code)
        )
        if rule is None or not rule.liability_account_code:
            raise ConflictError(
                f"Tax rule {code} names no liability account to post the tax to. Configure "
                "it under Taxation."
            )
        lines.append(
            EntryLine(
                account_code=rule.liability_account_code,
                side=side,
                amount=amount,
                narration=rule.name,
                party_id=rule.authority_fk,
                subledger=SubledgerKind.AUTHORITY if rule.authority_fk else None,
            )
        )
    return lines


def by_rule(breakdowns: list[dict[str, str] | None]) -> dict[str, Decimal]:
    """Sum per-line breakdowns into totals per rule."""
    totals: dict[str, Decimal] = {}
    for breakdown in breakdowns:
        for code, amount in (breakdown or {}).items():
            totals[code] = money(totals.get(code, ZERO) + Decimal(str(amount)))
    return totals
