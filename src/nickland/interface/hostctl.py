"""``nickland-host``: install, run and look after the LAN host. PRD §9.4, §9.5, §9.6.

    nickland-host certificates [--name erp-host] [--address 192.168.1.20]
    nickland-host roles --admin-url URL --owner-password-env VAR --service-password-env VAR
    nickland-host business add [--database NAME] [--admin-url URL]
    nickland-host business list
    nickland-host business remove KEY [--confirm-name NAME] [--admin-url URL]
    nickland-host business restore ARCHIVE [--database NAME] [--admin-url URL]
    nickland-host upgrade [--business KEY]
    nickland-host transfer --from C:\\path\\to\\nickland.db [--attachments DIR] [--business KEY]
    nickland-host serve
    nickland-host service --platform windows|linux
    nickland-host backup [--business KEY]
    nickland-host drill [--archive NAME] [--business KEY]
    nickland-host status

A host can hold several businesses, each in a PostgreSQL database of its own (ADR-0011).
The first is the database NICKLAND_DATABASE_URL names; ``business add`` makes another on
the same server. ``business remove`` deletes one, after a verified final backup kept in
``deleted-businesses/``, and ``business restore`` brings a deleted one back from it.
Commands that take ``--business`` act on every business without it, except ``transfer``
and ``drill``, which act on the first.

Every command reads the same settings as the service (``NICKLAND_*``), so the host is
configured once, in its environment or ``.env``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import create_engine, make_url, select, text
from sqlalchemy.engine import URL

from nickland.platform.businesses import (
    PRIMARY_KEY,
    BusinessRegistry,
    RegisteredBusiness,
)
from nickland.platform.config import DeploymentMode, Settings, get_settings

if TYPE_CHECKING:
    from nickland.interface.runtime import Runtime
    from nickland.persistence.roles import RolePlan

SERVICE_NAME = "NicklandERPHost"


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _targets(
    settings: Settings, key: str | None, *, every: bool
) -> list[tuple[RegisteredBusiness, Settings]]:
    """The businesses a command acts on, each with its own settings."""
    registry = BusinessRegistry(settings)
    if key:
        entry = registry.find(key)
        if entry is None:
            raise SystemExit(
                f"No business {key!r} on this host. See `nickland-host business list`."
            )
        entries = [entry]
    elif every:
        entries = registry.entries()
    else:
        entries = [entry for entry in registry.entries() if entry.key == PRIMARY_KEY]
    return [(entry, registry.settings_for(entry)) for entry in entries]


def _business_name(settings: Settings) -> str:
    try:
        from nickland.persistence.models import Business

        engine = create_engine(settings.resolved_database_url())
        with engine.connect() as connection:
            name = connection.execute(select(Business.trading_name, Business.name)).first()
        engine.dispose()
        if name:
            return str(name[0] or name[1])
    except Exception:  # the database may not exist yet
        pass
    return "Nickland ERP"


# -- certificates ---------------------------------------------------------------------


def certificates(settings: Settings, arguments: argparse.Namespace) -> int:
    from nickland.platform.tls import provision

    status = provision(
        settings.tls_directory,
        business=_business_name(settings),
        names=arguments.name or [],
        addresses=arguments.address or [],
    )
    print("Server certificate issued.")
    print(f"  Names:       {', '.join(status.names)}")
    print(f"  Addresses:   {', '.join(status.addresses)}")
    print(f"  Valid until: {status.not_after:%d %B %Y}")
    print(f"  Fingerprint: {status.fingerprint}")
    print()
    print("On each client, set NICKLAND_HOST_FINGERPRINT to this fingerprint, or install")
    print(f"{settings.tls_directory / 'authority.pem'} as a trusted root.")
    return 0


# -- database roles -------------------------------------------------------------------


def roles(settings: Settings, arguments: argparse.Namespace) -> int:
    from nickland.persistence.roles import RolePlan

    database = arguments.database or (
        make_url(settings.database_url).database if settings.database_url else None
    )
    if not database:
        return _fail("Name the database with --database, or set NICKLAND_DATABASE_URL.")
    plan = RolePlan(database=database, owner=arguments.owner, service=arguments.service)
    owner_password = os.environ.get(arguments.owner_password_env or "", "")
    service_password = os.environ.get(arguments.service_password_env or "", "")
    if not owner_password or not service_password:
        return _fail(
            "Put the two passwords in environment variables and name them with "
            "--owner-password-env and --service-password-env; they are never typed on the "
            "command line."
        )
    statements = (
        plan.owner_statements(owner_password)
        + plan.transfer_statements()
        + plan.service_statements(service_password)
    )
    if not arguments.apply:
        for statement in statements:
            print(
                statement.replace(owner_password, "********").replace(service_password, "********")
                + ";"
            )
        print()
        print("\n".join(plan.hba_lines()))
        print("\nRun again with --apply and --admin-url to carry these out.")
        return 0
    if not arguments.admin_url:
        return _fail("--apply needs --admin-url: a superuser connection to the database.")
    engine = create_engine(arguments.admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        for statement in statements:
            connection.execute(text(statement))
    engine.dispose()
    print(f"Roles {plan.owner} (schema owner) and {plan.service} (service) are in place.")
    print("\n".join(plan.hba_lines()))
    return 0


# -- schema ---------------------------------------------------------------------------


def _upgrade_one(settings: Settings) -> bool:
    from alembic import command
    from alembic.config import Config

    url = settings.migration_database_url or settings.database_url
    if not url:
        return False
    root = Path(__file__).resolve().parents[1] / "persistence" / "migrations"
    config = Config()
    config.set_main_option("script_location", str(root))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "head")
    return True


def upgrade(settings: Settings, arguments: argparse.Namespace) -> int:
    for entry, business in _targets(settings, arguments.business, every=True):
        if not _upgrade_one(business):
            return _fail("Set NICKLAND_MIGRATION_DATABASE_URL to the schema owner's URL.")
        print(f"Business {entry.key}: the schema is at the current revision.")
    return 0


# -- transfer -------------------------------------------------------------------------


def transfer(settings: Settings, arguments: argparse.Namespace) -> int:
    from nickland.persistence.transfer import TransferRefusedError, copy_files
    from nickland.persistence.transfer import transfer as copy_database

    ((_, settings),) = _targets(settings, arguments.business, every=False)
    source_file = Path(arguments.source).expanduser()
    if not source_file.is_file():
        return _fail(f"No standalone database at {source_file}.")
    url = settings.migration_database_url or settings.database_url
    if not url or not url.startswith("postgresql"):
        return _fail("Set NICKLAND_DATABASE_URL (or the migration URL) to the host's database.")
    source = create_engine(f"sqlite+pysqlite:///{source_file}")
    target = create_engine(url)
    try:
        report = copy_database(source, target)
    except TransferRefusedError as refusal:
        return _fail(str(refusal))
    finally:
        source.dispose()
        target.dispose()
    attachments = (
        Path(arguments.attachments)
        if arguments.attachments
        else (source_file.parent / "attachments")
    )
    copy_files(attachments, settings.attachment_directory, report)
    print(f"Copied {report.rows} rows in {len(report.tables)} tables and {report.files} files.")
    if not report.agrees:
        print("These did not arrive intact: " + ", ".join(report.disagreements), file=sys.stderr)
        return 1
    print("Every table and file was verified against the standalone copy.")
    return 0


# -- serving --------------------------------------------------------------------------


def host_runtime(settings: Settings) -> Runtime:
    """The host's runtime, with a one-time setup code if the business is not yet set up.

    The host listens on the network and has no desktop window to hold a local token, so
    without the code any computer that reached it first could complete setup and become
    its administrator. The code is shown only on the host, to the person who started it.
    """
    from nickland.application.services.setup import SetupService
    from nickland.interface.application import build_runtime
    from nickland.interface.dependencies import issue_setup_code

    runtime = build_runtime(settings)
    session = runtime.session_factory()
    try:
        if SetupService(session).is_required():
            runtime.setup_code = issue_setup_code()
    finally:
        session.close()
    return runtime


def _announce_setup_code(code: str) -> None:
    from nickland.platform.logging import get_logger

    print(
        "\n".join(
            [
                "",
                "This host has not been set up yet. To set it up, open the application from",
                "any workstation and enter this one-time setup code when asked:",
                "",
                f"    {code}",
                "",
                "The code changes each time the host starts, until setup is complete.",
                "",
            ]
        ),
        flush=True,
    )
    # A host run as a service has no console anyone watches; its log is where the
    # operator finds the code. It is worth nothing once setup is done.
    get_logger(__name__).warning("Setup is outstanding. One-time setup code: %s", code)


def serve(settings: Settings, arguments: argparse.Namespace) -> int:
    import uvicorn

    from nickland.interface.application import create_application
    from nickland.interface.static import interface_root
    from nickland.persistence.schema import is_current
    from nickland.platform.tls import CertificateSet

    problems = settings.lan_host_problems()
    if not problems:
        for entry, business in _targets(settings, None, every=True):
            engine = create_engine(business.resolved_database_url())
            try:
                if not is_current(engine):
                    problems.append(
                        f"Business {entry.key}: the schema is behind this version: "
                        "run `nickland-host upgrade`."
                    )
            except Exception as error:
                problems.append(f"Business {entry.key}: its database cannot be reached: {error}")
            finally:
                engine.dispose()
    if problems:
        return _fail("The host cannot serve yet:\n  " + "\n  ".join(problems))
    files = CertificateSet(settings.tls_directory)
    runtime = host_runtime(settings)
    if runtime.setup_code is not None:
        _announce_setup_code(runtime.setup_code)
    application = create_application(runtime=runtime, static_root=interface_root())
    uvicorn.run(
        application,
        host=arguments.host or "0.0.0.0",
        port=arguments.port or settings.lan_port,
        ssl_certfile=str(files.certificate),
        ssl_keyfile=str(files.key),
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=20,
        ws="none",
    )
    return 0


def service(settings: Settings, arguments: argparse.Namespace) -> int:
    """The service definition that keeps the host running and restarts it if it stops."""
    executable = Path(sys.executable)
    if arguments.platform == "linux":
        print(
            "\n".join(
                [
                    "[Unit]",
                    "Description=Nickland ERP host service",
                    "After=network-online.target postgresql.service",
                    "Requires=postgresql.service",
                    "",
                    "[Service]",
                    f"ExecStart={executable} -m nickland.interface.hostctl serve",
                    f"WorkingDirectory={settings.data_directory}",
                    "Environment=NICKLAND_DEPLOYMENT_MODE=lan_host",
                    "Restart=always",
                    "RestartSec=5",
                    "TimeoutStopSec=30",
                    "",
                    "[Install]",
                    "WantedBy=multi-user.target",
                ]
            )
        )
        return 0
    print(
        "\n".join(
            [
                "<service>",
                f"  <id>{SERVICE_NAME}</id>",
                "  <name>Nickland ERP host</name>",
                "  <description>Serves Nickland ERP to the workstations on this network."
                "</description>",
                f"  <executable>{executable}</executable>",
                "  <arguments>-m nickland.interface.hostctl serve</arguments>",
                f"  <workingdirectory>{settings.data_directory}</workingdirectory>",
                '  <env name="NICKLAND_DEPLOYMENT_MODE" value="lan_host"/>',
                "  <depend>postgresql-x64-16</depend>",
                "  <startmode>Automatic</startmode>",
                '  <onfailure action="restart" delay="5 sec"/>',
                '  <onfailure action="restart" delay="30 sec"/>',
                "  <stoptimeout>30 sec</stoptimeout>",
                f"  <logpath>{settings.log_directory}</logpath>",
                '  <log mode="roll-by-size"><sizeThreshold>10240</sizeThreshold>'
                "<keepFiles>8</keepFiles></log>",
                "</service>",
            ]
        )
    )
    print(
        "\n<!-- Save as NicklandERPHost.xml beside WinSW renamed NicklandERPHost.exe, then run "
        "`NicklandERPHost.exe install` as an administrator. -->",
        file=sys.stderr,
    )
    return 0


# -- operations -----------------------------------------------------------------------


def _system(settings: Settings):  # type: ignore[no-untyped-def]
    from nickland.application.context import SystemActor
    from nickland.persistence.engine import create_database_engine, create_session_factory
    from nickland.persistence.models import Business

    engine = create_database_engine(settings)
    session = create_session_factory(engine)()
    business = session.scalar(select(Business.id))
    if business is None:
        raise SystemExit("The business has not been set up.")
    return engine, session, SystemActor(business_id=business, reason="Host administration")


def backup(settings: Settings, arguments: argparse.Namespace) -> int:
    from nickland.application.services.backup import BackupService

    verified = True
    for entry, business in _targets(settings, arguments.business, every=True):
        try:
            engine, session, actor = _system(business)
        except SystemExit as unset:
            print(f"Business {entry.key}: {unset}")
            continue
        try:
            outcome = BackupService(session, engine, business).run(actor, trigger="manual")
            session.commit()
        finally:
            session.close()
            engine.dispose()
        print(
            f"Business {entry.key}: {outcome.path.name}: {outcome.size_bytes} bytes. {outcome.note}"
        )
        verified = verified and outcome.verified
    return 0 if verified else 1


def drill(settings: Settings, arguments: argparse.Namespace) -> int:
    from nickland.application.services.backup import BackupService

    ((_, settings),) = _targets(settings, arguments.business, every=False)
    engine, session, actor = _system(settings)
    try:
        report = BackupService(session, engine, settings).drill(actor, arguments.archive)
        session.commit()
    finally:
        session.close()
        engine.dispose()
    print(
        f"{report.archive}: {report.tables} tables, {report.rows} rows and {report.files} "
        f"attachments restored and compared in {report.seconds:.1f} s."
    )
    if not report.reproduced:
        print(
            "Mismatched: " + ", ".join(report.table_mismatches + report.file_mismatches),
            file=sys.stderr,
        )
        return 1
    print("The backup reproduces the dataset and its attachments.")
    return 0


def status(settings: Settings, _: argparse.Namespace) -> int:
    from nickland.platform.tls import inspect

    certificate = inspect(settings.tls_directory)
    report = {
        "deployment_mode": settings.deployment_mode.value,
        "problems": settings.lan_host_problems(),
        "businesses": [
            {"key": entry.key, "database": business.resolved_database_url().rsplit("/", 1)[-1]}
            for entry, business in _targets(settings, None, every=True)
        ],
        "certificate": {
            "fingerprint": certificate.fingerprint,
            "valid_until": certificate.not_after.isoformat(),
            "names": certificate.names,
            "addresses": certificate.addresses,
        }
        if certificate
        else None,
    }
    print(json.dumps(report, indent=2))
    return 0 if not report["problems"] else 1


# -- businesses -----------------------------------------------------------------------


def business(settings: Settings, arguments: argparse.Namespace) -> int:
    if arguments.action == "list":
        return _list_businesses(settings)
    if arguments.action == "remove":
        return _remove_business(settings, arguments)
    if arguments.action == "restore":
        return _restore_business(settings, arguments)
    return _add_business(settings, arguments)


def _list_businesses(settings: Settings) -> int:
    from nickland.application.services.directory import describe_business
    from nickland.persistence.engine import create_database_engine, create_session_factory

    for entry, business_settings in _targets(settings, None, every=True):
        url = business_settings.resolved_database_url()
        try:
            engine = create_database_engine(business_settings)
            session = create_session_factory(engine)()
            try:
                card = describe_business(session)
            finally:
                session.close()
                engine.dispose()
            name = "(not set up)" if card.setup_required else (card.name or "")
        except Exception as error:
            name = f"(cannot be read: {str(error).splitlines()[0][:80]})"
        print(f"{entry.key:<10} {make_url(url).database or '':<28} {name}")
    from nickland.application.services.retirement import deleted_businesses

    kept = deleted_businesses(BusinessRegistry(settings).deleted_directory)
    if kept:
        print()
        print("Deleted, with a final backup kept (nickland-host business restore ARCHIVE):")
        for item in kept:
            when = f"{item.deleted_at:%d %b %Y %H:%M}" if item.deleted_at else ""
            print(f"  {item.file:<48} {when:<18} {item.name}")
    return 0


def _host_owner(settings: Settings) -> tuple[str, str, str] | str:
    """The owner's URL and the two role names, or why they cannot be had."""
    if settings.deployment_mode is not DeploymentMode.LAN_HOST:
        return (
            "Set NICKLAND_DEPLOYMENT_MODE=lan_host on the host. A standalone installation "
            "adds, deletes and restores a business from its own window."
        )
    owner_url = settings.migration_database_url
    if not owner_url or not settings.database_url:
        return (
            "Set NICKLAND_DATABASE_URL and NICKLAND_MIGRATION_DATABASE_URL first: a business's "
            "database is created, upgraded and dropped by the schema owner."
        )
    service = make_url(settings.database_url).username or "nickland_service"
    owner = make_url(owner_url).username or "nickland_owner"
    return owner_url, owner, service


