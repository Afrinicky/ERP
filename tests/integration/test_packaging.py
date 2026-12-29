"""What an installed copy relies on: the schema created on first start and upgraded with a
copy taken first, the bundle found when frozen, and the self-test the installer build
runs before it packages."""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select, text

from nickland.application.services.documents import DocumentRecordService
from nickland.application.services.identity import IdentityService
from nickland.application.services.profile import ProfileService
from nickland.application.services.setup import SetupRequest, SetupService
from nickland.documents.service import DocumentRenderService
from nickland.domain.documents import DocumentKind
from nickland.persistence.document_models import DocumentAcknowledgement, IssuedDocument
from nickland.persistence.engine import create_database_engine, create_session_factory
from nickland.persistence.schema import (
    MIGRATIONS,
    RETIRED,
    NewerDataError,
    _config,
    current_revision,
    ensure_current,
    head_revision,
    is_current,
)
from nickland.platform.clock import FixedClock
from nickland.platform.config import Environment, Settings, reset_settings_cache
from nickland.platform.frozen import bundle_root, prepare
from tests.conftest import ADMIN_PASSWORD

SIGNATURE = b"\x89PNG\r\n\x1a\n-- strokes of a signature --"

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def standalone(tmp_path: Path) -> Settings:
    settings = Settings(environment=Environment.TEST, data_directory=tmp_path / "data")
    settings.ensure_directories()
    return settings


