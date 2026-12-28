"""Document types, their templates, and the record of what was issued.

The twelve default types of PRD §6.6 are seeded at provisioning so that an
installation can print from its first day. Each carries one published template
version; the designer of Phase 6 edits the same stored definition.

This service keeps records. It does not render: the renderer lives in the
``documents`` layer, which sits above this one in the dependency order, so a service
here that called it would have the architecture upside down. The rendering service
there composes the two — it renders, then asks this one to record what it produced.
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor
from nickland.domain.documents import (
    BankAccount,
    Classification,
    DocumentContext,
    DocumentKind,
    Issuer,
    Line,
    PageFormat,
    Party,
    TaxComponent,
    TemplateOptions,
    Totals,
    amount_in_words,
    validate_document_number,
)
from nickland.domain.errors import ConflictError, NotFoundError, ValidationError
from nickland.domain.money import money
from nickland.domain.templates import default_definition
from nickland.persistence.document_models import (
    DocumentAcknowledgement,
    DocumentTemplate,
    DocumentType,
    IssuedDocument,
)
from nickland.persistence.models import Address, Branch, Business
from nickland.platform.clock import Clock, SystemClock
from nickland.platform.frozen import resource_root

MARK_PATH = resource_root() / "ui" / "public" / "mark.svg"
"""The product mark, used on a document until the business uploads its own logo."""

ACKNOWLEDGEMENT_KINDS = frozenset({"signature", "scan", "photograph", "verbal"})
"""How proof of receipt was taken.