def _statements(url: str | URL, statements: list[str]) -> None:
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            for statement in statements:
                connection.execute(text(statement))
    finally:
        engine.dispose()


def _make_database(
    settings: Settings,
    database: str,
    administrator: str,
    roles: tuple[str, str, str],
    *,
    filled_from: Path | None = None,
) -> str | None:
    """Create a business's database, give the service its rights and bring the schema
    to the current revision, restoring a dump into it first if one is given.

    Returns why it could not be done, having dropped the half-made database again.
    """
    from nickland.persistence import pgtools
    from nickland.persistence.roles import RolePlan

    owner_url, owner, service = roles
    plan = RolePlan(database=database, owner=owner, service=service)
    target = make_url(administrator).set(database=database)
    try:
        _statements(administrator, [plan.create_statement()])
    except Exception as error:
        return f"The database {database} could not be created: {error}"
    try:
        _statements(target, plan.grant_statements())
        if filled_from is not None:
            # Restored as the owner, so the default privileges just granted apply.
            pgtools.restore(owner_url, filled_from, database, directory=settings.postgres_bin)
        scratch = BusinessRegistry(settings).settings_for(
            RegisteredBusiness(key="new", folder=settings.data_directory, database=database)
        )
        if not _upgrade_one(scratch):
            raise RuntimeError("The schema owner's URL is not set.")
        _statements(target, plan.append_only_statements())
    except Exception as error:
        with contextlib.suppress(Exception):
            _statements(administrator, [plan.drop_statement()])
        return (
            f"The database {database} could not be made ready, and was removed: {error}\n"
            "If the schema owner may not grant rights in it, run again with --admin-url, a "
            "superuser connection."
        )
    return None


