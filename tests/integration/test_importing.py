"""Validated import. PRD 9.6 requires a dry run, error reporting and clean rollback."""

from __future__ import annotations

import csv
import io
import zipfile
from decimal import Decimal
from typing import ClassVar

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.importing import ImportKind, ImportService, RowOutcome
from nickland.application.services.parties import PartyService
from nickland.domain.errors import PermissionDeniedError, ValidationError
from nickland.persistence.catalogue_models import Party, Product
from nickland.platform.clock import FixedClock
from tests.conftest import make_actor


@pytest.fixture
def importer(db: Session, clock: FixedClock) -> ImportService:
    return ImportService(db, clock=clock)


def csv_bytes(columns: list[str], rows: list[list[str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


PRODUCT_COLUMNS = ["sku", "name", "stock_unit", "item_class", "manufacturer", "list_price"]


def product_rows(count: int, *, start: int = 1) -> list[list[str]]:
    return [
        [f"SKU-{index:05d}", f"Product {index}", "ea", "stocked", "Medisafe", "120.50"]
        for index in range(start, start + count)
    ]


class TestTemplate:
    @pytest.mark.parametrize("kind", [ImportKind.PRODUCTS, ImportKind.PARTIES])
    def test_a_template_documents_each_column(
        self, importer: ImportService, kind: ImportKind
    ) -> None:
        rows = list(csv.reader(io.StringIO(importer.template(kind))))
        assert len(rows) == 2
        assert len(rows[0]) == len(rows[1])
        assert "sku" in rows[0] or "code" in rows[0]


class TestPreview:
    def test_a_clean_file_previews_without_writing(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        content = csv_bytes(PRODUCT_COLUMNS, product_rows(5))
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="catalogue.csv", content=content
        )
        assert report.total == 5
        assert report.to_create == 5
        assert report.rejected == 0
        assert report.acceptable
        assert not report.committed
        assert db.scalar(select(func.count()).select_from(Product)) == 0

    def test_every_fault_is_reported_not_just_the_first(
        self, importer: ImportService, admin: Actor
    ) -> None:
        """A user correcting a file wants the whole list, not one fault at a time."""
        content = csv_bytes(
            PRODUCT_COLUMNS,
            [
                ["?", "Bad SKU", "ea", "stocked", "", ""],
                ["SKU-2", "", "ea", "stocked", "", ""],
                ["SKU-3", "Fine", "nonexistent", "stocked", "", ""],
                ["SKU-4", "Bad price", "ea", "stocked", "", "not-a-number"],
                ["SKU-5", "Bad class", "ea", "widget", "", ""],
            ],
        )
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="bad.csv", content=content
        )
        assert report.rejected == 5
        assert not report.acceptable
        assert {row.field for row in report.errors} >= {
            "sku",
            "name",
            "stock_unit",
            "list_price",
            "item_class",
        }

    def test_each_fault_names_its_line_and_remedy(
        self, importer: ImportService, admin: Actor
    ) -> None:
        content = csv_bytes(
            PRODUCT_COLUMNS,
            [
                ["SKU-1", "Fine", "ea", "stocked", "", "1.00"],
                ["SKU-2", "Bad", "ea", "stocked", "", "twelve"],
            ],
        )
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="bad.csv", content=content
        )
        fault = report.errors[0]
        assert fault.line == 3
        assert fault.reference == "SKU-2"
        assert "decimal" in fault.message

    def test_a_second_import_of_the_same_file_amends(
        self, importer: ImportService, admin: Actor
    ) -> None:
        content = csv_bytes(PRODUCT_COLUMNS, product_rows(3))
        importer.commit(admin, kind=ImportKind.PRODUCTS, filename="catalogue.csv", content=content)
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="catalogue.csv", content=content
        )
        assert report.to_amend == 3
        assert report.to_create == 0

    def test_an_empty_file_is_reported_as_such(self, importer: ImportService, admin: Actor) -> None:
        report = importer.preview(
            admin,
            kind=ImportKind.PRODUCTS,
            filename="empty.csv",
            content=csv_bytes(PRODUCT_COLUMNS, []),
        )
        assert report.total == 0
        assert not report.acceptable
        assert "no data rows" in report.summary()

    def test_trailing_empty_rows_are_ignored(self, importer: ImportService, admin: Actor) -> None:
        content = csv_bytes(
            PRODUCT_COLUMNS,
            [*product_rows(2), ["", "", "", "", "", ""], ["", "", "", "", "", ""]],
        )
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="catalogue.csv", content=content
        )
        assert report.total == 2


