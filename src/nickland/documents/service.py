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

import uuid
from dataclasses import replace

from sqlalchemy.orm import Session as DbSession

from nickland.application.context import AnyActor
from nickland.application.services.documents import DocumentRecordService, options_of
from nickland.documents.render import (
    RenderedDocument,
    render_html,
    render_pdf,
    render_thermal_text,
)
from nickland.domain.documents import DocumentContext, DocumentKind, PageFormat
from nickland.domain.errors import ConflictError, NotFoundError, ValidationError
from nickland.domain.templates import TemplateDefinition
from nickland.persistence.document_models import DocumentType, IssuedDocument
from nickland.platform.clock import Clock, SystemClock

SOURCES = ("quotation", "sales_invoice", "shipment", "pos_sale")
"""The records a document is issued from, and so the records one can be read from.

A document is issued from a transaction rather than typed (PRD §6.6), which is what
lets the same four readers serve a preview before the number is spent and a corrected
revision afterwards.
"""


class DocumentRenderService:
    """Previews a template, and issues a document from a transaction."""

    __slots__ = ("_clock", "_db", "_records")

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._records = DocumentRecordService(session, clock=self._clock)

    @property
    def records(self) -> DocumentRecordService:
        """The record service, so a caller needs only one of these."""
        return self._records

    # ------------------------------------------------------------------- previews

    def preview(
        self,
        actor: AnyActor,
        type_id: uuid.UUID,
        *,
        page: PageFormat | None = None,
        source_type: str | None = None,
        source_id: uuid.UUID | None = None,
    ) -> RenderedDocument:
        """Render the type, watermarked: against representative data, or a real record.

        A preview goes through the same engine as final output, per PRD §6.6, so what
        the administrator approves is what a customer will receive. It is watermarked
        and is never issuable, which is what lets a quotation still in draft be read
        as it will print without a document number being spent on it. A quotation, a
        sales invoice, a shipment and a counter sale can each be read this way, so
        every document the business issues can be looked at before it is issued.
        """
        document_type = self._records.require_type(actor, type_id)
        options = self._records.options_for(document_type)
        if source_id is not None:
            context = replace(
                self.context_of(
                    actor,
                    source_type,
                    source_id,
                    DocumentKind(document_type.kind),
                    number="PREVIEW",
                    settled_only=False,
                ),
                watermark="Preview",
            )
        else:
            context = self._records.sample_context(
                _business_of(actor), DocumentKind(document_type.kind), watermark="Preview"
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

        Against sample data by default, or against a real record when one is named,
        per PRD §6.6: a layout that looks right over eight tidy sample lines may not
        over a customer's forty-line order with a specification on every one.
        """
        from nickland.application.services.designer import DesignerService

        designer = DesignerService(self._db, clock=self._clock)
        state = designer.read(actor, template_id)
        document_type = designer.require_type(actor, state.template.type_fk)
        if source_id is not None:
            context = replace(
                self.context_of(
                    actor,
                    source_type,
                    source_id,
                    DocumentKind(document_type.kind),
                    number="PREVIEW",
                    settled_only=False,
                ),
                watermark="Preview",
            )
        else:
            context = self._records.sample_context(
                _business_of(actor), DocumentKind(document_type.kind), watermark="Preview"
            )
        options = options_of(state.template.definition)
        stock = page or (state.definition.page.page if state.definition.sections else options.page)
        return render_html(context, page=stock, options=options, definition=state.definition)

    def context_of(
        self,
        actor: AnyActor,
        source_type: str | None,
        source_id: uuid.UUID,
        kind: DocumentKind,
        *,
        number: str,
        settled_only: bool = True,
    ) -> DocumentContext:
        """The record as a document, at the figures it holds now.

        One reader for every source, so a preview, an issue and a corrected revision
        of the same document cannot disagree about where its figures come from.
        ``settled_only`` is relaxed for a preview, which takes no number and keeps no
        bytes: a quotation still in draft may be read as it will print.
        """
        from nickland.application.services.dispatch import DispatchService
        from nickland.application.services.document_sources import DocumentSourceService
        from nickland.application.services.pos import PosService

        sources = DocumentSourceService(self._db, clock=self._clock)
        if source_type == "quotation":
            return sources.context_for_quotation(
                actor, source_id, kind, number=number, issuable_only=settled_only
            )
        if source_type == "sales_invoice":
            return sources.context_for_invoice(actor, source_id, kind, number=number)
        if source_type == "shipment":
            dispatch = DispatchService(self._db, clock=self._clock)
            shipment = dispatch.require(actor, source_id)
            return dispatch.context(actor, shipment, kind, number=number)
        if source_type == "pos_sale":
            pos = PosService(self._db, clock=self._clock)
            sale = pos.require_sale(actor, source_id)
            return replace(pos.receipt_context(actor, sale), number=number)
        raise ValidationError(
            f"A document cannot be drawn from a {source_type!r}. The records a document "
            f"is issued from are: {', '.join(part.replace('_', ' ') for part in SOURCES)}.",
            field="source_type",
        )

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
    ) -> IssuedDocument:
        """Put a quotation on paper: pro forma, quotation or invoice. PRD §6.6.

        The number comes from the type's own sequence inside this transaction, so a
        document that fails to render leaves no gap behind it, and the figures come
        from the quotation's customer-facing projection rather than from this method
        reading the line rows.
        """
        from nickland.application.services.document_sources import DocumentSourceService
        from nickland.application.services.organisation import OrganisationService

        business_id = _business_of(actor)
        document_type = self._records.type_by_code(business_id, type_code)
        if document_type is None:
            raise NotFoundError(f"No document type is registered under {type_code!r}.")

        allocated = OrganisationService(self._db, clock=self._clock).allocate_number(
            actor,
            document_type.sequence_kind or document_type.code,
            branch_id=actor.branch_id,
        )
        sources = DocumentSourceService(self._db, clock=self._clock)
        context = sources.context_for_quotation(
            actor,
            quotation_id,
            DocumentKind(document_type.kind),
            number=allocated.number,
        )
        quotation = sources.quotation_of(actor, quotation_id)
        return self.issue(
            actor,
            type_code,
            context,
            page=page,
            source_type="quotation",
            source_id=quotation_id,
            party_id=quotation.customer_fk,
        )

    def issue_from_invoice(
        self,
        actor: AnyActor,
        invoice_id: uuid.UUID,
        *,
        type_code: str = "invoice",
        page: PageFormat | None = None,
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
        revision: int = 1,
        supersedes_id: uuid.UUID | None = None,
    ) -> IssuedDocument:
        """Render a document and keep what was produced."""
        business_id = _business_of(actor)
        document_type = self._records.type_by_code(business_id, type_code)
        if document_type is None:
            raise NotFoundError(f"No document type is registered under {type_code!r}.")

        template = self._records.published_template(document_type)
        options = options_of(template.definition)
        definition = TemplateDefinition.from_dict(template.definition)
        stock = page or (definition.page.page if definition.sections else options.page)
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
            revision=revision,
            supersedes_id=supersedes_id,
        )

    def issue_for_shipment(
        self, actor: AnyActor, shipment_id: uuid.UUID, kind: DocumentKind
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
        )
        dispatch.record_document(shipment, kind, issued)
        return issued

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

    def revise(self, actor: AnyActor, document_id: uuid.UUID, *, reason: str) -> IssuedDocument:
        """Issue a document again, corrected, under the same number at the next revision.

        An issued document is never rewritten: the copy the customer holds cannot be
        recalled and amended, and PRD §6.6 promises that a reprint serves the bytes
        that were sent. So a correction is a further issue of the same number. The
        revision that is replaced is cancelled with the reason given, stays on the
        record and stays reprintable, and the new one says on its face which revision
        it replaces.

        The figures are read from the source record as it stands now, which is what
        makes this a correction rather than a second document: amend the record first
        — the quotation's lines, the shipment's carriage details — and then revise.
        """
        actor.require("document.issue")
        if not reason.strip():
            raise ValidationError("A revision records why it was needed.", field="reason")

        original = self._records.require_issued(actor, document_id)
        if original.cancelled_at is not None:
            raise ConflictError(
                f"Revision {original.revision} of {original.number} has already been "
                "replaced. Revise the revision that stands.",
                number=original.number,
                revision=original.revision,
            )
        if original.source_id is None:
            raise ConflictError(
                f"{original.number} was not issued from a record, so there is nothing to "
                "read it from again.",
                number=original.number,
            )

        document_type = self._db.get(DocumentType, original.type_fk)
        if document_type is None:
            raise NotFoundError("The document type this was issued under no longer exists.")

        revision = original.revision + 1
        read = self.context_of(
            actor,
            original.source_type,
            original.source_id,
            DocumentKind(original.kind),
            number=original.number,
        )
        # Said on the face of the document, so the reader holding the earlier copy knows
        # to discard it rather than wondering which of the two is current.
        replaced = (
            f"This document replaces revision {original.revision} of {original.number}, "
            "which is withdrawn."
        )
        context = replace(read, revision=revision, notes=[replaced, *read.notes])
        issued = self.issue(
            actor,
            document_type.code,
            context,
            page=PageFormat(original.page_format),
            source_type=original.source_type,
            source_id=original.source_id,
            party_id=original.party_fk,
            revision=revision,
            supersedes_id=original.id,
        )

        original.cancelled_at = self._clock.now()
        original.cancelled_by_id = actor.user_id
        original.cancellation_reason = reason.strip()
        self._relink(actor, original, issued)
        self._db.flush()
        return issued

    def _relink(self, actor: AnyActor, original: IssuedDocument, issued: IssuedDocument) -> None:
        """Point the source record at the revision that now stands.

        A shipment, an invoice and a counter sale each hold the document they issued,
        and each is issued once; left pointing at the cancelled revision, the record
        would hand out the copy that was withdrawn.
        """
        from nickland.application.services.dispatch import DOCUMENT_FIELD, DispatchService
        from nickland.application.services.pos import PosService

        if original.source_id is None:
            return
        if original.source_type == "shipment":
            dispatch = DispatchService(self._db, clock=self._clock)
            shipment = dispatch.require(actor, original.source_id)
            field = DOCUMENT_FIELD.get(DocumentKind(original.kind))
            if field is not None:
                setattr(shipment, field, issued.id)
        elif original.source_type == "sales_invoice":
            from nickland.application.services.document_sources import DocumentSourceService

            invoice = DocumentSourceService(self._db, clock=self._clock).invoice_of(
                actor, original.source_id
            )
            invoice.document_fk = issued.id
        elif original.source_type == "pos_sale":
            pos = PosService(self._db, clock=self._clock)
            sale = pos.require_sale(actor, original.source_id)
            sale.receipt_fk = issued.id

    def reprint(self, actor: AnyActor, document_id: uuid.UUID) -> RenderedDocument:
        """Serve the stored snapshot, so a reprint matches the copy already sent."""
        issued = self._records.require_issued(actor, document_id)
        safe = issued.number.replace("/", "-")
        return RenderedDocument(
            content=issued.content,
            media_type=issued.media_type,
            filename=f"{issued.kind}-{safe}.pdf",
        )


def _business_of(actor: AnyActor) -> uuid.UUID:
    from nickland.domain.errors import ConflictError

    if actor.business_id is None:
        raise ConflictError("The business has not been provisioned.")
    return actor.business_id
