"""Categories: a code made from the name unless one is typed, amendment in place, and
permanent deletion that leaves what was filed under the category one level up."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from nickland.application.context import Actor
from nickland.application.services.catalogue import CatalogueService, ProductDraft
from nickland.application.services.purge import PurgeService
from nickland.application.services.units import UnitService
from nickland.domain.catalogue import category_code
from nickland.domain.errors import ConflictError, ValidationError
from nickland.persistence.catalogue_models import Product, ProductCategory, UnitOfMeasure
from nickland.persistence.pricing_models import MarginPolicy
from nickland.platform.clock import FixedClock


@pytest.fixture
def catalogue(db: Session, clock: FixedClock) -> CatalogueService:
    return CatalogueService(db, clock=clock)


@pytest.fixture
def each(db: Session, clock: FixedClock, admin: Actor) -> uuid.UUID:
    return next(unit for unit in UnitService(db, clock=clock).units(admin) if unit.code == "ea").id


class TestTheCodeFromTheName:
    @pytest.mark.parametrize(
        ("name", "code"),
        [
            ("Consumables", "con"),
            ("Chemistry Reagents", "chr"),
            ("FBC Reagents", "fbr"),
            ("Medical imaging equipment", "mie"),
            ("Box of gloves", "bog"),
            ("Écran plat", "ecp"),
            ("X", "xxx"),
            ("", "xxx"),
        ],
    )
    def test_the_code_is_taken_from_the_name(self, name: str, code: str) -> None:
        assert category_code(name) == code

    def test_a_category_given_no_code_takes_one_and_the_next_is_numbered(
        self, catalogue: CatalogueService, admin: Actor
    ) -> None:
        first = catalogue.create_category(admin, name="Chemistry Reagents")
        assert first.code == "chr"
        assert catalogue.next_category_code(admin, name="Chemistry reagents") == "chr2"
        second = catalogue.create_category(admin, name="Chemistry reagents", code="")
        assert second.code == "chr2"

    def test_a_typed_code_is_kept(self, catalogue: CatalogueService, admin: Actor) -> None:
        typed = catalogue.create_category(admin, name="Serology Reagents", code="SER-R")
        assert typed.code == "ser_r"


class TestAmending:
    def test_a_category_is_renamed_and_recoded(
        self, catalogue: CatalogueService, admin: Actor
    ) -> None:
        category = catalogue.create_category(admin, name="Machineries")
        catalogue.amend_category(admin, category.id, {"name": "Machinery", "code": "machines"})
        assert (category.name, category.code) == ("Machinery", "machines")
        # A blank code is made from the name again.
        catalogue.amend_category(admin, category.id, {"code": ""})
        assert category.code == "mac"

    def test_a_code_another_category_holds_is_refused(
        self, catalogue: CatalogueService, admin: Actor
    ) -> None:
        catalogue.create_category(admin, name="Equipment")
        other = catalogue.create_category(admin, name="Machinery")
        with pytest.raises(ConflictError):
            catalogue.amend_category(admin, other.id, {"code": "equ"})

    def test_a_moved_category_takes_everything_beneath_it(
        self, catalogue: CatalogueService, admin: Actor
    ) -> None:
        reagents = catalogue.create_category(admin, name="Reagents")
        chemistry = catalogue.create_category(admin, name="Chemistry")
        kits = catalogue.create_category(admin, name="Kits", parent_id=chemistry.id)
        catalogue.amend_category(admin, chemistry.id, {"parent_id": reagents.id})
        assert chemistry.depth == 1 and kits.depth == 2
        assert kits.path == f"{reagents.id}/{chemistry.id}/{kits.id}"
        found = {item.id for item in catalogue.descendants(admin, reagents.id)}
        assert found == {reagents.id, chemistry.id, kits.id}

        catalogue.amend_category(admin, chemistry.id, {"parent_id": None})
        assert (chemistry.depth, chemistry.path) == (0, str(chemistry.id))
        assert kits.path == f"{chemistry.id}/{kits.id}"

    def test_a_category_cannot_go_beneath_itself(
        self, catalogue: CatalogueService, admin: Actor
    ) -> None:
        root = catalogue.create_category(admin, name="Reagents")
        child = catalogue.create_category(admin, name="Chemistry", parent_id=root.id)
        with pytest.raises(ValidationError):
            catalogue.amend_category(admin, root.id, {"parent_id": child.id})
        with pytest.raises(ValidationError):
            catalogue.amend_category(admin, root.id, {"parent_id": root.id})

    def test_a_category_is_withdrawn_and_restored(
        self, catalogue: CatalogueService, admin: Actor
    ) -> None:
        category = catalogue.create_category(admin, name="Equipment")
        catalogue.amend_category(admin, category.id, {"is_active": False})
        assert category.id not in {item.id for item in catalogue.categories(admin)}
        catalogue.amend_category(admin, category.id, {"is_active": True})
        assert category.id in {item.id for item in catalogue.categories(admin)}


class TestDeleting:
    def test_what_was_filed_under_a_category_stays_one_level_up(
        self,
        db: Session,
        clock: FixedClock,
        catalogue: CatalogueService,
        admin: Actor,
        each: uuid.UUID,
    ) -> None:
        reagents = catalogue.create_category(admin, name="Reagents")
        chemistry = catalogue.create_category(admin, name="Chemistry", parent_id=reagents.id)
        kits = catalogue.create_category(admin, name="Kits", parent_id=chemistry.id)
        product = catalogue.create_product(
            admin,
            ProductDraft(
                sku="GLU-KIT", name="Glucose kit", stock_unit_id=each, category_id=chemistry.id
            ),
        )
        db.add(
            MarginPolicy(
                business_id=admin.business_id,
                scope="category",
                category_fk=chemistry.id,
                method="markup_on_cost",
                rate=Decimal("0.25"),
            )
        )
        db.flush()

        service = PurgeService(db, clock=clock)
        chemistry_id = chemistry.id
        plan = service.plan(admin, "category", chemistry_id)
        assert plan.items[0].noun == "Category" and plan.items[0].reference == "Chemistry"
        assert plan.sentence == "Delete Chemistry permanently"
        counts = {count.label: count.count for count in plan.counts}
        assert counts == {
            "Products left without a category": 1,
            "Categories moved up a level": 1,
        }
        assert any(item.noun == "Pricing policy" for item in plan.items)

        service.purge(admin, "category", chemistry_id, confirmation=plan.sentence)
        db.flush()

        assert db.get(ProductCategory, chemistry_id) is None
        assert db.get(Product, product.id).category_fk is None  # type: ignore[union-attr]
        moved = db.get(ProductCategory, kits.id)
        assert moved is not None
        assert (moved.parent_fk, moved.depth) == (reagents.id, 1)
        assert moved.path == f"{reagents.id}/{kits.id}"
        assert db.scalars(select(MarginPolicy).where(MarginPolicy.scope == "category")).all() == []
        assert {item.id for item in catalogue.descendants(admin, reagents.id)} == {
            reagents.id,
            kits.id,
        }


class TestUnits:
    def test_a_unit_is_renamed_and_withdrawn(
        self, db: Session, clock: FixedClock, admin: Actor
    ) -> None:
        units = UnitService(db, clock=clock)
        crate = units.create(admin, code="crate", name="Crate", kind="count")
        units.amend(admin, crate.id, {"name": "Crate of 24", "decimal_places": 0})
        assert crate.name == "Crate of 24"
        units.amend(admin, crate.id, {"is_active": False})
        assert crate.id not in {unit.id for unit in units.units(admin)}

    def test_a_unit_never_used_is_deleted(
        self, db: Session, clock: FixedClock, admin: Actor
    ) -> None:
        crate = UnitService(db, clock=clock).create(admin, code="crate", name="Crate", kind="count")
        crate_id = crate.id
        service = PurgeService(db, clock=clock)
        plan = service.plan(admin, "unit", crate_id)
        assert plan.sentence == "Delete Crate permanently"
        service.purge(admin, "unit", crate_id, confirmation=plan.sentence)
        db.flush()
        assert db.scalar(select(UnitOfMeasure).where(UnitOfMeasure.id == crate_id)) is None

    def test_a_unit_in_use_or_built_in_is_kept(
        self, db: Session, clock: FixedClock, catalogue: CatalogueService, admin: Actor
    ) -> None:
        units = UnitService(db, clock=clock)
        crate = units.create(admin, code="crate", name="Crate", kind="count")
        catalogue.create_product(
            admin, ProductDraft(sku="WTR-24", name="Water, crate", stock_unit_id=crate.id)
        )
        each = next(unit for unit in units.units(admin) if unit.code == "ea")
        service = PurgeService(db, clock=clock)
        with pytest.raises(ConflictError):
            service.plan(admin, "unit", crate.id)
        with pytest.raises(ConflictError):
            service.plan(admin, "unit", each.id)