def _add_business(settings: Settings, arguments: argparse.Namespace) -> int:
    """A new database on the host's server, for a business of its own. ADR-0011.

    The database is created and owned by the schema owner, the service role is given
    rights to its rows, its schema is brought to the current revision, and it is added
    to the host's list of businesses. The running host serves it without a restart. It
    is set up from any workstation with the one-time code printed here.
    """
    import secrets

    from nickland.interface.runtime import issue_setup_code
    from nickland.persistence.roles import RolePlan
    from nickland.platform.businesses import setup_code_digest

    found = _host_owner(settings)
    if isinstance(found, str):
        return _fail(found)
    owner_url, owner, service = found
    database = arguments.database or f"nickland_{secrets.token_hex(4)}"
    registry = BusinessRegistry(settings)
    if any(entry.database == database for entry in registry.entries()):
        return _fail(f"The database {database} already holds a business.")
    problem = _make_database(settings, database, arguments.admin_url or owner_url, found)
    if problem:
        return _fail(problem)
    code = issue_setup_code()
    entry = registry.add(database=database, setup_code_digest=setup_code_digest(code))
    print(f"Business {entry.key} added, in the database {database}.")
    print()
    print("Set it up from any workstation: choose it on the list of businesses, then enter")
    print("this one-time setup code when asked:")
    print()
    print(f"    {code}")
    print()
    print("If pg_hba.conf names each database, add these lines and reload PostgreSQL:")
    print("\n".join(RolePlan(database=database, owner=owner, service=service).hba_lines()))
    return 0