class TestCommit:
    def test_a_clean_file_is_written(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        content = csv_bytes(PRODUCT_COLUMNS, product_rows(10))
        report = importer.commit(
            admin, kind=ImportKind.PRODUCTS, filename="catalogue.csv", content=content
        )
        assert report.committed
        assert db.scalar(select(func.count()).select_from(Product)) == 10

    def test_one_bad_row_refuses_the_whole_file(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        """An import is all or nothing: a partially loaded catalogue cannot result."""
        content = csv_bytes(
            PRODUCT_COLUMNS,
            [*product_rows(99), ["SKU-BAD", "Bad", "nonexistent", "stocked", "", ""]],
        )
        report = importer.commit(
            admin, kind=ImportKind.PRODUCTS, filename="catalogue.csv", content=content
        )
        assert not report.committed
        assert report.rejected == 1
        assert db.scalar(select(func.count()).select_from(Product)) == 0

    def test_the_run_is_recorded_whether_it_commits_or_not(
        self, importer: ImportService, admin: Actor
    ) -> None:
        good = csv_bytes(PRODUCT_COLUMNS, product_rows(2))
        bad = csv_bytes(PRODUCT_COLUMNS, [["?", "Bad SKU", "ea", "stocked", "", ""]])
        importer.commit(admin, kind=ImportKind.PRODUCTS, filename="good.csv", content=good)
        importer.commit(admin, kind=ImportKind.PRODUCTS, filename="bad.csv", content=bad)
        history = importer.history(admin)
        assert {run.status for run in history} == {"committed", "rejected"}
        rejected = next(run for run in history if run.status == "rejected")
        assert rejected.errors
        assert rejected.failure_reason

    def test_re_importing_amends_rather_than_duplicating(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        first = csv_bytes(PRODUCT_COLUMNS, [["SKU-1", "Original", "ea", "stocked", "", "10"]])
        second = csv_bytes(PRODUCT_COLUMNS, [["SKU-1", "Amended", "ea", "stocked", "", "20"]])
        importer.commit(admin, kind=ImportKind.PRODUCTS, filename="a.csv", content=first)
        report = importer.commit(admin, kind=ImportKind.PRODUCTS, filename="b.csv", content=second)
        assert report.to_amend == 1
        assert db.scalar(select(func.count()).select_from(Product)) == 1
        product = db.scalar(select(Product))
        assert product is not None
        assert product.name == "Amended"

    def test_importing_requires_the_permission(self, importer: ImportService, admin: Actor) -> None:
        weak = make_actor(admin.business_id, permissions={"product.view"})
        with pytest.raises(PermissionDeniedError, match=r"product\.manage"):
            importer.preview(
                weak,
                kind=ImportKind.PRODUCTS,
                filename="x.csv",
                content=csv_bytes(PRODUCT_COLUMNS, product_rows(1)),
            )


class TestRowsWithoutSku:
    """A row with no SKU matches a product by name, or adds one with an automatic SKU."""

    ROWS: ClassVar[list[list[str]]] = [
        ["", "Patient monitor, 5-parameter", "ea", "stocked", "", "100"],
        ["", "Syringe pump", "ea", "stocked", "", "50"],
    ]

    def test_new_products_take_automatic_skus(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        content = csv_bytes(PRODUCT_COLUMNS, self.ROWS)
        report = importer.commit(admin, kind=ImportKind.PRODUCTS, filename="a.csv", content=content)
        assert report.committed
        assert report.to_create == 2
        assert set(db.scalars(select(Product.sku))) == {"PM0001G", "SP0002Y"}

    def test_importing_the_same_file_again_amends_by_name(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        importer.commit(
            admin,
            kind=ImportKind.PRODUCTS,
            filename="a.csv",
            content=csv_bytes(PRODUCT_COLUMNS, self.ROWS),
        )
        again = [[*row[:5], "75"] for row in self.ROWS]
        report = importer.commit(
            admin,
            kind=ImportKind.PRODUCTS,
            filename="b.csv",
            content=csv_bytes(PRODUCT_COLUMNS, again),
        )
        assert (report.to_create, report.to_amend) == (0, 2)
        assert db.scalar(select(func.count()).select_from(Product)) == 2
        assert set(db.scalars(select(Product.list_price))) == {Decimal("75")}

    def test_a_name_used_twice_in_one_file_adds_one_product(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        rows = [self.ROWS[0], [*self.ROWS[0][:5], "120"]]
        content = csv_bytes(PRODUCT_COLUMNS, rows)
        preview = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="a.csv", content=content
        )
        assert (preview.to_create, preview.to_amend) == (1, 1)
        importer.commit(admin, kind=ImportKind.PRODUCTS, filename="a.csv", content=content)
        assert db.scalar(select(func.count()).select_from(Product)) == 1

    def test_a_name_shared_by_two_products_needs_a_sku(
        self, importer: ImportService, admin: Actor
    ) -> None:
        twins = csv_bytes(
            PRODUCT_COLUMNS,
            [
                ["MON-A", "Patient monitor", "ea", "stocked", "", ""],
                ["MON-B", "Patient monitor", "ea", "stocked", "", ""],
            ],
        )
        importer.commit(admin, kind=ImportKind.PRODUCTS, filename="a.csv", content=twins)
        report = importer.preview(
            admin,
            kind=ImportKind.PRODUCTS,
            filename="b.csv",
            content=csv_bytes(PRODUCT_COLUMNS, [["", "Patient monitor", "ea", "stocked", "", ""]]),
        )
        assert report.rejected == 1
        assert report.errors[0].field == "sku"
        assert "Give this row a SKU" in report.errors[0].message


class TestParties:
    COLUMNS: ClassVar[list[str]] = [
        "code",
        "name",
        "roles",
        "email",
        "payment_terms",
        "credit_limit",
    ]

    def test_parties_are_imported_with_their_roles(
        self, importer: ImportService, admin: Actor, db: Session, clock: FixedClock
    ) -> None:
        content = csv_bytes(
            self.COLUMNS,
            [
                ["BANHART", "Banhart Hospital", "customer", "a@b.test", "net_30", "50000"],
                ["DCL", "DCL Supplies", "supplier", "s@d.test", "immediate", ""],
                ["BOTH", "Both Ways Ltd", "customer;supplier", "", "eom_15", ""],
            ],
        )
        report = importer.commit(
            admin, kind=ImportKind.PARTIES, filename="parties.csv", content=content
        )
        assert report.committed
        parties = PartyService(db, clock=clock)
        both = parties.by_code(admin, "BOTH")
        assert both is not None
        assert both.is_customer and both.is_supplier
        assert both.payment_term_kind == "end_of_month"
        assert both.payment_term_days == 15

    def test_an_unknown_role_is_refused_with_the_permitted_ones_named(
        self, importer: ImportService, admin: Actor
    ) -> None:
        content = csv_bytes(self.COLUMNS, [["XLTD", "X Ltd", "wholesaler", "", "immediate", ""]])
        report = importer.preview(admin, kind=ImportKind.PARTIES, filename="p.csv", content=content)
        assert report.rejected == 1
        assert "customer, supplier" in report.errors[0].message

    def test_a_repeated_code_within_one_file_is_refused(
        self, importer: ImportService, admin: Actor
    ) -> None:
        content = csv_bytes(
            self.COLUMNS,
            [
                ["DUP", "First", "customer", "", "immediate", ""],
                ["DUP", "Second", "customer", "", "immediate", ""],
            ],
        )
        report = importer.preview(admin, kind=ImportKind.PARTIES, filename="p.csv", content=content)
        assert report.rejected == 1
        assert "more than once" in report.errors[0].message

    def test_a_malformed_payment_term_names_the_permitted_forms(
        self, importer: ImportService, admin: Actor
    ) -> None:
        content = csv_bytes(self.COLUMNS, [["XLTD", "X Ltd", "customer", "", "thirty days", ""]])
        report = importer.preview(admin, kind=ImportKind.PARTIES, filename="p.csv", content=content)
        assert "net_30" in report.errors[0].message

    def test_a_contact_is_created_alongside_the_party(
        self, importer: ImportService, admin: Actor, db: Session, clock: FixedClock
    ) -> None:
        content = csv_bytes(
            ["code", "name", "roles", "contact_name", "contact_email"],
            [["BANHART", "Banhart Hospital", "customer", "A. Mensah", "am@b.test"]],
        )
        importer.commit(admin, kind=ImportKind.PARTIES, filename="p.csv", content=content)
        party = db.scalar(select(Party))
        assert party is not None
        assert [contact.name for contact in party.contacts] == ["A. Mensah"]


class TestBounds:
    def test_a_file_saved_in_the_windows_code_page_is_read(
        self, importer: ImportService, admin: Actor
    ) -> None:
        """Excel saves "CSV (Comma delimited)" in the computer's code page, not UTF-8."""
        content = "sku,name,stock_unit\nLUG-1,Lugol\u2019s iodine 5\u00b5l,ea\n".encode("cp1252")
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="x.csv", content=content
        )
        assert report.acceptable, report.errors
        assert report.to_create == 1

    def test_a_file_with_no_header_is_refused(self, importer: ImportService, admin: Actor) -> None:
        with pytest.raises(ValidationError, match="header"):
            importer.preview(admin, kind=ImportKind.PRODUCTS, filename="x.csv", content=b"")

    def test_an_oversized_file_is_refused_with_the_limit_named(
        self, importer: ImportService, admin: Actor
    ) -> None:
        with pytest.raises(ValidationError, match="MB"):
            importer.preview(
                admin,
                kind=ImportKind.PRODUCTS,
                filename="x.csv",
                content=b"x" * (17 * 1024 * 1024),
            )


def workbook(rows: list[list[str]]) -> bytes:
    """A minimal Excel workbook: shared strings in the first row, inline after."""
    shared = rows[0]
    sheet_rows = []
    for number, row in enumerate(rows, start=1):
        cells = []
        for index, value in enumerate(row):
            reference = f"{chr(65 + index)}{number}"
            if number == 1:
                cells.append(f'<c r="{reference}" t="s"><v>{index}</v></c>')
            elif value.replace(".", "", 1).isdigit():
                cells.append(f'<c r="{reference}"><v>{value}</v></c>')
            elif value:
                cells.append(f'<c r="{reference}" t="inlineStr"><is><t>{value}</t></is></c>')
        sheet_rows.append(f'<row r="{number}">{"".join(cells)}</row>')
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relation = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{relation}"><sheets>'
            '<sheet name="Products" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>',
        )
        archive.writestr(
            "xl/sharedStrings.xml",
            f'<sst xmlns="{main}">' + "".join(f"<si><t>{v}</t></si>" for v in shared) + "</sst>",
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{main}"><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>',
        )
    return buffer.getvalue()


class TestSpreadsheets:
    """Files as people actually prepare them: in Excel, from the template."""

    @pytest.mark.parametrize("kind", [ImportKind.PRODUCTS, ImportKind.PARTIES])
    def test_the_template_filled_in_imports_with_its_notes_row_left_in(
        self, importer: ImportService, admin: Actor, kind: ImportKind
    ) -> None:
        template = importer.template(kind)
        columns = next(csv.reader(io.StringIO(template)))
        values = {
            "name": "Giemsa stain 1L",
            "stock_unit": "ea",
            "roles": "supplier",
            "list_price": "85",
        }
        row = [values.get(column, "") for column in columns]
        buffer = io.StringIO()
        csv.writer(buffer).writerow(row)
        content = (template + buffer.getvalue()).encode("utf-8")
        report = importer.commit(admin, kind=kind, filename="filled.csv", content=content)
        assert report.committed, report.errors
        assert report.total == 1

    def test_semicolon_separated_columns_are_read(
        self, importer: ImportService, admin: Actor
    ) -> None:
        content = b"sku;name;stock_unit;list_price\nKOV-1;Kovacs reagent;ea;12.50\n"
        report = importer.preview(
            admin, kind=ImportKind.PRODUCTS, filename="x.csv", content=content
        )
        assert report.acceptable, report.errors
        assert report.to_create == 1

    def test_an_excel_workbook_is_imported(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        content = workbook(
            [
                ["sku", "name", "stock_unit", "item_class", "list_price"],
                ["PET-1", "Petri dish 90mm", "ea", "non_stock", "3.40"],
                ["", "Grams stain kit", "ea", "", "120"],
            ]
        )
        report = importer.commit(
            admin, kind=ImportKind.PRODUCTS, filename="products.xlsx", content=content
        )
        assert report.committed, report.errors
        assert report.to_create == 2
        petri = db.scalar(select(Product).where(Product.sku == "PET-1"))
        assert petri is not None
        assert (petri.item_class, petri.list_price) == ("non_stock", Decimal("3.40"))

    def test_suppliers_are_imported_from_a_workbook(
        self, importer: ImportService, admin: Actor, db: Session
    ) -> None:
        content = workbook(
            [
                ["name", "roles", "telephone", "email"],
                ["Gamma Laboratories", "supplier", "0302000000", "sales@gamma.test"],
                ["Beta Medical", "supplier;customer", "", ""],
            ]
        )
        report = importer.commit(
            admin, kind=ImportKind.PARTIES, filename="suppliers.xlsx", content=content
        )
        assert report.committed, report.errors
        names = set(db.scalars(select(Party.name).where(Party.is_supplier.is_(True))).all())
        assert {"Gamma Laboratories", "Beta Medical"} <= names

    def test_a_damaged_workbook_is_refused_with_a_remedy(
        self, importer: ImportService, admin: Actor
    ) -> None:
        with pytest.raises(ValidationError, match="workbook"):
            importer.preview(
                admin,
                kind=ImportKind.PRODUCTS,
                filename="x.xlsx",
                content=b"PK\x03\x04 not really a workbook",
            )


class TestOutcomes:
    def test_outcomes_are_create_amend_or_reject(self) -> None:
        assert {outcome.value for outcome in RowOutcome} == {"create", "amend", "reject"}
