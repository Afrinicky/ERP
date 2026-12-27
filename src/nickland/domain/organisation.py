"""Organisation rules: numbering sequences and custom-field definitions."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from nickland.domain.catalogue import check_letter, validate_sku
from nickland.domain.errors import ValidationError


class DocumentKind(StrEnum):
    """Document types requiring an independent numbering sequence, per PRD 6.7."""

    QUOTATION = "quotation"
    PRO_FORMA = "pro_forma"
    SALES_ORDER = "sales_order"
    SALES_INVOICE = "sales_invoice"
    RECEIPT = "receipt"
    CREDIT_NOTE = "credit_note"
    PURCHASE_ORDER = "purchase_order"
    GOODS_RECEIPT = "goods_receipt"
    SUPPLIER_INVOICE = "supplier_invoice"
    DEBIT_NOTE = "debit_note"
    WAYBILL = "waybill"
    DELIVERY_NOTE = "delivery_note"
    PACKING_LIST = "packing_list"
    PICK_LIST = "pick_list"
    PAYMENT_VOUCHER = "payment_voucher"
    STATEMENT = "statement"
    JOURNAL = "journal"
    POS_SALE = "pos_sale"
    STOCK_ADJUSTMENT = "stock_adjustment"
    STOCK_TRANSFER = "stock_transfer"
    LOAN_AGREEMENT = "loan_agreement"
    EXPENSE = "expense"
    HONOUR_CERTIFICATE = "honour_certificate"
    TREASURY_MOVEMENT = "treasury_movement"
    OTHER_DEBT = "other_debt"
    PRODUCT = "product"
    """Not a document: the series a new product's SKU is taken from."""


DOCUMENT_KIND_LABELS: dict[DocumentKind, tuple[str, str]] = {
    DocumentKind.QUOTATION: ("Quotation", "QTN"),
    DocumentKind.PRO_FORMA: ("Pro forma invoice", "PFI"),
    DocumentKind.SALES_ORDER: ("Sales order", "SO"),
    DocumentKind.SALES_INVOICE: ("Sales invoice", "INV"),
    DocumentKind.RECEIPT: ("Receipt", "RCT"),
    DocumentKind.CREDIT_NOTE: ("Credit note", "CRN"),
    DocumentKind.PURCHASE_ORDER: ("Purchase order", "PO"),
    DocumentKind.GOODS_RECEIPT: ("Goods received note", "GRN"),
    DocumentKind.SUPPLIER_INVOICE: ("Supplier invoice", "SIN"),
    DocumentKind.DEBIT_NOTE: ("Debit note", "DBN"),
    DocumentKind.WAYBILL: ("Waybill", "WB"),
    DocumentKind.DELIVERY_NOTE: ("Delivery note", "DN"),
    DocumentKind.PACKING_LIST: ("Packing list", "PL"),
    DocumentKind.PICK_LIST: ("Pick list", "PK"),
    DocumentKind.PAYMENT_VOUCHER: ("Payment voucher", "PV"),
    DocumentKind.STATEMENT: ("Statement", "STM"),
    DocumentKind.JOURNAL: ("Journal entry", "JNL"),
    DocumentKind.POS_SALE: ("Register sale", "POS"),
    DocumentKind.STOCK_ADJUSTMENT: ("Stock adjustment", "ADJ"),
    DocumentKind.STOCK_TRANSFER: ("Stock transfer", "TRF"),
    DocumentKind.LOAN_AGREEMENT: ("Loan agreement", "LN"),
    DocumentKind.EXPENSE: ("Expense", "EXP"),
    DocumentKind.HONOUR_CERTIFICATE: ("Certificate of honour", "HC"),
    DocumentKind.TREASURY_MOVEMENT: ("Treasury movement", "TRM"),
    DocumentKind.OTHER_DEBT: ("Other debt", "DBT"),
    DocumentKind.PRODUCT: ("Product SKU", "SKU"),
}


class ResetCadence(StrEnum):
    """When a sequence counter returns to its starting value."""

    NEVER = "never"
    ANNUALLY = "annually"
    MONTHLY = "monthly"


_PLACEHOLDER = re.compile(
    r"\{(prefix|branch|year|year2|month|day|initials|category|check|counter(?::\d+)?)\}"
)
_ALLOWED = frozenset(
    {
        "prefix",
        "branch",
        "year",
        "year2",
        "month",
        "day",
        "initials",
        "category",
        "check",
        "counter",
    }
)

PRODUCT_PLACEHOLDERS = frozenset({"initials", "category", "check"})
"""Placeholders filled from the product being numbered, so a SKU pattern alone takes them."""

_DOUBLED_SEPARATOR = re.compile(r"([-._/])[-._/]+")
_CHECK_MARK = "\x00"
"""Holds the place of ``{check}`` until what comes before it is known."""