def _remove_business(settings: Settings, arguments: argparse.Namespace) -> int:
    """Delete a business from the host, after a verified final backup. ADR-0011.

    The deletion is recorded in the business's own trail and every session in it ended;
    the backup is kept in ``deleted-businesses/``; the business leaves the list, so the
    running host stops serving it within seconds; then its database is dropped.
    """
    from nickland.application.context import SystemActor
    from nickland.application.services import retirement
    from nickland.application.services.directory import describe_business
    from nickland.persistence.engine import (
        create_database_engine,
        create_session_factory,
        unit_of_work,
    )
    from nickland.persistence.models import Business
    from nickland.persistence.roles import RolePlan
    from nickland.platform.clock import SystemClock

    found = _host_owner(settings)
    if isinstance(found, str):
        return _fail(found)
    owner_url, owner, service = found
    if arguments.key == PRIMARY_KEY:
        return _fail(
            "The first business is the database NICKLAND_DATABASE_URL names, and stays. "
            "Remove the businesses added with nickland-host business add."
        )
    registry = BusinessRegistry(settings)
    entry = registry.find(arguments.key)
    if entry is None or entry.database is None:
        return _fail(
            f"No business {arguments.key!r} on this host. See nickland-host business list."
        )
    own = registry.settings_for(entry)
    engine = create_database_engine(own)
    session_factory = create_session_factory(engine)
    clock = SystemClock()
    try:
        session = session_factory()
        try:
            card = describe_business(session)
        finally:
            session.close()
        expected = arguments.key if card.setup_required else (card.name or "")
        typed = arguments.confirm_name
        if typed is None:
            typed = input(f"Type {expected!r} to delete this business: ").strip()
        if typed != expected:
            return _fail("Nothing was deleted: the name typed does not match.")
        archive = None
        if not card.setup_required:
            with unit_of_work(session_factory) as session:
                business_id = session.scalar(
                    select(Business.id).order_by(Business.created_at).limit(1)
                )
                assert business_id is not None
                actor = SystemActor(business_id=business_id, reason="Deleted on the host")
                retirement.record_deletion(session, actor, clock, expected)
            try:
                archive = retirement.take_final_backup(
                    session_factory,
                    engine,
                    own,
                    clock,
                    destination=registry.deleted_directory,
                    key=entry.key,
                    name=expected,
                    deleted_by="The host's operator",
                )
            except Exception as error:
                retirement.record_deletion_failed(session_factory, actor, clock, expected, error)
                raise
    except Exception as error:
        return _fail(f"Nothing was deleted: {error}")
    finally:
        engine.dispose()
    registry.remove(entry.key)
    if archive is not None:
        print(f"Final backup kept: {archive}")
    plan = RolePlan(database=entry.database, owner=owner, service=service)
    problem = _drop(plan, arguments.admin_url or owner_url, wait=arguments.wait)
    if problem:
        print(f"Business {entry.key} is no longer served, but its database remains: {problem}")
        print(f"Drop it once nothing is connected: DROP DATABASE {entry.database};")
        return 1
    print(f"Business {entry.key} deleted, and its database {entry.database} dropped.")
    return 0


