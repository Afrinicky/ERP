"""Document types, rendering and issue against a real database. PRD 6.6, 6.7."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.documents import (
    MAXIMUM_EVIDENCE_BYTES,
    SEEDED_TYPES,
    DocumentRecordService,
    options_of,
)
from nickland.documents.render import (
    render_html,
    render_pdf,
    render_thermal_text,
    warm_up_pdf,
)
from nickland.documents.service import DocumentRenderService
from nickland.domain.documents import (
    DocumentKind,
    Line,
    PageFormat,
    TemplateOptions,
    Totals,
)
from nickland.domain.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nickland.persistence.document_models import IssuedDocument
from nickland.platform.clock import FixedClock
from tests.conftest import make_actor


@pytest.fixture
def records(db: Session, clock: FixedClock) -> DocumentRecordService:
    return DocumentRecordService(db, clock=clock)


@pytest.fixture
def documents(db: Session, clock: FixedClock) -> DocumentRenderService:
    return DocumentRenderService(db, clock=clock)


class TestSeeding:
    def test_the_defaults_are_seeded_at_provisioning(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        types = records.types(admin)
        assert len(types) == len(SEEDED_TYPES) == 14
        assert {item.code for item in types} == {item.code for item in SEEDED_TYPES}

    def test_each_type_has_one_published_template(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        for document_type in records.types(admin):
            published = [item for item in document_type.templates if item.is_published]
            assert len(published) == 1
            assert published[0].version == 1

    def test_seeding_twice_creates_nothing_further(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        before = len(records.types(admin))
        assert records.seed(admin.business_id) == 0  # type: ignore[arg-type]
        assert len(records.types(admin)) == before

    def test_the_receipt_is_laid_out_for_a_till_roll(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        receipt = records.type_by_code(admin.business_id, "receipt")  # type: ignore[arg-type]
        assert receipt is not None
        assert records.options_for(receipt).page is PageFormat.ROLL_80

    def test_the_payment_voucher_is_internal(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        voucher = records.type_by_code(admin.business_id, "payment_voucher")  # type: ignore[arg-type]
        assert voucher is not None
        assert voucher.classification == "internal"


class TestRendering:
    def test_a_pro_forma_renders_to_a_pdf(
        self, documents: DocumentRenderService, records: DocumentRecordService, admin: Actor
    ) -> None:
        pro_forma = records.type_by_code(admin.business_id, "pro_forma")  # type: ignore[arg-type]
        assert pro_forma is not None
        rendered = documents.preview(admin, pro_forma.id)
        assert rendered.media_type == "application/pdf"
        assert rendered.content.startswith(b"%PDF")
        assert len(rendered.content) > 5000

    def test_the_same_context_renders_the_same_markup(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        """A stored snapshot is only worth storing if rendering is deterministic."""
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        assert render_html(context) == render_html(context)

    def test_a_receipt_renders_on_both_roll_widths(
        self, documents: DocumentRenderService, records: DocumentRecordService, admin: Actor
    ) -> None:
        receipt = records.type_by_code(admin.business_id, "receipt")  # type: ignore[arg-type]
        assert receipt is not None
        for page in (PageFormat.ROLL_80, PageFormat.ROLL_58):
            rendered = documents.preview(admin, receipt.id, page=page)
            assert rendered.content.startswith(b"%PDF")

    def test_a_preview_is_watermarked(
        self, documents: DocumentRenderService, records: DocumentRecordService, admin: Actor
    ) -> None:
        """PRD 6.6: a preview is never issuable, and must be unmistakable on paper."""
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
            watermark="Preview",
        )
        assert "watermark" in render_html(context)
        assert "Preview" in render_html(context)

    def test_a_waybill_discloses_no_prices(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        """A driver and a storekeeper handle it; commercial terms are not theirs."""
        waybill = records.type_by_code(admin.business_id, "waybill")  # type: ignore[arg-type]
        assert waybill is not None
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.WAYBILL,
        )
        markup = render_html(context, options=records.options_for(waybill))
        text = re.sub(r"<[^>]+>", " ", markup)
        for amount in ("340.00", "120.50", "553.28"):
            assert amount not in text
        assert "Total" not in text.split("Dispatch")[-1]

    def test_a_validity_date_appears_only_on_an_offer(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        """A waybill that says 'valid until' invites the reader to misread it."""
        for kind, expected in (
            (DocumentKind.PRO_FORMA, True),
            (DocumentKind.QUOTATION, True),
            (DocumentKind.WAYBILL, False),
            (DocumentKind.INVOICE, False),
        ):
            context = records.sample_context(
                admin.business_id,  # type: ignore[arg-type]
                kind,
            )
            assert ("Valid until" in render_html(context)) is expected, kind

    def test_a_tax_number_appears_only_where_money_is_stated(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        for kind, expected in (
            (DocumentKind.INVOICE, True),
            (DocumentKind.PACKING_LIST, False),
        ):
            context = records.sample_context(
                admin.business_id,  # type: ignore[arg-type]
                kind,
            )
            assert ("VAT number" in render_html(context)) is expected, kind

    def test_an_administrator_can_put_prices_on_a_delivery_note(
        self, db: Session, records: DocumentRecordService, admin: Actor
    ) -> None:
        """Some customers require a priced delivery note for goods-inwards checking."""
        note = records.type_by_code(admin.business_id, "delivery_note")  # type: ignore[arg-type]
        assert note is not None
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.DELIVERY_NOTE,
        )
        assert "340.00" not in render_html(context, options=records.options_for(note))

        records.amend_template(admin, note.id, {"show_prices": True, "show_totals": True})
        db.flush()
        assert "340.00" in render_html(context, options=records.options_for(note))

    def test_an_administrator_can_take_prices_off_an_invoice(
        self, db: Session, records: DocumentRecordService, admin: Actor
    ) -> None:
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        records.amend_template(admin, invoice.id, {"show_prices": False})
        db.flush()
        assert "340.00" not in render_html(context, options=records.options_for(invoice))

    def test_absent_is_not_the_same_as_false(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        """A delivery note and an invoice both leave it unset and behave differently."""
        following = TemplateOptions()
        assert following.prices_on(DocumentKind.INVOICE) is True
        assert following.prices_on(DocumentKind.DELIVERY_NOTE) is False

        forced = TemplateOptions(show_prices=True)
        assert forced.prices_on(DocumentKind.DELIVERY_NOTE) is True

        withheld = TemplateOptions(show_prices=False)
        assert withheld.prices_on(DocumentKind.INVOICE) is False

    def test_an_invoice_does_disclose_its_prices(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        markup = render_html(context, options=records.options_for(invoice))
        assert "340.00" in markup

    def test_the_options_govern_which_blocks_appear(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        with_terms = render_html(context, options=TemplateOptions(terms=(("Validity", "30 days"),)))
        without = render_html(
            context, options=TemplateOptions(show_terms=False, terms=(("Validity", "30 days"),))
        )
        assert "Validity" in with_terms
        assert "Validity" not in without

    def test_thermal_text_fits_the_column_width(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.RECEIPT,
        )
        for width in (42, 32):
            text = render_thermal_text(context, width=width)
            assert text
            assert all(len(line) <= width for line in text.splitlines())

    def test_thermal_text_states_the_total(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.RECEIPT,
        )
        text = render_thermal_text(context, width=42)
        assert "TOTAL" in text
        assert "RECEIPT" in text

    def test_markup_is_escaped(self, records: DocumentRecordService, admin: Actor) -> None:
        """A product name is not markup, whatever it contains."""
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        context.lines = [
            Line(
                sku="X<1>",
                name='Glove <script>alert("x")</script>',
                quantity=Decimal("1"),
                unit_price=Decimal("1.00"),
                line_total=Decimal("1.00"),
            )
        ]
        markup = render_html(context)
        assert "<script>" not in markup
        assert "&lt;script&gt;" in markup

    def test_a_long_document_paginates(self, records: DocumentRecordService, admin: Actor) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        one = context.lines[0]
        context.lines = [one] * 90
        context.totals = Totals(subtotal=Decimal("1"), grand_total=Decimal("1"))
        rendered = render_pdf(context)
        assert rendered.content.count(b"/Type /Page\n") >= 2 or len(rendered.content) > 20000

    def test_the_renderer_can_be_loaded_ahead_of_the_first_document(self) -> None:
        # The service calls this at start-up; it must stand on its own, with no
        # business, template or database behind it.
        warm_up_pdf()


class TestTemplateVersions:
    def test_amending_publishes_the_next_version(
        self, db: Session, records: DocumentRecordService, admin: Actor
    ) -> None:
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        first = records.published_template(invoice)
        nxt = records.amend_template(admin, invoice.id, {"show_banking": False})
        db.flush()

        assert nxt.version == first.version + 1
        assert nxt.is_published
        assert not first.is_published
        assert options_of(nxt.definition).show_banking is False

    def test_the_earlier_version_is_left_intact(
        self, db: Session, records: DocumentRecordService, admin: Actor
    ) -> None:
        """An issued document names its version, and that version must still mean it."""
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        first = records.published_template(invoice)
        original = dict(first.definition)
        records.amend_template(admin, invoice.id, {"show_banking": False})
        db.flush()
        assert first.definition == original

    def test_an_unmentioned_field_keeps_its_value(
        self, db: Session, records: DocumentRecordService, admin: Actor
    ) -> None:
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        before = records.published_template(invoice).definition["footer_note"]
        nxt = records.amend_template(admin, invoice.id, {"show_banking": False})
        db.flush()
        assert nxt.definition["footer_note"] == before

    def test_designing_requires_the_permission(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        invoice = records.type_by_code(admin.business_id, "invoice")  # type: ignore[arg-type]
        assert invoice is not None
        reader = make_actor(admin.business_id, permissions={"template.view"})  # type: ignore[arg-type]
        with pytest.raises(PermissionDeniedError):
            records.amend_template(reader, invoice.id, {"show_banking": False})


class TestIssue:
    def _context(self, records: DocumentRecordService, admin: Actor, number: str):
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        context.number = number
        return context

    def test_issuing_keeps_the_bytes_and_their_hash(
        self,
        db: Session,
        documents: DocumentRenderService,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        issued = documents.issue(admin, "invoice", self._context(records, admin, "INV-0001"))
        db.flush()
        assert issued.number == "INV-0001"
        assert issued.content.startswith(b"%PDF")
        assert issued.byte_count == len(issued.content)
        assert len(issued.content_hash) == 64
        assert issued.template_version == 1

    def test_a_reprint_serves_the_stored_copy(
        self,
        db: Session,
        documents: DocumentRenderService,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        """Re-rendering could differ; the customer's copy cannot be recalled."""
        issued = documents.issue(admin, "invoice", self._context(records, admin, "INV-0002"))
        db.flush()
        records.amend_template(admin, issued.type_fk, {"show_banking": False})
        db.flush()
        assert documents.reprint(admin, issued.id).content == issued.content

    def test_a_number_is_never_reused(
        self,
        db: Session,
        documents: DocumentRenderService,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        documents.issue(admin, "invoice", self._context(records, admin, "INV-0003"))
        db.flush()
        with pytest.raises(ConflictError, match="already been issued"):
            documents.issue(admin, "invoice", self._context(records, admin, "INV-0003"))

    def test_an_unregistered_type_is_not_found(
        self, documents: DocumentRenderService, records: DocumentRecordService, admin: Actor
    ) -> None:
        with pytest.raises(NotFoundError):
            documents.issue(admin, "not_a_type", self._context(records, admin, "INV-0004"))

    def test_issuing_requires_the_permission(
        self, documents: DocumentRenderService, records: DocumentRecordService, admin: Actor
    ) -> None:
        reader = make_actor(
            admin.business_id,  # type: ignore[arg-type]
            permissions={"template.view", "document.view"},
        )
        with pytest.raises(PermissionDeniedError):
            documents.issue(reader, "invoice", self._context(records, admin, "INV-0005"))

    def test_an_issued_document_appears_in_the_register(
        self,
        db: Session,
        documents: DocumentRenderService,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        documents.issue(admin, "invoice", self._context(records, admin, "INV-0006"))
        db.flush()
        register = records.issued(admin)
        assert [item.number for item in register] == ["INV-0006"]

    def test_a_document_from_another_business_is_not_found(
        self,
        db: Session,
        documents: DocumentRenderService,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        issued = documents.issue(admin, "invoice", self._context(records, admin, "INV-0007"))
        db.flush()
        stranger = make_actor(uuid.uuid4())
        with pytest.raises(NotFoundError):
            documents.reprint(stranger, issued.id)


class TestSampleData:
    def test_the_sample_uses_the_installation_s_own_identity(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.PRO_FORMA,
        )
        assert context.issuer.name == "Nicholas Nickland Enterprise"
        assert context.issuer.tax_identifier == "C0001234567"

    def test_the_sample_carries_the_mark(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        """Embedded, not linked: a document renders with no network."""
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.PRO_FORMA,
        )
        assert context.issuer.logo_data_uri is not None
        assert context.issuer.logo_data_uri.startswith("data:image/svg+xml;base64,")

    def test_the_sample_totals_add_up(self, records: DocumentRecordService, admin: Actor) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        lines = sum((line.line_total for line in context.lines), Decimal("0"))
        assert context.totals.subtotal == lines
        assert context.totals.grand_total == context.totals.subtotal + context.totals.tax

    def test_a_receipt_sample_is_paid_in_full(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.RECEIPT,
        )
        assert context.totals.paid == context.totals.grand_total
        assert context.totals.balance_due == Decimal("0")

    def test_the_sample_is_dated_in_the_business_s_own_timezone(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.INVOICE,
        )
        assert context.issued_on == date(2026, 11, 5)


class TestProofOfReceipt:
    """PRD §6.7: proof that a document was received, preserved unaltered."""

    @pytest.fixture
    def issued(
        self,
        records: DocumentRecordService,
        documents: DocumentRenderService,
        db: Session,
        admin: Actor,
    ) -> IssuedDocument:
        context = records.sample_context(
            admin.business_id,  # type: ignore[arg-type]
            DocumentKind.DELIVERY_NOTE,
        )
        document = documents.issue(admin, "delivery_note", context)
        db.flush()
        return document

    def test_a_signature_is_kept_with_its_hash(
        self,
        records: DocumentRecordService,
        db: Session,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        signature = b"\x89PNG\r\n\x1a\n-- a signature --"
        receipt = records.acknowledge(
            admin,
            issued.id,
            recipient_name="  A. Mensah  ",
            recipient_role="Stores officer",
            location="Korle Bu, Accra",
            comments="Two cartons short; balance to follow.",
            evidence=signature,
            media_type="image/png",
        )
        db.flush()
        assert receipt.recipient_name == "A. Mensah"
        assert receipt.evidence == signature
        assert receipt.evidence_hash == hashlib.sha256(signature).hexdigest()
        assert receipt.acknowledged_at is not None
        assert receipt.recorded_by_id == admin.user_id

    def test_a_part_delivery_is_receipted_more_than_once(
        self,
        records: DocumentRecordService,
        db: Session,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        records.acknowledge(admin, issued.id, recipient_name="A. Mensah")
        records.acknowledge(admin, issued.id, recipient_name="K. Owusu")
        db.flush()
        recorded = records.acknowledgements(admin, issued.id)
        assert [item.recipient_name for item in recorded] == ["A. Mensah", "K. Owusu"]

    def test_a_telephone_confirmation_carries_no_evidence(
        self,
        records: DocumentRecordService,
        db: Session,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        receipt = records.acknowledge(
            admin,
            issued.id,
            recipient_name="A. Mensah",
            evidence_kind="verbal",
        )
        db.flush()
        assert receipt.evidence is None
        assert receipt.evidence_hash is None
        assert receipt.media_type is None

    def test_an_unnamed_recipient_is_refused(
        self, records: DocumentRecordService, admin: Actor, issued: IssuedDocument
    ) -> None:
        with pytest.raises(ValidationError):
            records.acknowledge(admin, issued.id, recipient_name="   ")

    def test_an_unknown_kind_of_evidence_is_refused(
        self, records: DocumentRecordService, admin: Actor, issued: IssuedDocument
    ) -> None:
        with pytest.raises(ValidationError):
            records.acknowledge(
                admin, issued.id, recipient_name="A. Mensah", evidence_kind="hearsay"
            )

    def test_evidence_beyond_the_limit_is_refused(
        self, records: DocumentRecordService, admin: Actor, issued: IssuedDocument
    ) -> None:
        with pytest.raises(ValidationError):
            records.acknowledge(
                admin,
                issued.id,
                recipient_name="A. Mensah",
                evidence=b"0" * (MAXIMUM_EVIDENCE_BYTES + 1),
                media_type="image/png",
            )

    def test_a_receipt_cannot_predate_the_document(
        self,
        records: DocumentRecordService,
        clock: FixedClock,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        with pytest.raises(ValidationError):
            records.acknowledge(
                admin,
                issued.id,
                recipient_name="A. Mensah",
                acknowledged_at=issued.issued_at - timedelta(days=1),
            )

    def test_a_receipt_cannot_be_amended(
        self,
        records: DocumentRecordService,
        db: Session,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        receipt = records.acknowledge(admin, issued.id, recipient_name="A. Mensah")
        db.flush()
        receipt.recipient_name = "Somebody else"
        with pytest.raises(ConflictError):
            db.flush()
        db.rollback()

    def test_a_receipt_cannot_be_deleted(
        self,
        records: DocumentRecordService,
        db: Session,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        receipt = records.acknowledge(admin, issued.id, recipient_name="A. Mensah")
        db.flush()
        db.delete(receipt)
        with pytest.raises(ConflictError):
            db.flush()
        db.rollback()

    def test_what_was_issued_cannot_be_rewritten(self, db: Session, issued: IssuedDocument) -> None:
        issued.content = b"a different document"
        with pytest.raises(ConflictError):
            db.flush()
        db.rollback()

    def test_an_issued_document_may_still_be_cancelled(
        self, db: Session, clock: FixedClock, issued: IssuedDocument
    ) -> None:
        issued.cancelled_at = clock.now()
        issued.cancellation_reason = "Raised against the wrong customer."
        db.flush()
        assert issued.cancelled_at is not None

    def test_a_cancelled_document_cannot_be_receipted(
        self,
        records: DocumentRecordService,
        db: Session,
        clock: FixedClock,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        issued.cancelled_at = clock.now()
        db.flush()
        with pytest.raises(ConflictError):
            records.acknowledge(admin, issued.id, recipient_name="A. Mensah")

    def test_a_salesperson_may_receipt_a_delivery(
        self,
        records: DocumentRecordService,
        db: Session,
        admin: Actor,
        issued: IssuedDocument,
    ) -> None:
        driver = make_actor(
            admin.business_id, permissions={"document.acknowledge", "document.view"}
        )
        records.acknowledge(driver, issued.id, recipient_name="A. Mensah")
        db.flush()
        assert len(records.acknowledgements(driver, issued.id)) == 1

    def test_someone_without_the_permission_may_not(
        self, records: DocumentRecordService, admin: Actor, issued: IssuedDocument
    ) -> None:
        nobody = make_actor(admin.business_id, permissions={"document.view"})
        with pytest.raises(PermissionDeniedError):
            records.acknowledge(nobody, issued.id, recipient_name="A. Mensah")

    def test_another_business_s_document_is_not_found(
        self, records: DocumentRecordService, issued: IssuedDocument
    ) -> None:
        stranger = make_actor(uuid.uuid4())
        with pytest.raises(NotFoundError):
            records.acknowledge(stranger, issued.id, recipient_name="A. Mensah")


SIGNATURE_PNG = b"\x89PNG\r\n\x1a\n-- strokes of a signature --"


class TestAuthorisation:
    """Owner's decision (2026-12-21): "Authorised by" alone by default, with the issuer's
    name, designation, signature and the date; "Prepared by" only where the business
    turns it on."""

    def _context(self, records: DocumentRecordService, admin: Actor, kind: DocumentKind):  # type: ignore[no-untyped-def]
        return records.sample_context(admin.business_id, kind)  # type: ignore[arg-type]

    def test_only_authorised_by_is_shown_by_default(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        markup = render_html(self._context(records, admin, DocumentKind.INVOICE))
        assert "Authorised by" in markup
        assert "Prepared by" not in markup
        assert "Approved by" not in markup
        assert "Received by" in markup

    def test_a_quotation_carries_no_customer_block(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        markup = render_html(self._context(records, admin, DocumentKind.QUOTATION))
        assert "Authorised by" in markup
        assert "Received by" not in markup

    def test_prepared_by_is_shown_when_the_business_asks(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        context = self._context(records, admin, DocumentKind.INVOICE)
        context.show_prepared_by = True
        assert "Prepared by" in render_html(context)

    def test_the_signatory_is_printed_with_designation_signature_and_date(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        from nickland.domain.documents import Signatory

        context = self._context(records, admin, DocumentKind.QUOTATION)
        context.signatory = Signatory(
            name="Ama Mensah",
            designation="Managing Director",
            signature_data_uri="data:image/png;base64,AAAA",
        )
        markup = render_html(context)
        assert "Ama Mensah" in markup
        assert "Managing Director" in markup
        assert 'src="data:image/png;base64,AAAA"' in markup
        assert "Date" in markup

    def test_the_issuer_signs_with_their_profile(
        self,
        db: Session,
        clock: FixedClock,
        settings: object,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        from nickland.application.services.organisation import OrganisationService
        from nickland.application.services.profile import ProfileService

        profiles = ProfileService(db, clock=clock, settings=settings)  # type: ignore[arg-type]
        profiles.set_designation(admin, "Managing Director")
        profiles.set_signature(admin, SIGNATURE_PNG, "image/png")
        OrganisationService(db, clock=clock).set_preferences(admin, {"show_prepared_by": True})

        documents = DocumentRenderService(db, clock=clock, settings=settings)  # type: ignore[arg-type]
        context = documents._signed(admin, self._context(records, admin, DocumentKind.INVOICE))
        assert context.show_prepared_by is True
        assert context.signatory is not None
        assert context.signatory.designation == "Managing Director"
        assert context.signatory.signature_data_uri is not None
        assert context.signatory.signature_data_uri.startswith("data:image/png;base64,")


class TestTheSignatureBlocks:
    """Owner's request (2026-12-22): the receiver's designation is printed, and the
    authorisation never overflows in part: it moves to the next page whole, and only
    when the page it would follow on has no room for it."""

    def test_the_receiver_has_a_designation_line_filled_from_the_proof(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        from nickland.domain.documents import Delivery

        context = records.sample_context(admin.business_id, DocumentKind.WAYBILL)
        blank = render_html(context)
        received = blank[blank.index("Received by") :]
        assert "Designation" in received and "Name" in received
        context.delivery = Delivery(recipient="A. Mensah", recipient_designation="Stores officer")
        filled = render_html(context)
        received = filled[filled.index("Received by") :]
        assert "A. Mensah" in received and "Stores officer" in received

    @pytest.mark.parametrize("kind", [DocumentKind.INVOICE, DocumentKind.WAYBILL])
    def test_the_authorisation_is_never_split_or_moved_with_room_left(
        self, records: DocumentRecordService, admin: Actor, kind: DocumentKind
    ) -> None:
        from weasyprint import HTML

        context = records.sample_context(admin.business_id, kind)
        template = list(context.lines)
        for count in range(8, 30, 3):
            context.lines = [template[index % len(template)] for index in range(count)]
            document = HTML(string=render_html(context)).render()
            placed: list[tuple[int, float, float]] = []
            ends: dict[int, float] = {}
            for number, page in enumerate(document.pages, start=1):
                _boxes(page._page_box, number, placed, ends)
            pages = {page for page, _, _ in placed}
            assert len(pages) == 1, f"{count} lines: the authorisation is split"
            (page,) = pages
            body = document.pages[page - 1]._page_box
            limit = body.margin_top + body.height
            assert all(bottom <= limit + 1 for _, _, bottom in placed), f"{count} lines"
            top = min(top for _, top, _ in placed)
            if page > 1 and top < body.margin_top + 20:
                height = max(bottom for _, _, bottom in placed) - top
                above = float(context.layout.signature_space) * 96 / 25.4
                assert ends[page - 1] + above + height > limit, (
                    f"{count} lines: moved with room left"
                )

    @pytest.mark.parametrize(
        "kind",
        [
            DocumentKind.QUOTATION,
            DocumentKind.PRO_FORMA,
            DocumentKind.INVOICE,
            DocumentKind.WAYBILL,
            DocumentKind.PURCHASE_ORDER,
        ],
    )
    def test_larger_sizes_never_push_the_authorisation_off_the_page(
        self, records: DocumentRecordService, admin: Actor, kind: DocumentKind
    ) -> None:
        """Whatever the business chose, a document that fits a page is drawn on one."""
        from nickland.documents.render import lay_out
        from nickland.domain.documents import LAYOUT_LIMITS, DocumentLayout

        context = records.sample_context(admin.business_id, kind)
        context.lines = [context.lines[index % len(context.lines)] for index in range(10)]
        largest = DocumentLayout(
            **{name: Decimal(most) for name, (_, most) in LAYOUT_LIMITS.items()}
        )
        for layout in (DocumentLayout(), largest):
            context.layout = layout
            document, _ = lay_out(context)
            placed: list[tuple[int, float, float]] = []
            _boxes(document.pages[0]._page_box, 1, placed, {})
            assert len(document.pages) == 1
            assert placed

    def test_signatures_stand_apart_by_the_space_chosen(
        self, records: DocumentRecordService, admin: Actor
    ) -> None:
        """A long name wraps in its own block rather than running under the next one."""
        from nickland.documents.render import lay_out
        from nickland.domain.documents import DocumentLayout, Signatory

        context = records.sample_context(admin.business_id, DocumentKind.WAYBILL)
        context.lines = context.lines[:2]
        context.signatory = Signatory(
            "Nicholas Kwabena Osei Nickland-Agyemang", "Managing Director"
        )
        for gap in ("5", "16", "40"):
            context.layout = DocumentLayout(signature_gap=Decimal(gap))
            document, _ = lay_out(context)
            spans: list[tuple[float, float]] = []
            _spans(document.pages[0]._page_box, spans)
            (_, first_ends), (second_starts, _) = sorted(spans)
            assert second_starts - first_ends >= float(gap) * 96 / 25.4 - 1


def _spans(box, found: list[tuple[float, float]]) -> None:  # type: ignore[no-untyped-def]
    """How far each signature block reaches across the page, its text included."""
    element = getattr(box, "element", None)
    if (
        element is not None
        and box.element_tag == "div"
        and "signature" in (element.get("class") or "").split()
    ):
        reach: list[float] = []
        _reach(box, reach)
        found.append((box.position_x, max(reach)))
        return
    for child in getattr(box, "children", None) or []:
        _spans(child, found)


def _reach(box, found: list[float]) -> None:  # type: ignore[no-untyped-def]
    if hasattr(box, "text"):
        found.append(box.position_x + box.width)
    for child in getattr(box, "children", None) or []:
        _reach(child, found)


def _boxes(box, page: int, placed: list[tuple[int, float, float]], ends: dict[int, float]) -> None:  # type: ignore[no-untyped-def]
    """Where each signature block lies, and how far down each page the content reaches."""
    element = getattr(box, "element", None)
    names = (element.get("class") or "").split() if element is not None else []
    if box.element_tag in ("div", "section", "table", "tr"):
        bottom = box.position_y + box.margin_height()
        ends[page] = max(ends.get(page, 0.0), bottom)
        if "signature" in names:
            placed.append((page, box.position_y, bottom))
    for child in getattr(box, "children", None) or []:
        _boxes(child, page, placed, ends)


class TestSignatureRequired:
    """As in the laboratory system: nobody authorises a document without a signature on
    file. It is uploaded once and applied to everything they issue after."""

    def _require(self, db: Session, clock: FixedClock, admin: Actor) -> None:
        from nickland.application.services.organisation import OrganisationService

        OrganisationService(db, clock=clock).set_preferences(admin, {"require_signature": True})

    def _invoice(self, records: DocumentRecordService, admin: Actor, number: str):  # type: ignore[no-untyped-def]
        context = records.sample_context(admin.business_id, DocumentKind.INVOICE)  # type: ignore[arg-type]
        context.number = number
        return context

    def test_issuing_without_a_signature_is_refused_with_the_remedy(
        self,
        db: Session,
        clock: FixedClock,
        records: DocumentRecordService,
        documents: DocumentRenderService,
        admin: Actor,
    ) -> None:
        from nickland.documents.service import SignatureRequiredError

        self._require(db, clock, admin)
        with pytest.raises(SignatureRequiredError, match="My profile"):
            documents.issue(admin, "invoice", self._invoice(records, admin, "INV-0101"))
        # A preview is not an authorisation.
        assert documents.preview(admin, records.type_by_code(admin.business_id, "invoice").id)  # type: ignore[arg-type,union-attr]

    def test_with_a_signature_on_file_the_document_is_issued_signed(
        self,
        db: Session,
        clock: FixedClock,
        settings: object,
        records: DocumentRecordService,
        admin: Actor,
    ) -> None:
        from nickland.application.services.profile import ProfileService

        self._require(db, clock, admin)
        ProfileService(db, clock=clock, settings=settings).set_signature(  # type: ignore[arg-type]
            admin, SIGNATURE_PNG, "image/png"
        )
        documents = DocumentRenderService(db, clock=clock, settings=settings)  # type: ignore[arg-type]
        issued = documents.issue(admin, "invoice", self._invoice(records, admin, "INV-0102"))
        assert issued.content.startswith(b"%PDF")

    def test_a_business_may_switch_the_rule_off(
        self,
        db: Session,
        clock: FixedClock,
        records: DocumentRecordService,
        documents: DocumentRenderService,
        admin: Actor,
    ) -> None:
        from nickland.application.services.organisation import OrganisationService

        self._require(db, clock, admin)
        OrganisationService(db, clock=clock).set_preferences(admin, {"require_signature": False})
        issued = documents.issue(admin, "invoice", self._invoice(records, admin, "INV-0103"))
        assert issued.number == "INV-0103"

    def test_an_administrator_adds_a_signature_for_someone_else(
        self, db: Session, clock: FixedClock, settings: object, admin: Actor
    ) -> None:
        from nickland.application.services.identity import IdentityService
        from nickland.application.services.profile import ProfileService

        clerk = IdentityService(db, clock=clock).create_user(
            admin,
            username="ama.clerk",
            full_name="Ama Clerk",
            password="Ledger-Harbour-4471",
            role_codes=["sales_person"],
        )
        db.flush()
        profiles = ProfileService(db, clock=clock, settings=settings)  # type: ignore[arg-type]
        saved = profiles.set_signature(admin, SIGNATURE_PNG, "image/png", user_id=clerk.id)
        assert saved.full_name == "Ama Clerk"
        assert clerk.signature_attachment_id is not None
        assert profiles.get(admin).signature_data_uri is None

        stranger = make_actor(admin.business_id, permissions={"business.view"})  # type: ignore[arg-type]
        with pytest.raises(PermissionDeniedError):
            profiles.set_signature(stranger, SIGNATURE_PNG, "image/png", user_id=clerk.id)


class TestProfile:
    def test_designation_and_signature_are_kept(
        self, db: Session, clock: FixedClock, settings: object, admin: Actor
    ) -> None:
        from nickland.application.services.profile import ProfileService

        profiles = ProfileService(db, clock=clock, settings=settings)  # type: ignore[arg-type]
        assert profiles.get(admin).signature_data_uri is None
        profiles.set_designation(admin, "  Managing Director ")
        saved = profiles.set_signature(admin, SIGNATURE_PNG, "image/png")
        assert saved.designation == "Managing Director"
        assert saved.signature_data_uri is not None
        assert profiles.remove_signature(admin).signature_data_uri is None

    def test_only_images_of_modest_size_are_accepted(
        self, db: Session, clock: FixedClock, settings: object, admin: Actor
    ) -> None:
        from nickland.application.services.profile import ProfileService

        profiles = ProfileService(db, clock=clock, settings=settings)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            profiles.set_signature(admin, b"%PDF-1.7", "application/pdf")
        with pytest.raises(ValidationError):
            profiles.set_signature(admin, b"\x89PNG" + b"0" * (1024 * 1024), "image/png")


class TestPreferences:
    def test_the_defaults(self, db: Session, clock: FixedClock, admin: Actor) -> None:
        from nickland.application.services.organisation import OrganisationService
        from nickland.persistence.models import Setting

        # The shared fixture turns the signature rule off; the default is on.
        db.execute(
            delete(Setting).where(
                Setting.business_id == admin.business_id,
                Setting.key == "documents.require_signature",
            )
        )
        assert OrganisationService(db, clock=clock).preferences(admin) == {
            "show_prepared_by": False,
            "require_signature": True,
            "autosave": True,
        }

    def test_only_a_manager_of_the_business_changes_them(
        self, db: Session, clock: FixedClock, admin: Actor
    ) -> None:
        from nickland.application.services.organisation import OrganisationService

        service = OrganisationService(db, clock=clock)
        clerk = make_actor(admin.business_id, permissions={"business.view"})  # type: ignore[arg-type]
        with pytest.raises(PermissionDeniedError):
            service.set_preferences(clerk, {"autosave": False})
        assert service.set_preferences(admin, {"autosave": False})["autosave"] is False
        with pytest.raises(ValidationError):
            service.set_preferences(admin, {"nonsense": True})
