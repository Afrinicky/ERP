"""Numbering patterns and code validation. PRD 6.7."""

from __future__ import annotations

from datetime import date

import pytest

from nickland.domain.errors import ValidationError
from nickland.domain.organisation import (
    DEFAULT_PATTERN,
    DOCUMENT_KIND_LABELS,
    SKU_PATTERN,
    DocumentKind,
    NumberPattern,
    ResetCadence,
    check_pattern,
    default_numbering,
    period_key,
    validate_code,
)

ON = date(2026, 11, 5)


def test_default_pattern() -> None:
    assert DEFAULT_PATTERN.render(counter=184, prefix="QTN", on=ON) == "QTN-2026-0184"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{prefix}-{counter}", "INV-7"),
        ("{prefix}-{counter:6}", "INV-000007"),
        ("{prefix}/{year2}{month}/{counter:4}", "INV/2611/0007"),
        ("{prefix}-{branch}-{year}{month}{day}-{counter:3}", "INV-ACC-20261105-007"),
    ],
)
def test_placeholders(template: str, expected: str) -> None:
    assert (
        NumberPattern(template).render(counter=7, prefix="INV", branch_code="ACC", on=ON)
        == expected
    )


def test_pattern_requires_a_counter() -> None:
    with pytest.raises(ValidationError, match="must include"):
        NumberPattern("{prefix}-{year}")


def test_unknown_placeholder_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Unknown placeholder"):
        NumberPattern("{prefix}-{quarter}-{counter}")


@pytest.mark.parametrize(
    ("cadence", "expected"),
    [
        (ResetCadence.NEVER, "all"),
        (ResetCadence.ANNUALLY, "2026"),
        (ResetCadence.MONTHLY, "2026-11"),
    ],
)
def test_period_buckets(cadence: ResetCadence, expected: str) -> None:
    assert period_key(cadence, ON) == expected


def test_every_document_kind_has_a_label_and_prefix() -> None:
    assert set(DOCUMENT_KIND_LABELS) == set(DocumentKind)
    prefixes = [prefix for _, prefix in DOCUMENT_KIND_LABELS.values()]
    assert len(set(prefixes)) == len(prefixes), "document prefixes must be distinct"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Batch Number", "batch_number"), ("  MAIN  ", "main"), ("unit-cost", "unit_cost")],
)
def test_code_normalisation(raw: str, expected: str) -> None:
    assert validate_code(raw) == expected


@pytest.mark.parametrize("raw", ["a", "ab", "1abc", "_abc", "abc_", "a" * 60, ""])
def test_invalid_codes(raw: str) -> None:
    with pytest.raises(ValidationError):
        validate_code(raw)


class TestSkuPattern:
    def test_a_sku_is_initials_a_running_number_and_a_check_letter(self) -> None:
        assert SKU_PATTERN.render(counter=1, on=ON, values={"initials": "PM"}) == "PM0001G"
        assert SKU_PATTERN.render(counter=107, on=ON, values={"initials": "CT"}) == "CT0107B"

    def test_a_blank_part_leaves_no_stray_separator(self) -> None:
        pattern = NumberPattern("{category}-{initials}{counter:4}{check}")
        assert pattern.render(counter=1, on=ON, values={"initials": "PM"}) == "PM0001G"
        assert (
            pattern.render(counter=1, on=ON, values={"initials": "PM", "category": "ME"})
            == "ME-PM0001Q"
        )

    def test_the_check_letter_covers_what_comes_before_it(self) -> None:
        pattern = NumberPattern("{initials}{counter:4}{check}-{year2}")
        assert pattern.render(counter=1, on=ON, values={"initials": "PM"}) == "PM0001G-26"

    def test_document_numbers_are_rendered_as_before(self) -> None:
        pattern = NumberPattern("{prefix}-{branch}-{counter}")
        assert pattern.render(counter=1, prefix="QTN", on=ON) == "QTN--1"

    def test_the_sku_series_never_restarts(self) -> None:
        assert default_numbering(DocumentKind.PRODUCT) == (SKU_PATTERN, ResetCadence.NEVER)
        assert default_numbering(DocumentKind.QUOTATION) == (
            DEFAULT_PATTERN,
            ResetCadence.ANNUALLY,
        )

    @pytest.mark.parametrize("template", ["{category}-{counter}", "{initials}{counter}{check}"])
    def test_product_parts_are_refused_in_a_document_pattern(self, template: str) -> None:
        with pytest.raises(ValidationError, match="product SKU pattern"):
            check_pattern("quotation", NumberPattern(template), "QTN")

    def test_a_sku_pattern_that_can_overrun_forty_characters_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="not a valid SKU"):
            check_pattern(
                "product",
                NumberPattern("{prefix}-{year}{month}{day}-{initials}-{counter:30}"),
                "SKU",
            )