class TestFirstStart:
    def test_a_new_installation_is_given_the_current_schema(self, standalone: Settings) -> None:
        engine = create_database_engine(standalone)
        try:
            before, after = ensure_current(standalone, engine)
            assert before is None and after == head_revision()
            assert is_current(engine)
            assert list(standalone.backup_directory.iterdir()) == []
        finally:
            engine.dispose()

    def test_an_upgrade_copies_the_database_aside_first(self, standalone: Settings) -> None:
        engine = create_database_engine(standalone)
        try:
            ensure_current(standalone, engine)
            command.downgrade(_config(str(engine.url)), "-1")
            behind = current_revision(engine)
            assert behind != head_revision()
            before, after = ensure_current(standalone, engine)
            assert (before, after) == (behind, head_revision())
            copies = list(standalone.backup_directory.glob("before-upgrade-*.db"))
            assert len(copies) == 1 and behind in copies[0].name
        finally:
            engine.dispose()

    def test_an_upgrade_keeps_what_points_at_a_rebuilt_table(
        self, standalone: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SQLite alters a table by rebuilding it: rows pointing at it must survive that."""
        engine = create_database_engine(standalone)
        try:
            ensure_current(standalone, engine)
            clock = FixedClock(datetime(2026, 11, 5, 9, 30, tzinfo=UTC))
            with create_session_factory(engine)() as db:
                made = SetupService(db, clock=clock).provision(
                    SetupRequest(
                        business_name="Upgrade Test",
                        administrator_username="proprietor",
                        administrator_full_name="P. Proprietor",
                        administrator_password=ADMIN_PASSWORD,
                        theme_preset="charcoal",
                    )
                )
                actor = (
                    IdentityService(db, clock=clock)
                    .sign_in("proprietor", ADMIN_PASSWORD, business_id=made.business_id)
                    .actor
                )
                # The proprietor signs what they issue.
                ProfileService(db).set_signature(actor, SIGNATURE, "image/png")
                records = DocumentRecordService(db, clock=clock)
                context = records.sample_context(made.business_id, DocumentKind.DELIVERY_NOTE)
                issued = DocumentRenderService(db, clock=clock).issue(
                    actor, "delivery_note", context
                )
                records.acknowledge(actor, issued.id, recipient_name="A. Mensah")
                db.commit()

            # As run from the command line: the engine is the application's own, with
            # foreign keys enforced.
            monkeypatch.setenv("NICKLAND_DATA_DIRECTORY", str(standalone.data_directory))
            monkeypatch.setenv("NICKLAND_ENVIRONMENT", "test")
            reset_settings_cache()
            config = Config()
            config.set_main_option("script_location", str(MIGRATIONS))
            try:
                command.downgrade(config, "-1")
                command.upgrade(config, "head")
            finally:
                reset_settings_cache()
            assert current_revision(engine) == head_revision()

            with create_session_factory(engine)() as db:
                assert db.scalar(select(func.count()).select_from(DocumentAcknowledgement)) == 1
        finally:
            engine.dispose()


def _with_retired(url: str) -> Config:
    config = _config(url)
    config.set_main_option("path_separator", "newline")
    config.set_main_option(
        "version_locations", f"{MIGRATIONS / 'versions'}\n{MIGRATIONS / 'retired'}"
    )
    return config


class TestRetiredStep:
    """An installer built from a branch that was never merged left its own step behind."""

    def test_the_main_line_has_one_end_and_no_retired_step(self) -> None:
        def steps(folder: str) -> set[str]:
            return {path.name.split("_")[0] for path in (MIGRATIONS / folder).glob("*.py")}

        assert head_revision() in steps("versions")
        assert steps("retired") == set(RETIRED)
        assert not steps("versions") & set(RETIRED)

    def test_a_database_it_reached_is_brought_forward_whole(self, standalone: Settings) -> None:
        engine = create_database_engine(standalone)
        try:
            ensure_current(standalone, engine)
            clock = FixedClock(datetime(2026, 11, 5, 9, 30, tzinfo=UTC))
            with create_session_factory(engine)() as db:
                made = SetupService(db, clock=clock).provision(
                    SetupRequest(
                        business_name="Upgrade Test",
                        administrator_username="proprietor",
                        administrator_full_name="P. Proprietor",
                        administrator_password=ADMIN_PASSWORD,
                        theme_preset="charcoal",
                    )
                )
                actor = (
                    IdentityService(db, clock=clock)
                    .sign_in("proprietor", ADMIN_PASSWORD, business_id=made.business_id)
                    .actor
                )
                ProfileService(db).set_signature(actor, SIGNATURE, "image/png")
                records = DocumentRecordService(db, clock=clock)
                context = records.sample_context(made.business_id, DocumentKind.DELIVERY_NOTE)
                renderer = DocumentRenderService(db, clock=clock)
                first = renderer.issue(actor, "delivery_note", replace(context, number="DN-1"))
                second = renderer.issue(actor, "delivery_note", replace(context, number="DN-2"))
                # A number that already reads as the first one marked with its revision.
                other = renderer.issue(actor, "delivery_note", replace(context, number="DN-1/1"))
                records.acknowledge(actor, first.id, recipient_name="A. Mensah")
                sent = {item.id: item.content_hash for item in (first, second, other)}
                replaced_id, standing_id, other_id = first.id, second.id, other.id
                db.commit()

            # As the retired version left it: one number, corrected once.
            step, main_line = next(iter(RETIRED.items()))
            url = str(engine.url)
            command.downgrade(_config(url), main_line)
            command.upgrade(_with_retired(url), step)
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE issued_documents SET number = 'DN-1', revision = 2, "
                        "supersedes_fk = (SELECT id FROM issued_documents WHERE number = 'DN-1') "
                        "WHERE number = 'DN-2'"
                    )
                )

            assert ensure_current(standalone, engine) == (step, head_revision())
            assert list(standalone.backup_directory.glob(f"before-upgrade-{step}-*.db"))
            with create_session_factory(engine)() as db:
                kept = {row.id: row for row in db.scalars(select(IssuedDocument))}
                assert {key: row.content_hash for key, row in kept.items()} == sent
                assert kept[standing_id].number == "DN-1"
                assert kept[replaced_id].number == "DN-1/1-2"
                assert kept[other_id].number == "DN-1/1"
                assert db.scalar(select(func.count()).select_from(DocumentAcknowledgement)) == 1
            columns = {item["name"] for item in inspect(engine).get_columns("issued_documents")}
            assert columns == {column.name for column in IssuedDocument.__table__.columns}
        finally:
            engine.dispose()

    def test_data_from_a_newer_version_is_left_alone(self, standalone: Settings) -> None:
        engine = create_database_engine(standalone)
        try:
            ensure_current(standalone, engine)
            with engine.begin() as connection:
                connection.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
            with pytest.raises(NewerDataError, match="newer version"):
                ensure_current(standalone, engine)
            assert current_revision(engine) == "ffffffffffff"
        finally:
            engine.dispose()


class TestBundle:
    def test_from_source_there_is_no_bundle_and_nothing_to_prepare(self) -> None:
        assert bundle_root() is None
        prepare()

    def test_a_frozen_bundle_is_found_and_its_libraries_announced(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "gtk" / "etc" / "fonts").mkdir(parents=True)
        (tmp_path / "ui").mkdir()
        (tmp_path / "ui" / "index.html").write_text("<!doctype html>")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        monkeypatch.delenv("WEASYPRINT_DLL_DIRECTORIES", raising=False)
        monkeypatch.delenv("FONTCONFIG_PATH", raising=False)
        monkeypatch.setattr("os.add_dll_directory", lambda _: None, raising=False)
        from nickland.interface.static import interface_root

        assert bundle_root() == tmp_path
        prepare()
        import os

        assert os.environ["WEASYPRINT_DLL_DIRECTORIES"] == str(tmp_path / "gtk")
        assert os.environ["FONTCONFIG_PATH"] == str(tmp_path / "gtk" / "etc" / "fonts")
        assert interface_root() == tmp_path / "ui"


@pytest.mark.skipif(
    not (ROOT / "ui" / "dist" / "index.html").is_file(), reason="the interface has not been built"
)
def test_the_self_test_finds_the_interface_and_draws_a_pdf(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from nickland.desktop.__main__ import self_test

    assert self_test() == 0
    assert '"pdf": true' in capsys.readouterr().out


def test_an_upgrade_replaces_the_program_whole() -> None:
    script = (ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
    cleared = script.split("[InstallDelete]")[1].split("[")[0]
    assert 'Name: "{app}\\_internal"' in cleared


def test_the_packaging_files_are_present() -> None:
    for relative in (
        "packaging/nickland.spec",
        "packaging/installer.iss",
        "packaging/entry_desktop.py",
        "packaging/entry_host.py",
        "packaging/assets/nickland.ico",
        ".github/workflows/build-windows-installer.yml",
    ):
        assert (ROOT / relative).is_file(), relative
