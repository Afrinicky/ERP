"""Rendering and issue: the documents layer's service.

It sits above the application layer in the dependency order, which is why the two are
split as they are. Records — the types, their templates, and what was issued — are
kept by ``DocumentRecordService`` in the application layer. Rendering is here, and
issuing is the composition of the two: render first, then record the bytes that were
produced.

Putting the renderer in the application layer would have been one fewer file and the
wrong shape: the application layer would then depend on WeasyPrint, Pango and Cairo
to record that a document exists.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from nickland.application.context import AnyActor
from nickland.application.services.documents import DocumentRecordService, options_of
from nickland.application.services.payment_accounts import PaymentAccountService, PaymentChoice
from nickland.documents.render import (
    RenderedDocument,
    lay_out,
    render_html,
    render_pdf,
    render_thermal_text,
)
from nickland.domain.documents import (
    DocumentContext,
    DocumentKind,
    DocumentLayout,
    PageFormat,
    Signatory,
    TemplateOptions,
)
from nickland.domain.errors import ConflictError, DomainError, NotFoundError, ValidationError
from nickland.domain.templates import Section, SectionKind, TemplateDefinition
from nickland.persistence.document_models import IssuedDocument
from nickland.platform.clock import Clock, SystemClock
from nickland.platform.config import Settings


class DocumentRenderService:
    """Previews a template, and issues a document from a transaction."""

    __slots__ = ("_clock", "_db", "_records", "_settings")

    def __init__(
        self, session: DbSession, *, clock: Clock | None = None, settings: Settings | None = None
    ) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._settings = settings
        self._records = DocumentRecordService(session, clock=self._clock)

    @property
    def records(self) -> DocumentRecordService:
        """The record service, so a caller needs only one of these."""
        return self._records

    # --------------------------------------------------------------------- layout

    def layout(self, actor: AnyActor) -> DocumentLayout:
        """The type size, spacing and signature sizes every document prints with."""
        from nickland.persistence.models import Setting

        stored = self._db.scalar(
            select(Setting.value).where(
                Setting.business_id == _business_of(actor), Setting.key == LAYOUT
            )
        )
        return DocumentLayout.from_dict(stored if isinstance(stored, dict) else None)

    def set_layout(self, actor: AnyActor, layout: DocumentLayout) -> DocumentLayout:
        """Change it for the whole business, from the next document issued."""
        from nickland.application.services.organisation import OrganisationService

        actor.require("template.manage")
        OrganisationService(self._db, clock=self._clock).set_setting(
            actor, LAYOUT, layout.as_dict()
        )
        return layout

    def location_shown(self, actor: AnyActor, kind: DocumentKind) -> bool:
        """Whether the business's location prints on this kind of document."""
        choice = self.location_choice(actor)
        return bool(choice["show"]) and kind.value not in choice["hidden_on"]

    def location_choice(self, actor: AnyActor) -> dict[str, Any]:
        from nickland.persistence.models import Setting

        stored = self._db.scalar(
            select(Setting.value).where(
                Setting.business_id == _business_of(actor), Setting.key == LOCATION
            )
        )
        found = stored if isinstance(stored, dict) else {}
        kinds = {kind.value for kind in DocumentKind}
        return {
            "show": found.get("show", True) is not False,
            "hidden_on": sorted(kinds & set(found.get("hidden_on") or [])),
        }

    def set_location_choice(
        self, actor: AnyActor, *, show: bool, hidden_on: list[str]
    ) -> dict[str, Any]:
        """Which documents print the business's location, from the next one issued."""
        from nickland.application.services.organisation import OrganisationService

        OrganisationService(self._db, clock=self._clock).set_setting(
            actor, LOCATION, {"show": show, "hidden_on": sorted(set(hidden_on))}
        )
        return self.location_choice(actor)

    def preview_layout(self, actor: AnyActor, type_id: uuid.UUID, layout: DocumentLayout) -> str:
        """A sample of one document type at a layout not saved yet, as HTML, watermarked."""
        document_type = self._records.require_type(actor, type_id)
        template = self._records.published_template(document_type)
        options = options_of(template.definition)
        definition = TemplateDefinition.from_dict(template.definition)
        context = self._signed(
            actor,
            self._records.sample_context(
                _business_of(actor),
                DocumentKind(document_type.kind),
                watermark="Preview",
                # Few enough that the sizes chosen show as chosen, not drawn in to fit.
                lines_shown=4,
            ),
        )
        context.layout = layout
        chosen = definition.page.page if definition.sections else options.page
        page = PageFormat.A4 if chosen.is_roll else chosen
        sheet = page.geometry
        # On screen there is no page box, so the page's own margins are drawn on the body.
        # The markup is the one its pages were drawn from, so what fits here fits on paper.
        _, markup = lay_out(context, page=page, options=options, definition=definition)
        return markup.replace(
            "</style>",
            "@media screen { html { background: #fff; } .runningfoot { display: none; } "
            f"body {{ width: {sheet.printable_width_mm}mm; "
            f"margin: {sheet.margin_top_mm}mm {sheet.margin_left_mm}mm; }} }}</style>",
            1,
        )

    # ------------------------------------------------------------------- previews

    def preview(
        self, actor: AnyActor, type_id: uuid.UUID, *, page: PageFormat | None = None
    ) -> RenderedDocument:
        """Render the type against representative data, watermarked.

        A preview goes through the same engine as final output, per PRD §6.6, so what
        the administrator approves is what a customer will receive. It is watermarked
        and is never issuable.
        """
        document_type = self._records.require_type(actor, type_id)
        options = self._records.options_for(document_type)
        context = self._signed(
            actor,
            self._records.sample_context(
                _business_of(actor), DocumentKind(document_type.kind), watermark="Preview"
            ),
        )
        return render_pdf(context, page=page or options.page, options=options)

    def preview_version(
        self,
        actor: AnyActor,
        template_id: uuid.UUID,
        *,
        page: PageFormat | None = None,
        source_type: str | None = None,
        source_id: uuid.UUID | None = None,
    ) -> str:
        """One version — draft or published — rendered as HTML, watermarked.

        HTML rather than PDF because the editor shows it beside the outline and
        re-renders on every change; a PDF would need a viewer and a round trip
        through a layout engine for each keystroke. It goes through the same
        composer as the final document, so what is on screen is what will print.

        Against sample data by default, or against a real quotation when one is named,
        per PRD §6.6: a layout that looks right over eight tidy sample lines may not
        over a customer's forty-line order with a specification on every one.
        """
        from nickland.application.services.designer import DesignerService
        from nickland.application.services.document_sources import DocumentSourceService

        designer = DesignerService(self._db, clock=self._clock)
        state = designer.read(actor, template_id)
        document_type = designer.require_type(actor, state.template.type_fk)
        if source_id is not None:
            if source_type != "quotation":
                raise ValidationError(
                    f"A preview cannot be drawn from a {source_type!r}; quotations are the "
                    "source this release previews from.",
                    field="source_type",
                )
            context = replace(
                DocumentSourceService(self._db, clock=self._clock).context_for_quotation(
                    actor,
                    source_id,
                    DocumentKind(document_type.kind),
                    number="PREVIEW",
                    issuable_only=False,
                ),
                watermark="Preview",
            )
        else:
            context = self._records.sample_context(
                _business_of(actor), DocumentKind(document_type.kind), watermark="Preview"
            )
        context = self._signed(actor, context)
        options = options_of(state.template.definition)
        stock = page or (state.definition.page.page if state.definition.sections else options.page)
        return render_html(context, page=stock, options=options, definition=state.definition)

    def preview_thermal(self, actor: AnyActor, type_id: uuid.UUID, *, width: int = 42) -> str:
        """What a printer driven directly, with no layout engine, would receive."""
        document_type = self._records.require_type(actor, type_id)
        context = self._records.sample_context(
            _business_of(actor), DocumentKind(document_type.kind), watermark="Preview"
        )
        return render_thermal_text(context, width=width)

    # --------------------------------------------------------------------- issuing

    def issue_from_quotation(
        self,
        actor: AnyActor,
        type_code: str,
        quotation_id: uuid.UUID,
        *,
        page: PageFormat | None = None,
        payment: PaymentChoice | None = None,
    ) -> IssuedDocument:
        """Put a quotation on paper: pro forma, quotation or invoice. PRD §6.6.

        A pro forma or invoice takes its number from the type's own sequence inside this
        transaction, so a document that fails to render leaves no gap behind it; the
        quotation itself prints under the quotation's number. The figures come from the
        quotation's customer-facing projection rather than from this method reading the
        line rows.
        """
        from nickland.application.services.document_sources import DocumentSourceService
        from nickland.application.services.organisation import OrganisationService

        business_id = _business_of(actor)
        document_type = self._records.type_by_code(business_id, type_code)
        if document_type is None:
            raise NotFoundError(f"No document type is registered under {type_code!r}.")

        sources = DocumentSourceService(self._db, clock=self._clock)
        quotation = sources.quotation_of(actor, quotation_id)
        kind = DocumentKind(document_type.kind)
        if kind is DocumentKind.QUOTATION:
            # The quotation on paper is the quotation: it carries the offer's own number,
            # and the revision where there is one, never a second number from the
            # quotation sequence. An issued revision does not change, so asking again
            # returns the copy kept, as the customer already holds it.
            number = (
                quotation.number
                if quotation.revision <= 1
                else f"{quotation.number} rev {quotation.revision}"
            )
            kept = self._db.scalar(
                select(IssuedDocument).where(
                    IssuedDocument.business_id == business_id,
                    IssuedDocument.number == number,
                    IssuedDocument.source_type == "quotation",
                    IssuedDocument.source_id == quotation_id,
                    IssuedDocument.replaced_at.is_(None),
                )
            )
            if kept is not None:
                return kept
        else:
            number = (
                OrganisationService(self._db, clock=self._clock)
                .allocate_number(
                    actor,
                    document_type.sequence_kind or document_type.code,
                    branch_id=actor.branch_id,
                )
                .number
            )
        context = sources.context_for_quotation(actor, quotation_id, kind, number=number)
        return self.issue(
            actor,
            type_code,
            context,
            page=page,
            source_type="quotation",
            source_id=quotation_id,
            party_id=quotation.customer_fk,
            payment=payment,
        )

    def issue_from_purchase_order(
        self,
        actor: AnyActor,
        order_id: uuid.UUID,
        *,
        type_code: str = "purchase_order",
        page: PageFormat | None = None,
    ) -> IssuedDocument:
        """Put an issued purchase order on paper, to send to the supplier.

        Issued once under the order's own number: asking again returns the copy kept,
        so the supplier and the file hold the same page.
        """
        from nickland.application.services.document_sources import DocumentSourceService

        business_id = _business_of(actor)
        document_type = self._records.type_by_code(business_id, type_code)
        if document_type is None:
            raise NotFoundError(f"No document type is registered under {type_code!r}.")

        sources = DocumentSourceService(self._db, clock=self._clock)
        order = sources.purchase_order_of(actor, order_id)
        existing = self._db.scalar(
            select(IssuedDocument)
            .where(
                IssuedDocument.business_id == business_id,
                IssuedDocument.source_type == "purchase_order",
                IssuedDocument.source_id == order_id,
                IssuedDocument.replaced_at.is_(None),
            )
            .order_by(IssuedDocument.issued_at.desc())
            .limit(1)
        )
        if existing is not None:
            return existing
        context = sources.context_for_purchase_order(
            actor, order_id, DocumentKind(document_type.kind)
        )
        return self.issue(
            actor,
            type_code,
            context,
            page=page,
            source_type="purchase_order",
            source_id=order_id,
            party_id=order.supplier_fk,
        )

    def issue_from_invoice(
        self,
        actor: AnyActor,
        invoice_id: uuid.UUID,
        *,
        type_code: str = "invoice",
        page: PageFormat | None = None,
        payment: PaymentChoice | None = None,
    ) -> IssuedDocument:
        """Render a sales invoice as a document, at the figures posted. PRD §6.6.

        Issued once: asking again returns the copy kept, so a reprint is the invoice
        the customer was given. No number is allocated — the invoice was numbered from
        the sales invoice sequence when it was raised, and the document has to carry
        that number, not a second one.
        """
        from nickland.application.services.document_sources import DocumentSourceService

        business_id = _business_of(actor)
        document_type = self._records.type_by_code(business_id, type_code)
        if document_type is None:
            raise NotFoundError(f"No document type is registered under {type_code!r}.")

        sources = DocumentSourceService(self._db, clock=self._clock)
        invoice = sources.invoice_of(actor, invoice_id)
        if invoice.document_fk is not None:
            existing = self._db.get(IssuedDocument, invoice.document_fk)
            if existing is not None:
                return existing

        context = sources.context_for_invoice(
            actor,
            invoice_id,
            DocumentKind(document_type.kind),
            number=invoice.number,
        )
        issued = self.issue(
            actor,
            type_code,
            context,
            page=page,
            source_type="sales_invoice",
            source_id=invoice_id,
            party_id=invoice.customer_fk,
            payment=payment,
        )
        invoice.document_fk = issued.id
        self._db.flush()
        return issued

    def issue(
        self,
        actor: AnyActor,
        type_code: str,
        context: DocumentContext,
        *,
        page: PageFormat | None = None,
        source_type: str | None = None,
        source_id: uuid.UUID | None = None,
        party_id: uuid.UUID | None = None,
        payment: PaymentChoice | None = None,
        replacing: IssuedDocument | None = None,
        shown: Mapping[str, Any] | None = None,
    ) -> IssuedDocument:
        """Render a document and keep what was produced.

        ``shown`` sets blocks on or off for this document whatever its template says:
        a payment receipt on A4 shares the counter receipt's type but not its layout.

        ``payment`` is what the operator chose to print in the payment details block.
        Left out, a document the customer pays against prints the business's defaults.
        """
        business_id = _business_of(actor)
        document_type = self._records.type_by_code(business_id, type_code)
        if document_type is None:
            raise NotFoundError(f"No document type is registered under {type_code!r}.")

        template = self._records.published_template(document_type)
        options = options_of(template.definition)
        if shown:
            options = replace(options, **shown)
        definition = TemplateDefinition.from_dict(template.definition)

        if payment is None and context.kind in CARRIED_KINDS:
            # The waybill travels with the goods to the person who will pay.
            payment = PaymentChoice()
        if payment is not None or context.kind in PAYABLE_KINDS:
            block = PaymentAccountService(self._db, clock=self._clock).block(business_id, payment)
            if block:
                context.banking = block.banking
                context.mobile_money = block.other
            if payment is not None:
                # What the operator chose is printed, on a waybill as on an invoice.
                options = replace(options, show_banking=bool(block))
                if block:
                    definition = _with_payment_section(definition)
        stock = page or (definition.page.page if definition.sections else options.page)
        context = self._signed(actor, context)
        self._require_signature(actor, context, stock, options, definition)
        rendered = render_pdf(context, page=stock, options=options, definition=definition)

        return self._records.record_issued(
            actor,
            document_type,
            template,
            context,
            content=rendered.content,
            media_type=rendered.media_type,
            page=stock,
            source_type=source_type,
            source_id=source_id,
            party_id=party_id,
            replacing=replacing,
        )

    def issue_for_shipment(
        self,
        actor: AnyActor,
        shipment_id: uuid.UUID,
        kind: DocumentKind,
        *,
        payment: PaymentChoice | None = None,
    ) -> IssuedDocument:
        """A shipment's pick list, packing list, waybill or delivery note. PRD §6.9.

        Issued once: asking again returns the copy kept, so the waybill the recipient
        signed is the one that is reprinted.
        """
        from nickland.application.services.dispatch import DispatchService

        dispatch = DispatchService(self._db, clock=self._clock)
        shipment, existing, context = dispatch.document_for(actor, shipment_id, kind)
        if existing is not None:
            return existing
        assert context is not None
        issued = self.issue(
            actor,
            kind.value,
            context,
            source_type="shipment",
            source_id=shipment.id,
            party_id=shipment.customer_fk,
            payment=payment,
        )
        dispatch.record_document(shipment, kind, issued)
        return issued

    def issue_for_customer_receipt(
        self,
        actor: AnyActor,
        receipt_id: uuid.UUID,
        *,
        type_code: str = DocumentKind.RECEIPT.value,
        page: PageFormat | None = None,
    ) -> IssuedDocument:
        """The receipt for money a customer paid, under the receipt's own number.

        Issued once: asking again returns the copy kept, so a reprint is the receipt the
        customer was handed. Laid out on A4 unless another stock is asked for: the
        counter's roll is for till sales.
        """
        from nickland.application.services.document_sources import DocumentSourceService

        sources = DocumentSourceService(self._db, clock=self._clock)
        receipt = sources.customer_receipt_of(actor, receipt_id)
        existing = self._kept(receipt.business_id, "customer_receipt", receipt.id)
        if existing is not None:
            return existing
        return self.issue(
            actor,
            type_code,
            sources.context_for_customer_receipt(actor, receipt_id),
            page=page or PageFormat.A4,
            source_type="customer_receipt",
            source_id=receipt.id,
            party_id=receipt.customer_fk,
            shown=None if page is not None and page.is_roll else RECEIPT_ON_PAPER,
        )

    def issue_for_deposit(
        self,
        actor: AnyActor,
        deposit_id: uuid.UUID,
        *,
        type_code: str = DocumentKind.RECEIPT.value,
        page: PageFormat | None = None,
    ) -> IssuedDocument:
        """The receipt for money paid ahead of delivery, under its own number, once."""
        from nickland.application.services.document_sources import DocumentSourceService

        sources = DocumentSourceService(self._db, clock=self._clock)
        deposit = sources.deposit_of(actor, deposit_id)
        return self._kept(deposit.business_id, "customer_deposit", deposit.id) or self.issue(
            actor,
            type_code,
            sources.context_for_deposit(actor, deposit_id),
            page=page or PageFormat.A4,
            source_type="customer_deposit",
            source_id=deposit.id,
            party_id=deposit.customer_fk,
            shown=RECEIPT_ON_PAPER,
        )

    def issue_honour_certificate(
        self, actor: AnyActor, *, expense_ids: list[uuid.UUID], page: PageFormat | None = None
    ) -> IssuedDocument:
        """One certificate for payments nobody gave a receipt for.

        A payment certified already is not certified twice: asked for one alone, the copy
        kept is returned; asked for among others, it is left off.
        """
        from nickland.application.services.document_sources import DocumentSourceService
        from nickland.application.services.organisation import OrganisationService

        business_id = _business_of(actor)
        sources = DocumentSourceService(self._db, clock=self._clock)
        expenses = sources.expenses_of(actor, expense_ids)
        open_ones = [item for item in expenses if item.certificate_fk is None]
        certified = expenses[0].certificate_fk
        if not open_ones and certified is not None:
            return self._records.require_issued(actor, certified)
        self._records.seed(business_id)
        number = (
            OrganisationService(self._db, clock=self._clock)
            .allocate_number(actor, "honour_certificate", branch_id=actor.branch_id)
            .number
        )
        order_id = open_ones[0].sales_order_fk
        issued = self.issue(
            actor,
            DocumentKind.HONOUR_CERTIFICATE.value,
            sources.context_for_honour(actor, open_ones, number=number),
            page=page,
            source_type="sales_order" if order_id else "expense",
            source_id=order_id or open_ones[0].id,
        )
        for item in open_ones:
            item.certificate_fk = issued.id
        self._db.flush()
        return issued

    def _kept(
        self, business_id: uuid.UUID, source_type: str, source_id: uuid.UUID
    ) -> IssuedDocument | None:
        return self._db.scalar(
            select(IssuedDocument)
            .where(
                IssuedDocument.business_id == business_id,
                IssuedDocument.source_type == source_type,
                IssuedDocument.source_id == source_id,
                IssuedDocument.replaced_at.is_(None),
            )
            .order_by(IssuedDocument.issued_at.desc())
            .limit(1)
        )

    def issue_for_pos_sale(self, actor: AnyActor, sale_id: uuid.UUID) -> IssuedDocument:
        """A register sale's receipt, issued once. PRD §6.10.

        Asking again returns the copy kept, so a reprint is the receipt the customer was
        handed.
        """
        from nickland.application.services.pos import PosService

        pos = PosService(self._db, clock=self._clock)
        sale = pos.require_sale(actor, sale_id)
        if sale.receipt_fk is not None:
            return self._records.require_issued(actor, sale.receipt_fk)
        issued = self.issue(
            actor,
            DocumentKind.RECEIPT.value,
            pos.receipt_context(actor, sale),
            source_type="pos_sale",
            source_id=sale.id,
            party_id=sale.customer_fk,
        )
        pos.record_receipt(sale, issued.id)
        return issued

    def pos_receipt_text(self, actor: AnyActor, sale_id: uuid.UUID, *, width: int = 42) -> str:
        """The receipt as a counter printer driven directly receives it."""
        from nickland.application.services.pos import PosService

        pos = PosService(self._db, clock=self._clock)
        sale = pos.require_sale(actor, sale_id)
        return render_thermal_text(pos.receipt_context(actor, sale), width=width)

    def reprint_after_edit(
        self, actor: AnyActor, source_type: str, source_id: uuid.UUID
    ) -> list[IssuedDocument]:
        """Print again every current copy issued from a record that was just edited.

        Each new copy carries the number the customer already holds, says on its face
        that it is a revised copy, and replaces the earlier one, which is kept as it was
        sent. A copy the business cancelled is left alone.
        """
        business_id = _business_of(actor)
        current = list(
            self._db.scalars(
                select(IssuedDocument)
                .where(
                    IssuedDocument.business_id == business_id,
                    IssuedDocument.source_type == source_type,
                    IssuedDocument.source_id == source_id,
                    IssuedDocument.replaced_at.is_(None),
                    IssuedDocument.cancelled_at.is_(None),
                )
                .order_by(IssuedDocument.issued_at)
            )
        )
        return [self.reprint_copy(actor, earlier) for earlier in current]

    def reprint_copy(self, actor: AnyActor, earlier: IssuedDocument) -> IssuedDocument:
        """Render ``earlier`` again from its record as it stands, under the same number."""
        from nickland.application.services.dispatch import DispatchService
        from nickland.application.services.document_sources import DocumentSourceService
        from nickland.application.services.pos import PosService
        from nickland.persistence.document_models import DocumentType

        if earlier.replaced_at is not None:
            raise ValidationError(
                f"Copy {earlier.copy_number} of {earlier.number} was already replaced."
            )
        if earlier.source_id is None:
            raise ValidationError(f"{earlier.number} was not issued from a record.")
        document_type = self._db.get(DocumentType, earlier.type_fk)
        if document_type is None:
            raise NotFoundError("Document type not found.")
        kind = DocumentKind(earlier.kind)
        sources = DocumentSourceService(self._db, clock=self._clock)
        source_id = earlier.source_id
        if earlier.source_type == "quotation":
            context = sources.context_for_quotation(actor, source_id, kind, number=earlier.number)
        elif earlier.source_type == "sales_invoice":
            context = sources.context_for_invoice(actor, source_id, kind, number=earlier.number)
        elif earlier.source_type == "purchase_order":
            context = sources.context_for_purchase_order(actor, source_id, kind)
        elif earlier.source_type == "shipment":
            dispatch = DispatchService(self._db, clock=self._clock)
            context = dispatch.context(
                actor, dispatch.require(actor, source_id), kind, number=earlier.number
            )
        elif earlier.source_type == "pos_sale":
            pos = PosService(self._db, clock=self._clock)
            context = pos.receipt_context(actor, pos.require_sale(actor, source_id))
        else:
            raise ValidationError(f"{earlier.number} cannot be printed again from its record.")
        context.number = earlier.number
        issued = self.issue(
            actor,
            document_type.code,
            context,
            page=PageFormat(earlier.page_format),
            source_type=earlier.source_type,
            source_id=source_id,
            party_id=earlier.party_fk,
            replacing=earlier,
        )
        self._point_at(earlier, issued)
        return issued

    def _signed(self, actor: AnyActor, context: DocumentContext) -> DocumentContext:
        """The context signed by whoever is issuing it, as their profile describes them."""
        from nickland.application.services.attachments import AttachmentService
        from nickland.persistence.models import Setting, User

        business_id = _business_of(actor)
        shown = self._db.scalar(
            select(Setting.value).where(
                Setting.business_id == business_id, Setting.key == SHOW_PREPARED_BY
            )
        )
        context.show_prepared_by = shown is True
        context.layout = self.layout(actor)
        if not self.location_shown(actor, context.kind):
            context.issuer = replace(context.issuer, address_lines=())
        user = self._db.get(User, actor.user_id) if actor.user_id else None
        if user is None:
            return context
        image: str | None = None
        if user.signature_attachment_id is not None:
            try:
                stored = AttachmentService(
                    self._db, settings=self._settings, clock=self._clock
                ).read(actor, user.signature_attachment_id)
            except DomainError:
                stored = None
            if stored is not None:
                encoded = base64.b64encode(stored.content).decode("ascii")
                image = f"data:{stored.attachment.media_type};base64,{encoded}"
        context.signatory = Signatory(
            name=user.full_name, designation=user.designation, signature_data_uri=image
        )
        return context

    def _require_signature(
        self,
        actor: AnyActor,
        context: DocumentContext,
        page: PageFormat,
        options: TemplateOptions,
        definition: TemplateDefinition,
    ) -> None:
        """Nobody authorises a document with a typed name alone.

        A document that prints "Authorised by" carries the issuer's signature, so the
        issuer must have one on file. The check is made here, where every issued
        document passes, rather than in each screen that issues one. A business may
        switch the rule off."""
        from nickland.persistence.models import Setting

        signer = context.signatory
        if signer is None or signer.signature_data_uri:
            return
        required = self._db.scalar(
            select(Setting.value).where(
                Setting.business_id == _business_of(actor), Setting.key == REQUIRE_SIGNATURE
            )
        )
        if required is False:
            return
        markup = render_html(context, page=page, options=options, definition=definition)
        if "Authorised by" not in markup and "Certified by" not in markup:
            return
        raise SignatureRequiredError()

    def _point_at(self, earlier: IssuedDocument, issued: IssuedDocument) -> None:
        """Records that point at the earlier copy point at the new one."""
        from sqlalchemy import update

        from nickland.application.services.dispatch import DOCUMENT_FIELD
        from nickland.persistence.dispatch_models import Shipment
        from nickland.persistence.finance_models import SalesInvoice
        from nickland.persistence.pos_models import PosSale

        for model, column in (
            (SalesInvoice, "document_fk"),
            (PosSale, "receipt_fk"),
            *((Shipment, field) for field in DOCUMENT_FIELD.values()),
        ):
            attribute = getattr(model, column)
            self._db.execute(
                update(model)
                .where(attribute == earlier.id)
                .values({column: issued.id})
                .execution_options(synchronize_session="fetch")
            )
        self._db.flush()

    def reprint(self, actor: AnyActor, document_id: uuid.UUID) -> RenderedDocument:
        """Serve the stored snapshot, so a reprint matches the copy already sent."""
        issued = self._records.require_issued(actor, document_id)
        safe = issued.number.replace("/", "-")
        return RenderedDocument(
            content=issued.content,
            media_type=issued.media_type,
            filename=f"{issued.kind}-{safe}.pdf",
        )