``verbal`` carries no evidence bytes and is recorded for a delivery confirmed by
telephone. It is admitted because the alternative is the driver inventing a signature.
"""

MAXIMUM_EVIDENCE_BYTES = 2 * 1024 * 1024
"""Two megabytes. A signature is a few kilobytes and a scanned sheet a few hundred."""


@dataclass(frozen=True, slots=True)
class SeededType:
    """A document type that ships."""

    code: str
    name: str
    kind: DocumentKind
    sequence_kind: str | None
    options: TemplateOptions
    order: int


def _terms(*pairs: tuple[str, str]) -> tuple[tuple[str, str], ...]:
    return pairs


TRADING_TERMS = _terms(
    ("Order confirmation", "Confirmed prepayment"),
    ("Quote validity", "30 days from issue"),
    ("Delivery", "Within 28 days of cleared payment"),
    ("Tax", "Exclusive unless stated"),
)

SEEDED_TYPES: tuple[SeededType, ...] = (
    SeededType(
        "pro_forma",
        "Pro forma invoice",
        DocumentKind.PRO_FORMA,
        "pro_forma",
        TemplateOptions(
            terms=TRADING_TERMS,
            notes=("Goods sold are not returnable.",),
            footer_note="This pro forma is not a tax invoice.",
        ),
        10,
    ),
    SeededType(
        "quotation",
        "Quotation",
        DocumentKind.QUOTATION,
        "quotation",
        TemplateOptions(
            show_ship_to=False,
            terms=TRADING_TERMS,
            footer_note="Prices are subject to confirmation at the time of order.",
        ),
        20,
    ),
    SeededType(
        "invoice",
        "Sales invoice",
        DocumentKind.INVOICE,
        "sales_invoice",
        TemplateOptions(
            terms=_terms(("Payment terms", "Due on receipt"), ("Tax", "Exclusive unless stated")),
            footer_note="Please quote the invoice number with your payment.",
        ),
        30,
    ),
    SeededType(
        "receipt",
        "Receipt",
        DocumentKind.RECEIPT,
        "receipt",
        TemplateOptions(
            page=PageFormat.ROLL_80,
            show_ship_to=False,
            show_banking=False,
            show_terms=False,
            show_signatures=False,
            show_index_column=False,
            footer_note="Thank you for your custom.",
        ),
        40,
    ),
    SeededType(
        "waybill",
        "Waybill",
        DocumentKind.WAYBILL,
        "waybill",
        TemplateOptions(
            show_delivery=True,
            show_totals=False,
            show_banking=False,
            show_terms=False,
            show_batch_and_expiry=True,
            footer_note="Goods received in good order and condition.",
        ),
        50,
    ),
    SeededType(
        "delivery_note",
        "Delivery note",
        DocumentKind.DELIVERY_NOTE,
        "delivery_note",
        TemplateOptions(
            show_delivery=True,
            show_totals=False,
            show_banking=False,
            show_terms=False,
            show_batch_and_expiry=True,
        ),
        60,
    ),
    SeededType(
        "packing_list",
        "Packing list",
        DocumentKind.PACKING_LIST,
        "packing_list",
        TemplateOptions(
            show_delivery=True,
            show_totals=False,
            show_banking=False,
            show_terms=False,
            show_batch_and_expiry=True,
        ),
        70,
    ),
    SeededType(
        "pick_list",
        "Pick list",
        DocumentKind.PICK_LIST,
        "pick_list",
        TemplateOptions(
            show_delivery=False,
            show_totals=False,
            show_banking=False,
            show_terms=False,
            show_batch_and_expiry=True,
            footer_note="Pick the earliest expiry first. Record any shortfall before dispatch.",
        ),
        75,
    ),
    SeededType(
        "purchase_order",
        "Purchase order",
        DocumentKind.PURCHASE_ORDER,
        "purchase_order",
        TemplateOptions(
            terms=_terms(
                ("Delivery address", "As shown above"), ("Payment terms", "On agreed terms")
            ),
            footer_note="Our purchase order number must appear on your invoice.",
        ),
        80,
    ),
    SeededType(
        "goods_received_note",
        "Goods received note",
        DocumentKind.GOODS_RECEIVED_NOTE,
        "goods_receipt",
        TemplateOptions(
            show_totals=False,
            show_banking=False,
            show_terms=False,
            show_batch_and_expiry=True,
        ),
        90,
    ),
    SeededType(
        "statement",
        "Statement of account",
        DocumentKind.STATEMENT,
        "statement",
        TemplateOptions(
            show_ship_to=False,
            show_terms=False,
            footer_note="Please advise of any discrepancy within seven days.",
        ),
        100,
    ),
    SeededType(
        "payment_voucher",
        "Payment voucher",
        DocumentKind.PAYMENT_VOUCHER,
        "payment_voucher",
        TemplateOptions(
            show_ship_to=False,
            show_banking=False,
            show_terms=False,
            classification=Classification.INTERNAL,
        ),
        110,
    ),
    SeededType(
        "credit_note",
        "Credit note",
        DocumentKind.CREDIT_NOTE,
        "credit_note",
        TemplateOptions(
            show_ship_to=False,
            terms=_terms(
                ("Treatment", "Applied against the referenced invoice"),
            ),
        ),
        120,
    ),
    SeededType(
        "honour_certificate",
        "Certificate of honour",
        DocumentKind.HONOUR_CERTIFICATE,
        "honour_certificate",
        TemplateOptions(
            show_ship_to=False,
            show_banking=False,
            show_unit_column=False,
            show_discount_column=False,
            classification=Classification.INTERNAL,
        ),
        130,
    ),
)


@dataclass(frozen=True, slots=True)
class HonourLine:
    """One payment made without a receipt."""

    kind: str
    description: str
    payee: str
    paid_on: date | None
    amount: Decimal


def honour_context(
    payments: list[HonourLine],
    *,
    number: str,
    on: date,
    issuer: Issuer,
    business: Business | None,
    prepared_by: str | None,
    order_number: str | None,
    watermark: str | None = None,
) -> DocumentContext:
    """A certificate of honour: whoever spent the money certifies what was paid, to whom
    and for what, where nobody could give a receipt for it."""
    total = money(sum((item.amount for item in payments), Decimal(0)))
    return DocumentContext(
        kind=DocumentKind.HONOUR_CERTIFICATE,
        number=number,
        issued_on=on,
        issuer=issuer,
        currency_code=business.base_currency if business else "GHS",
        currency_symbol=business.currency_symbol if business else "GH₵",
        currency_precision=business.currency_precision if business else 2,
        order_reference=order_number,
        prepared_by=prepared_by,
        lines=[
            Line(
                sku="",
                name=(
                    item.kind
                    if item.description.strip().casefold() in ("", item.kind.casefold())
                    else f"{item.kind}: {item.description}"
                )
                + f". Paid to {item.payee}"
                + (f" on {item.paid_on:%d %B %Y}" if item.paid_on else "")
                + ".",
                quantity=Decimal(1),
                unit_price=item.amount,
                line_total=item.amount,
            )
            for item in payments
        ],
        totals=Totals(
            subtotal=total,
            grand_total=total,
            amount_in_words=amount_in_words(total),
        ),
        notes=[
            "I certify on my honour that the payments listed above were made for the business"
            + (f", for order {order_number}," if order_number else "")
            + " in the amounts shown, and that no receipt could be obtained for them."
        ],
        watermark=watermark,
    )


def options_of(definition: dict[str, Any]) -> TemplateOptions:
    """The option block of a stored template, whichever shape it is in.

    A template written before the designer existed *is* the option block. One written
    since carries the composed structure with the options beside it. Both are read
    here rather than at each call site, because a stored row outlives the code that
    wrote it and the reader is the one that has to cope.
    """
    nested = definition.get("options")
    return TemplateOptions.from_dict(nested if isinstance(nested, dict) else definition)


class DocumentRecordService:
    """Seeds the default types, holds their templates, and records what was issued."""

    __slots__ = ("_audit", "_clock", "_db")

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._audit = AuditRecorder(session, self._clock)

    # ------------------------------------------------------------------- seeding

    def seed(self, business_id: uuid.UUID) -> int:
        """Create any default type the business lacks, each with one published template.

        Additive, so a type introduced by a later release reaches a business provisioned
        before it, and nothing already there is touched.
        """
        present = set(
            self._db.scalars(
                select(DocumentType.code).where(DocumentType.business_id == business_id)
            ).all()
        )
        missing = [seeded for seeded in SEEDED_TYPES if seeded.code not in present]
        if not missing:
            return 0

        now = self._clock.now()
        for seeded in missing:
            document_type = DocumentType(
                business_id=business_id,
                code=seeded.code,
                name=seeded.name,
                kind=seeded.kind.value,
                classification=seeded.options.classification.value,
                sequence_kind=seeded.sequence_kind,
                data_source=seeded.kind.value,
                is_system=True,
                display_order=seeded.order,
            )
            definition = default_definition(
                seeded.kind,
                priced=seeded.options.prices_on(seeded.kind),
                page=seeded.options.page,
                options=seeded.options.as_dict(),
            )
            document_type.templates.append(
                DocumentTemplate(
                    business_id=business_id,
                    version=1,
                    name=f"{seeded.name} — standard",
                    definition=definition.as_dict(),
                    is_published=True,
                    published_at=now,
                )
            )
            self._db.add(document_type)
        self._db.flush()
        return len(missing)

    # -------------------------------------------------------------------- reading

    def types(self, actor: AnyActor, *, include_inactive: bool = False) -> list[DocumentType]:
        actor.require("template.view")
        query = select(DocumentType).where(DocumentType.business_id == _business_of(actor))
        if not include_inactive:
            query = query.where(DocumentType.is_active.is_(True))
        return list(
            self._db.scalars(query.order_by(DocumentType.display_order, DocumentType.name))
            .unique()
            .all()
        )

    def require_type(self, actor: AnyActor, type_id: uuid.UUID) -> DocumentType:
        actor.require("template.view")
        found = self._db.get(DocumentType, type_id)
        if found is None or found.business_id != _business_of(actor):
            raise NotFoundError("Document type not found.")
        return found

    def type_by_code(self, business_id: uuid.UUID, code: str) -> DocumentType | None:
        return self._db.scalar(
            select(DocumentType).where(
                DocumentType.business_id == business_id, DocumentType.code == code
            )
        )

    def published_template(self, document_type: DocumentType) -> DocumentTemplate:
        """The version a document issued now would use."""
        published = [item for item in document_type.templates if item.is_published]
        if not published:
            raise ConflictError(
                f"{document_type.name} has no published template, so nothing can be "
                "issued from it. Publish a version first.",
                code=document_type.code,
            )
        return max(published, key=lambda item: item.version)

    def options_for(self, document_type: DocumentType) -> TemplateOptions:
        return options_of(self.published_template(document_type).definition)

    # ------------------------------------------------------------------- amending

    def amend_template(
        self, actor: AnyActor, type_id: uuid.UUID, changes: dict[str, Any]
    ) -> DocumentTemplate:
        """Publish the next version of a type's template.

        A published version is never edited in place: an issued document names the
        version it used, and that version must still mean what it meant.
        """
        actor.require("template.manage")
        document_type = self.require_type(actor, type_id)
        current = self.published_template(document_type)
        # ``changes`` are option-level: the designer of Phase 6 writes the structure,
        # and this path remains for the handful of switches that are not structural.
        stored = dict(current.definition)
        merged = {**options_of(stored).as_dict(), **changes}

        # Parsing proves the definition is renderable before it is published.
        options = TemplateOptions.from_dict(merged)
        if (
            document_type.classification == Classification.CUSTOMER_FACING.value
            and options.classification is Classification.INTERNAL
        ):
            raise ValidationError(
                "A customer-facing document type cannot carry an internal template: "
                "internal templates may disclose cost and margin.",
                field="classification",
            )

        now = self._clock.now()
        nxt = DocumentTemplate(
            business_id=document_type.business_id,
            type_fk=document_type.id,
            version=max(item.version for item in document_type.templates) + 1,
            name=current.name,
            definition={**stored, "options": options.as_dict()}
            if "sections" in stored
            else options.as_dict(),
            is_published=True,
            published_at=now,
            published_by_id=actor.user_id,
        )
        current.is_published = False
        document_type.templates.append(nxt)
        self._db.flush()

        self._audit.record(
            actor,
            "document_template_published",
            entity_type="document_template",
            entity_id=nxt.id,
            entity_label=f"{document_type.name} v{nxt.version}",
            before={"version": current.version, "definition": current.definition},
            after={"version": nxt.version, "definition": nxt.definition},
        )
        return nxt

    # -------------------------------------------------------------------- issuing

    def record_issued(
        self,
        actor: AnyActor,
        document_type: DocumentType,
        template: DocumentTemplate,
        context: DocumentContext,
        *,
        content: bytes,
        media_type: str,
        page: PageFormat,
        source_type: str | None = None,
        source_id: uuid.UUID | None = None,
        party_id: uuid.UUID | None = None,
        replacing: IssuedDocument | None = None,
    ) -> IssuedDocument:
        """Keep the bytes that were produced, with their hash.

        The snapshot is what a reprint serves. Re-rendering later could differ — a
        price list moved, a template was amended, an address was corrected — and a
        reprint that differs from the customer's copy is worse than no reprint.

        ``replacing`` is the copy this one replaces after its record was edited: the new
        copy carries the same number, and the earlier one is kept, marked as replaced.
        """
        if replacing is None:
            # A revised copy is part of the edit that made it, which was permitted itself.
            actor.require("document.issue")
        business_id = _business_of(actor)
        number = validate_document_number(context.number)
        if replacing is not None:
            if replacing.number != number or replacing.business_id != business_id:
                raise ConflictError("A revised copy carries the number of the copy it replaces.")
            latest = self._db.scalar(
                select(func.max(IssuedDocument.copy_number)).where(
                    IssuedDocument.business_id == business_id, IssuedDocument.number == number
                )
            )
            context.copy = (latest or 1) + 1
        else:
            duplicate = self._db.scalar(
                select(IssuedDocument.id).where(
                    IssuedDocument.business_id == business_id, IssuedDocument.number == number
                )
            )
            if duplicate is not None:
                raise ConflictError(
                    f"Document {number} has already been issued. A number is never reused.",
                    number=number,
                )

        issued = IssuedDocument(
            business_id=business_id,
            branch_id=actor.branch_id,
            type_fk=document_type.id,
            template_fk=template.id,
            template_version=template.version,
            number=number,
            copy_number=context.copy if replacing is not None else 1,
            kind=document_type.kind,
            issued_on=context.issued_on,
            issued_at=self._clock.now(),
            issued_by_id=actor.user_id,
            source_type=source_type,
            source_id=source_id,
            party_fk=party_id,
            page_format=page.value,
            media_type=media_type,
            content=content,
            content_hash=hashlib.sha256(content).hexdigest(),
            byte_count=len(content),
        )
        self._db.add(issued)
        self._db.flush()
        if replacing is not None:
            replacing.replaced_at = issued.issued_at
            replacing.replaced_by_fk = issued.id
            self._db.flush()

        self._audit.record(
            actor,
            "document_reissued" if replacing is not None else "document_issued",
            entity_type="issued_document",
            entity_id=issued.id,
            entity_label=f"{document_type.name} {number}",
            after={
                "number": number,
                "kind": document_type.kind,
                "template_version": template.version,
                "content_hash": issued.content_hash,
                "bytes": issued.byte_count,
                **(
                    {"copy": issued.copy_number, "replaces": str(replacing.id)} if replacing else {}
                ),
            },
        )
        return issued

    def require_issued(self, actor: AnyActor, document_id: uuid.UUID) -> IssuedDocument:
        """The stored snapshot. A reprint serves this, never a fresh render."""
        actor.require("document.reprint")
        issued = self._db.get(IssuedDocument, document_id)
        if issued is None or issued.business_id != _business_of(actor):
            raise NotFoundError("Issued document not found.")
        return issued

    def issued(
        self,
        actor: AnyActor,
        *,
        kind: str | None = None,
        source_type: str | None = None,
        source_id: uuid.UUID | None = None,
        limit: int = 50,
    ) -> list[IssuedDocument]:
        actor.require("document.view")
        query = select(IssuedDocument).where(IssuedDocument.business_id == _business_of(actor))
        if kind:
            query = query.where(IssuedDocument.kind == kind)
        if source_type:
            query = query.where(IssuedDocument.source_type == source_type)
        if source_id:
            query = query.where(IssuedDocument.source_id == source_id)
        return list(
            self._db.scalars(
                query.order_by(IssuedDocument.issued_at.desc()).limit(max(min(limit, 200), 1))
            ).all()
        )

    # ------------------------------------------------------- proof of receipt

    def acknowledge(
        self,
        actor: AnyActor,
        document_id: uuid.UUID,
        *,
        recipient_name: str,
        recipient_role: str | None = None,
        location: str | None = None,
        comments: str | None = None,
        evidence_kind: str = "signature",
        evidence: bytes | None = None,
        media_type: str | None = None,
        acknowledged_at: datetime | None = None,
    ) -> DocumentAcknowledgement:
        """Record that a document was received, with the evidence. PRD §6.7.

        The timestamp is the installation's clock rather than anything the caller
        supplies, unless a time is passed for a receipt that was collected on paper
        and entered afterwards. The evidence is stored as the bytes that were captured,
        with a hash, and the row is append-only: proof of delivery that could be
        amended afterwards is not proof of anything in the dispute it exists for.
        """
        actor.require("document.acknowledge")
        issued = self._db.get(IssuedDocument, document_id)
        if issued is None or issued.business_id != _business_of(actor):
            raise NotFoundError("Issued document not found.")
        if issued.cancelled_at is not None:
            raise ConflictError(
                f"Document {issued.number} was cancelled, so a receipt cannot be "
                "recorded against it.",
                number=issued.number,
            )

        name = recipient_name.strip()
        if not name:
            raise ValidationError(
                "A receipt needs the name of the person who took it.",
                field="recipient_name",
            )
        if evidence_kind not in ACKNOWLEDGEMENT_KINDS:
            raise ValidationError(
                f"{evidence_kind!r} is not a kind of evidence. Use one of: "
                + ", ".join(sorted(ACKNOWLEDGEMENT_KINDS))
                + ".",
                field="evidence_kind",
            )
        if evidence is not None and len(evidence) > MAXIMUM_EVIDENCE_BYTES:
            raise ValidationError(
                "The evidence is larger than "
                f"{MAXIMUM_EVIDENCE_BYTES // 1024} KB. A signature or a scan of a "
                "signed sheet is well within that; a photograph may need reducing.",
                field="evidence",
            )

        when = acknowledged_at or self._clock.now()
        if when < issued.issued_at:
            raise ValidationError(
                "A document cannot be receipted before it was issued.",
                field="acknowledged_at",
            )

        record = DocumentAcknowledgement(
            business_id=issued.business_id,
            document_fk=issued.id,
            recipient_name=name,
            recipient_role=(recipient_role or "").strip() or None,
            acknowledged_at=when,
            location=(location or "").strip() or None,
            comments=(comments or "").strip() or None,
            evidence_kind=evidence_kind,
            media_type=media_type if evidence else None,
            evidence=evidence,
            evidence_hash=hashlib.sha256(evidence).hexdigest() if evidence else None,
            recorded_by_id=actor.user_id,
        )
        self._db.add(record)
        self._db.flush()

        self._audit.record(
            actor,
            "document_acknowledged",
            entity_type="issued_document",
            entity_id=issued.id,
            entity_label=f"{issued.number} received by {name}",
            after={
                "recipient": name,
                "evidence_kind": evidence_kind,
                "evidence_hash": record.evidence_hash,
                "acknowledged_at": when.isoformat(),
            },
        )
        return record

    def acknowledgements(
        self, actor: AnyActor, document_id: uuid.UUID
    ) -> list[DocumentAcknowledgement]:
        """Every receipt recorded against a document, oldest first.

        More than one is ordinary: a part delivery is signed for as it arrives.
        """
        actor.require("document.view")
        issued = self._db.get(IssuedDocument, document_id)
        if issued is None or issued.business_id != _business_of(actor):
            raise NotFoundError("Issued document not found.")
        return list(
            self._db.scalars(
                select(DocumentAcknowledgement)
                .where(DocumentAcknowledgement.document_fk == issued.id)
                .order_by(DocumentAcknowledgement.acknowledged_at)
            ).all()
        )

    # --------------------------------------------------------------- sample data

    def sample_context(
        self,
        business_id: uuid.UUID,
        kind: DocumentKind,
        *,
        watermark: str | None = None,
        lines_shown: int | None = None,
    ) -> DocumentContext:
        """A representative transaction, with enough lines to exercise pagination.

        PRD §6.6 requires a sample preview. It uses the installation's own identity,
        so what the administrator sees is their letterhead rather than a mock-up of
        somebody else's.
        """
        business = self._db.get(Business, business_id)
        issuer = self._issuer(business)
        customer = Party(
            name="Sample Customer Limited",
            reference="CUST-0001",
            address_lines=("12 Independence Avenue", "Accra", "Ghana"),
            telephone="+233 30 000 0000",
            email="accounts@example.test",
            tax_identifier="C0000000000",
        )

        catalogue = [
            ("GLV-NITRILE-M", "Nitrile examination glove, medium, box of 100", "4", "85.00"),
            ("SYR-5ML", "Disposable syringe 5ml, box of 100", "2", "120.50"),
            ("MSK-N95", "N95 respirator mask", "10", "12.00"),
            ("CT0107B", "Amikacin antimicrobial susceptibility disc 30mcg", "1", "553.28"),
            ("CT0223B", "Amoxycillin antimicrobial susceptibility disc 30mcg", "1", "549.92"),
            ("BPM-AUTO", "Automatic blood pressure monitor, upper arm", "3", "640.00"),
            ("THM-IR", "Infrared forehead thermometer", "5", "210.00"),
            ("GAU-10", "Sterile gauze swab 10cm, pack of 50", "8", "46.75"),
        ]
        lines: list[Line] = []
        for sku, name, quantity, price in catalogue[:lines_shown]:
            count = Decimal(quantity)
            unit_price = Decimal(price)
            lines.append(
                Line(
                    sku=sku,
                    name=name,
                    quantity=count,
                    unit="pack",
                    unit_price=unit_price,
                    line_total=(count * unit_price).quantize(Decimal("0.01")),
                    batch="B24-0417",
                    expiry=date(2028, 6, 30),
                    manufacturer="Sample Manufacturer",
                )
            )

        subtotal = sum((line.line_total for line in lines), Decimal("0"))
        tax = (subtotal * Decimal("0.15")).quantize(Decimal("0.01"))
        grand = subtotal + tax
        units = sum((line.quantity for line in lines), Decimal("0"))

        paid = grand if kind is DocumentKind.RECEIPT else None
        currency = business.currency_symbol if business else "GH₵"
        if kind is DocumentKind.HONOUR_CERTIFICATE:
            return honour_context(
                [
                    HonourLine("Tolls", "Accra to Kumasi", "Toll booth", None, Decimal("40.00")),
                    HonourLine("Loading and handling", "Offloading", "Porters", None, Decimal(150)),
                ],
                number="SAMPLE-0001",
                on=self._today(business),
                issuer=issuer,
                business=business,
                prepared_by="Sample Operator",
                order_number="SO-SAMPLE-0001",
                watermark=watermark,
            )

        return DocumentContext(
            kind=kind,
            number="SAMPLE-0001",
            issued_on=self._today(business),
            issuer=issuer,
            currency_code=business.base_currency if business else "GHS",
            currency_symbol=currency,
            currency_precision=business.currency_precision if business else 2,
            bill_to=customer,
            ship_to=customer,
            valid_until=date(self._today(business).year, 12, 31),
            order_reference="PO-SAMPLE-0001",
            prepared_by="Sample Operator",
            lines=lines,
            totals=Totals(
                total_units=units,
                subtotal=subtotal,
                tax=tax,
                grand_total=grand,
                paid=paid,
                balance_due=Decimal("0") if paid is not None else None,
                amount_in_words=amount_in_words(grand),
                components=(TaxComponent("VAT", Decimal("0.15"), subtotal, tax),),
            ),
            banking=self._banking(business),
            watermark=watermark,
        )

    def issuer_for(self, business_id: uuid.UUID) -> Issuer:
        """The letterhead block, for a caller assembling a context of its own.

        One issuer, built in one place: a second reading of the same columns would
        drift, and the letterhead is the part of a document a customer recognises.
        """
        return self._issuer(self._db.get(Business, business_id))

    def _issuer(self, business: Business | None) -> Issuer:
        if business is None:
            return Issuer(name="Nickland ERP", logo_data_uri=_mark_data_uri())
        address = self._db.scalar(
            select(Address).where(Address.owner_type == "business", Address.owner_id == business.id)
        )
        lines = address.lines() if address is not None else ()
        branch = self._db.scalar(
            select(Branch).where(Branch.business_fk == business.id, Branch.is_primary.is_(True))
        )
        return Issuer(
            name=business.name,
            strapline=business.legal_name if business.legal_name != business.name else None,
            address_lines=lines,
            branch_address_lines=(branch.name,) if branch else (),
            telephone=business.telephone,
            email=business.email,
            website=business.website,
            tax_identifier=business.tax_identifier,
            registration_number=business.registration_number,
            logo_data_uri=_mark_data_uri(),
        )

    def _banking(self, business: Business | None) -> list[BankAccount]:
        """The business's own bank accounts, so a preview shows what will print."""
        if business is None:
            return []
        from nickland.application.services.payment_accounts import PaymentAccountService

        return PaymentAccountService(self._db, clock=self._clock).block(business.id).banking

    def _today(self, business: Business | None) -> date:
        from nickland.platform.clock import business_date

        return business_date(self._clock.now(), business.timezone if business else "UTC")


def _mark_data_uri() -> str | None:
    """The product mark as an embedded data URI.

    Embedded rather than linked: a document must render with no network and no file
    system assumptions, and WeasyPrint resolves a relative path against a base URL a
    PDF has no business needing.
    """
    try:
        markup = MARK_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    encoded = base64.b64encode(markup.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _business_of(actor: AnyActor) -> uuid.UUID:
    if actor.business_id is None:
        raise ConflictError("The business has not been provisioned.")
    return actor.business_id