@dataclass(frozen=True, slots=True)
class NumberPattern:
    """A document-number pattern.

    Supported placeholders: ``{prefix}``, ``{branch}``, ``{year}``, ``{year2}``,
    ``{month}``, ``{day}`` and ``{counter}`` or ``{counter:N}`` for zero padding. A SKU
    pattern may also take ``{initials}`` and ``{category}``, filled from the product, and
    ``{check}``, a check letter worked out from whatever comes before it.
    """

    template: str

    def __post_init__(self) -> None:
        found = {match.group(1).split(":")[0] for match in _PLACEHOLDER.finditer(self.template)}
        unknown = set(re.findall(r"\{([a-z0-9_:]+)\}", self.template)) - {
            match.group(1) for match in _PLACEHOLDER.finditer(self.template)
        }
        if unknown:
            raise ValidationError(
                f"Unknown placeholder(s) in pattern: {sorted(unknown)}", field="pattern"
            )
        if "counter" not in found:
            raise ValidationError("A numbering pattern must include {counter}.", field="pattern")

    @property
    def placeholders(self) -> frozenset[str]:
        """The placeholders the pattern uses, without their padding."""
        return frozenset(
            match.group(1).split(":")[0] for match in _PLACEHOLDER.finditer(self.template)
        )

    def render(
        self,
        *,
        counter: int,
        prefix: str = "",
        branch_code: str = "",
        on: date,
        values: Mapping[str, str] | None = None,
    ) -> str:
        """Produce a document number.

        ``values`` fills ``{initials}`` and ``{category}``. Either may be blank, as for a
        product with no category, so where the pattern uses them a separator left
        doubled or hanging at either end is closed up: ``{category}-{initials}{counter}``
        gives ``PM0001``, not ``-PM0001``. ``{check}`` is filled last, from the letters
        and digits before it once everything else is in place.
        """
        given = values or {}

        def substitute(match: re.Match[str]) -> str:
            token = match.group(1)
            if token.startswith("counter"):
                _, _, width = token.partition(":")
                return str(counter).zfill(int(width)) if width else str(counter)
            return {
                "prefix": prefix,
                "branch": branch_code,
                "year": f"{on.year:04d}",
                "year2": f"{on.year % 100:02d}",
                "month": f"{on.month:02d}",
                "day": f"{on.day:02d}",
                "initials": given.get("initials", ""),
                "category": given.get("category", ""),
                "check": _CHECK_MARK,
            }[token]

        rendered = _PLACEHOLDER.sub(substitute, self.template)
        if self.placeholders & PRODUCT_PLACEHOLDERS:
            rendered = _DOUBLED_SEPARATOR.sub(r"\1", rendered).strip("-._/")
        while _CHECK_MARK in rendered:
            at = rendered.index(_CHECK_MARK)
            rendered = rendered[:at] + check_letter(rendered[:at]) + rendered[at + 1 :]
        return rendered


DEFAULT_PATTERN = NumberPattern("{prefix}-{year}-{counter:4}")
SKU_PATTERN = NumberPattern("{initials}{counter:4}{check}")
"""The name's initials, a running number and a check letter: ``PM0001G``."""


def default_numbering(kind: DocumentKind) -> tuple[NumberPattern, ResetCadence]:
    """The pattern and cadence a new sequence starts with.

    Document numbers restart each year; a SKU is the product's name for life, so its
    series never restarts and never hands out a number twice.
    """
    if kind is DocumentKind.PRODUCT:
        return SKU_PATTERN, ResetCadence.NEVER
    return DEFAULT_PATTERN, ResetCadence.ANNUALLY


def period_key(cadence: ResetCadence, on: date) -> str:
    """The counter bucket for a given date under a reset cadence."""
    if cadence is ResetCadence.NEVER:
        return "all"
    if cadence is ResetCadence.ANNUALLY:
        return f"{on.year:04d}"
    return f"{on.year:04d}-{on.month:02d}"


def check_pattern(document_kind: str, pattern: NumberPattern, prefix: str) -> None:
    """Refuse a pattern that cannot number what its sequence numbers.

    ``document_kind`` is a sequence's kind: a built-in kind or a designed type's code.

    ``{initials}``, ``{category}`` and ``{check}`` belong to a product's SKU, so a document
    pattern cannot use them. A SKU pattern must make a valid SKU even from the longest
    initials and category, and the largest running number, it will meet.
    """
    if document_kind != DocumentKind.PRODUCT:
        used = sorted(pattern.placeholders & PRODUCT_PLACEHOLDERS)
        if used:
            names = " and ".join(f"{{{token}}}" for token in used)
            raise ValidationError(
                f"{names} can only be used in the product SKU pattern.", field="pattern"
            )
        return

    longest = pattern.render(
        counter=9_999_999,
        prefix=prefix,
        on=date(2099, 12, 31),
        values={"initials": "WW", "category": "WW"},
    )
    shortest = pattern.render(counter=1, prefix=prefix, on=date(2099, 12, 31), values={})
    for sample in (longest, shortest):
        try:
            validate_sku(sample)
        except ValidationError:
            raise ValidationError(
                f"This pattern can make {sample!r}, which is not a valid SKU. A SKU is 3 to "
                "40 letters, digits, full stops, hyphens, slashes and underscores.",
                field="pattern",
            ) from None


class CustomFieldType(StrEnum):
    """Types available to administrator-defined fields, per PRD 6.1."""

    TEXT = "text"
    LONG_TEXT = "long_text"
    NUMBER = "number"
    AMOUNT = "amount"
    DATE = "date"
    BOOLEAN = "boolean"
    CHOICE = "choice"
    MULTI_CHOICE = "multi_choice"


class CustomFieldTarget(StrEnum):
    """Records that accept custom fields, per PRD 6.1."""

    PRODUCT = "product"
    CUSTOMER = "customer"
    SUPPLIER = "supplier"
    AFFILIATE = "affiliate"
    QUOTATION = "quotation"
    SALES_ORDER = "sales_order"
    PURCHASE_ORDER = "purchase_order"
    GOODS_RECEIPT = "goods_receipt"
    DISPATCH = "dispatch"
    EXPENSE = "expense"


_CODE = re.compile(r"^[a-z][a-z0-9_]{1,38}[a-z0-9]$")


def validate_code(code: str, *, field: str = "code") -> str:
    """Normalise and validate a machine code. Returns the normalised form."""
    candidate = code.strip().lower().replace("-", "_").replace(" ", "_")
    if not _CODE.match(candidate):
        raise ValidationError(
            "Code must be 3 to 40 characters, beginning with a letter and using "
            "lowercase letters, digits and underscores.",
            field=field,
        )
    return candidate
