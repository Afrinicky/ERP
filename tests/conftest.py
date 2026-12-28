"""Shared fixtures.

Integration tests run against SQLite by default and against PostgreSQL when
NICKLAND_TEST_POSTGRES_URL is set, per PRD 9.8.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from nickland.application.context import Actor
from nickland.application.services.identity import IdentityService
from nickland.application.services.setup import SetupRequest, SetupService
from nickland.domain.permissions import ALL_CODES
from nickland.persistence.base import Base
from nickland.persistence.engine import create_database_engine, create_session_factory
from nickland.persistence.models import Setting
from nickland.platform.clock import FixedClock
from nickland.platform.config import Environment, Settings

ADMIN_PASSWORD = "Provision9Admin"


@pytest.fixture(autouse=True)
def _forget_compiled_statements() -> Iterator[None]:
    """Let go of the statements compiled for this test's own database.

    Each mapper keeps the statements it compiled, by engine. The application has one
    engine and so one set; the suite makes an engine for every test, and by half way held
    millions of objects, so that one collection of them could stop a timed test for
    seconds.
    """
    yield
    for mapper in Base.registry.mappers:
        mapper._compiled_cache.clear()


@pytest.fixture
def clock() -> FixedClock:
    """A frozen clock, so time-dependent assertions are exact."""
    return FixedClock(datetime(2026, 11, 5, 9, 30, tzinfo=UTC))


def postgres_url() -> str | None:
    """The PostgreSQL URL to test against, if one is configured.

    PRD 9.8 makes PostgreSQL tests mandatory before the LAN release, and requires the
    suite to run against both engines so behavioural differences surface.
    """
    return os.environ.get("NICKLAND_TEST_POSTGRES_URL")


def _engine_parameters() -> list[str]:
    engines = ["sqlite"]
    if postgres_url():
        engines.append("postgresql")
    return engines


@pytest.fixture(params=_engine_parameters())
def engine_name(request: pytest.FixtureRequest) -> str:
    """Which engine this test runs against."""
    return str(request.param)


@pytest.fixture
def sqlite_only(engine_name: str) -> None:
    """Skip a test that exercises a SQLite-specific mechanism."""
    if engine_name != "sqlite":
        pytest.skip("a standalone SQLite mechanism")


@pytest.fixture
def pg_schema() -> str:
    """A private schema name, so PostgreSQL tests are isolated from one another."""
    return f"t{uuid.uuid4().hex[:16]}"


@pytest.fixture
def settings(tmp_path: Path, engine_name: str, pg_schema: str) -> Settings:
    if engine_name == "postgresql":
        base = postgres_url()
        assert base is not None
        # The search path is set through the connection URL rather than a connect
        # event, so the connection is never left mid-transaction.
        separator = "&" if "?" in base else "?"
        url = f"{base}{separator}options=-csearch_path%3D{pg_schema}"
    else:
        url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    return Settings(
        environment=Environment.TEST,
        data_directory=tmp_path / "data",
        database_url=url,
        backup_retain_count=3,
    )


@pytest.fixture
def engine(settings: Settings, engine_name: str, pg_schema: str) -> Iterator[Engine]:
    settings.ensure_directories()
    created = create_database_engine(settings)

    if engine_name == "postgresql":
        # Postgres permits a search path naming a schema that does not yet exist,
        # so the same engine can create it.
        with created.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{pg_schema}"'))

    Base.metadata.create_all(created)
    # Health and backup read the schema revision, so record one.
    with created.begin() as connection:
        connection.execute(
            text("CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(32) NOT NULL)")
        )
        connection.execute(text("DELETE FROM alembic_version"))
        connection.execute(text("INSERT INTO alembic_version VALUES ('test')"))

    yield created

    if engine_name == "postgresql":
        with created.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{pg_schema}" CASCADE'))
    created.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture
def db(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    session = session_factory()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def provisioned(db: Session, clock: FixedClock) -> dict[str, uuid.UUID]:
    """A provisioned business with an administrator."""
    service = SetupService(db, clock=clock)
    result = service.provision(
        SetupRequest(
            business_name="Nicholas Nickland Enterprise",
            administrator_username="proprietor",
            administrator_full_name="N. Nickland",
            administrator_password=ADMIN_PASSWORD,
            theme_preset="charcoal",
            tax_identifier="C0001234567",
            email="accounts@example.test",
        )
    )
    # Documents are issued throughout the suite by an administrator with no signature
    # image on file; the rule that refuses that is exercised by its own tests.
    db.add(Setting(business_id=result.business_id, key="documents.require_signature", value=False))
    db.flush()
    return {
        "business_id": result.business_id,
        "branch_id": result.branch_id,
        "warehouse_id": result.warehouse_id,
        "administrator_id": result.administrator_id,
    }


@pytest.fixture
def admin(db: Session, clock: FixedClock, provisioned: dict[str, uuid.UUID]) -> Actor:
    """The administrator, authenticated."""
    service = IdentityService(db, clock=clock)
    result = service.sign_in(
        "proprietor",
        ADMIN_PASSWORD,
        business_id=provisioned["business_id"],
        device="test-suite",
    )
    return result.actor


def make_actor(
    business_id: uuid.UUID,
    *,
    permissions: set[str] | None = None,
    branch_id: uuid.UUID | None = None,
) -> Actor:
    """An actor with an explicit permission set, for permission-denial tests."""
    return Actor(
        user_id=uuid.uuid4(),
        username="tester",
        full_name="Test Actor",
        business_id=business_id,
        branch_id=branch_id,
        permissions=frozenset(permissions if permissions is not None else ALL_CODES),
    )