RECEIPT_ON_PAPER: Mapping[str, Any] = {
    "show_terms": True,
    "show_signatures": True,
    "show_unit_column": False,
    "show_discount_column": False,
}
"""What a payment receipt on paper prints that the counter's roll does not."""

PAYABLE_KINDS = frozenset(
    {DocumentKind.QUOTATION, DocumentKind.PRO_FORMA, DocumentKind.INVOICE, DocumentKind.STATEMENT}
)
"""The documents a customer pays against, which print the payment details unasked."""

CARRIED_KINDS = frozenset({DocumentKind.WAYBILL, DocumentKind.DELIVERY_NOTE})
"""Documents that go with the goods, which print the default payment details too."""


SHOW_PREPARED_BY = "documents.show_prepared_by"
REQUIRE_SIGNATURE = "documents.require_signature"
LAYOUT = "documents.layout"
LOCATION = "documents.location"

NO_SIGNATURE_MESSAGE = (
    "You have no signature on file, so you cannot authorise this document. Add it under "
    "My profile and signature (an administrator can also add it for you under Users), "
    "then issue it again."
)


class SignatureRequiredError(ConflictError):
    """Refused for want of a signature: told apart so the screen can offer the remedy."""

    code = "signature_required"

    def __init__(self, message: str = NO_SIGNATURE_MESSAGE) -> None:
        super().__init__(message)


"""Setting: print "Prepared by" beside "Authorised by". Off unless the business turns it on,
since one person running a business would otherwise both prepare and approve."""


def _with_payment_section(definition: TemplateDefinition) -> TemplateDefinition:
    """A designed template without a payment details section gains one, before the notes."""
    if not definition.sections or any(
        section.kind is SectionKind.BANKING for section in definition.sections
    ):
        return definition
    sections = list(definition.sections)
    at = next(
        (
            index
            for index, section in enumerate(sections)
            if section.kind in {SectionKind.NOTES, SectionKind.SIGNATURES}
        ),
        len(sections),
    )
    sections.insert(at, Section(id="banking", kind=SectionKind.BANKING, title="Payment details"))
    return replace(definition, sections=tuple(sections))


def _business_of(actor: AnyActor) -> uuid.UUID:
    from nickland.domain.errors import ConflictError

    if actor.business_id is None:
        raise ConflictError("The business has not been provisioned.")
    return actor.business_id