def _drop(plan: RolePlan, administrator: str, *, wait: float) -> str | None:
    """Drop a business's database, waiting for the running host to let it go.

    The host checks its list of businesses every few seconds and closes a removed one's
    connections; a database still held after the wait is dropped by force, which needs
    a role allowed to end other sessions.
    """
    deadline = time.monotonic() + wait
    while True:
        try:
            _statements(administrator, [plan.drop_statement()])
            return None
        except Exception as error:
            if "other users" not in str(error) or time.monotonic() >= deadline:
                break
            time.sleep(2)
    try:
        _statements(administrator, [plan.drop_statement() + " WITH (FORCE)"])
        return None
    except Exception as error:
        return str(error).splitlines()[0][:200]


def _restore_business(settings: Settings, arguments: argparse.Namespace) -> int:
    """Bring a deleted business back onto the host from its final backup. ADR-0011.

    The backup's dump is restored into a new database of its own, which is then given
    the service's rights and the current schema, and its attachments into a new folder.
    The business comes back already set up, with its own users and records.
    """
    import secrets
    import tempfile
    import zipfile

    from nickland.application.services import retirement
    from nickland.application.services.backup import verify_archive
    from nickland.persistence.engine import create_database_engine, create_session_factory
    from nickland.platform.clock import SystemClock

    found = _host_owner(settings)
    if isinstance(found, str):
        return _fail(found)
    owner_url, _, _ = found
    archive = Path(arguments.archive)
    if not archive.is_file():
        candidate = BusinessRegistry(settings).deleted_directory / archive.name
        if not candidate.is_file():
            return _fail(f"No backup at {archive}. See nickland-host business list.")
        archive = candidate
    verified, note = verify_archive(archive, postgres_bin=settings.postgres_bin)
    if not verified:
        return _fail(f"The backup did not verify, and was not restored: {note}")
    database = arguments.database or f"nickland_{secrets.token_hex(4)}"
    registry = BusinessRegistry(settings)
    if any(entry.database == database for entry in registry.entries()):
        return _fail(f"The database {database} already holds a business.")
    with zipfile.ZipFile(archive) as bundle, tempfile.TemporaryDirectory() as staging:
        names = bundle.namelist()
        if "database/nickland.dump" not in names:
            return _fail(
                "This backup is of a standalone business. Bring it onto the host with "
                "nickland-host transfer, from the nickland.db inside it."
            )
        dump = Path(staging) / "nickland.dump"
        with bundle.open("database/nickland.dump") as source, dump.open("wb") as target:
            target.write(source.read())
        problem = _make_database(
            settings, database, arguments.admin_url or owner_url, found, filled_from=dump
        )
        if problem:
            return _fail(problem)
        entry = registry.add(database=database)
        root = entry.folder.resolve()
        for member in names:
            if member.startswith("attachments/") and not member.endswith("/"):
                destination = entry.folder / member
                if not destination.resolve().is_relative_to(root):
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source, destination.open("wb") as target:
                    target.write(source.read())
    own = registry.settings_for(entry)
    engine = create_database_engine(own)
    try:
        name = retirement.record_restored(create_session_factory(engine), SystemClock(), archive)
    finally:
        engine.dispose()
    if archive.parent == registry.deleted_directory:
        retirement.keep_beside(archive, own.backup_directory)
    print(f"Business {entry.key} ({name}) restored, in the database {database}.")
    print("Its users sign in as before. The running host serves it without a restart.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nickland-host", description="Install, run and look after a Nickland ERP LAN host."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    issue = commands.add_parser("certificates", help="Issue the host's TLS certificate")
    issue.add_argument("--name", action="append", help="A name clients use for the host")
    issue.add_argument("--address", action="append", help="An address clients use")

    grant = commands.add_parser("roles", help="Create the owner and service database roles")
    grant.add_argument("--database")
    grant.add_argument("--owner", default="nickland_owner")
    grant.add_argument("--service", default="nickland_service")
    grant.add_argument("--owner-password-env")
    grant.add_argument("--service-password-env")
    grant.add_argument("--admin-url")
    grant.add_argument("--apply", action="store_true")

    companies = commands.add_parser("business", help="Add, list, remove or restore businesses")
    company_actions = companies.add_subparsers(dest="action", required=True)
    addition = company_actions.add_parser("add", help="Add a business in a database of its own")
    addition.add_argument("--database", help="The new database's name")
    addition.add_argument("--admin-url", help="A superuser connection, if the owner cannot grant")
    company_actions.add_parser("list", help="List the businesses")
    removal = company_actions.add_parser("remove", help="Delete a business, after a final backup")
    removal.add_argument("key", help="The business's key, from business list")
    removal.add_argument("--confirm-name", help="The business's name, to skip the question")
    removal.add_argument("--admin-url", help="A superuser connection, to drop the database")
    removal.add_argument("--wait", type=float, default=30.0, help=argparse.SUPPRESS)
    revival = company_actions.add_parser(
        "restore", help="Bring a deleted business back from its final backup"
    )
    revival.add_argument("archive", help="The final backup, from business list")
    revival.add_argument("--database", help="The new database's name")
    revival.add_argument("--admin-url", help="A superuser connection, if the owner cannot grant")

    lift = commands.add_parser("upgrade", help="Bring the schema to the current revision")
    lift.add_argument("--business", help="One business only, by its key")

    move = commands.add_parser("transfer", help="Move a standalone database onto the host")
    move.add_argument("--from", dest="source", required=True)
    move.add_argument("--attachments")
    move.add_argument("--business", help="The business to move it into, by its key")

    run = commands.add_parser("serve", help="Serve clients over TLS")
    run.add_argument("--host")
    run.add_argument("--port", type=int)

    unit = commands.add_parser("service", help="Print the service definition")
    unit.add_argument("--platform", choices=("windows", "linux"), default="windows")

    save = commands.add_parser("backup", help="Take and verify a backup now")
    save.add_argument("--business", help="One business only, by its key")
    practice = commands.add_parser("drill", help="Restore a backup aside and compare it")
    practice.add_argument("--archive")
    practice.add_argument("--business", help="The business to drill, by its key")
    commands.add_parser("status", help="Report what the host needs")

    arguments = parser.parse_args(argv)
    from nickland.platform.frozen import prepare

    prepare()
    settings = get_settings()
    if arguments.command in ("serve", "status") and (
        settings.deployment_mode is not DeploymentMode.LAN_HOST
    ):
        return _fail("Set NICKLAND_DEPLOYMENT_MODE=lan_host on the host.")
    settings.ensure_directories()
    handler = {
        "certificates": certificates,
        "roles": roles,
        "business": business,
        "upgrade": upgrade,
        "transfer": transfer,
        "serve": serve,
        "service": service,
        "backup": backup,
        "drill": drill,
        "status": status,
    }[arguments.command]
    return handler(settings, arguments)


if __name__ == "__main__":
    raise SystemExit(main())
