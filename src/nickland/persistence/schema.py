"""The schema brought to the current revision when the application starts. PRD §9.5.

A newly installed copy has no database; an upgraded copy has a database a revision or more
behind the code. Either way the standalone application applies the migrations before it
serves anything. Before changing an existing database it copies it aside, so an upgrade
that goes wrong can be undone by putting the copy back.

A step that shipped in an installer but never reached the main line is kept in
``migrations/retired``: a database it reached is taken back off it, then brought forward.

The LAN host does not upgrade itself: its schema is changed by its owner role with
``nickland-host upgrade``, and the host refuses to serve a schema that is behind.
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine

from nickland.platform.config import Settings

MIGRATIONS = Path(__file__).resolve().parent / "migrations"

RETIRED = {"b14d7c9a52e1": "3d034cf54ce5"}
"""Each retired step, and the step on the main line it was taken from."""


class NewerDataError(RuntimeError):
    """The database was last opened by a version later than this one."""

    def __init__(self) -> None:
        super().__init__(
            "This business was last opened with a newer version of Nickland ERP. "
            "Nothing has been changed. Install the latest version to open it."
        )


def _config(url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def _scripts() -> ScriptDirectory:
    return ScriptDirectory.from_config(_config("sqlite://"))


def head_revision() -> str | None:
    return _scripts().get_current_head()


def _known(revision: str) -> bool:
    return any(script.revision == revision for script in _scripts().walk_revisions())


def _leave_retired(url: str, revision: str) -> None:
    config = _config(url)
    config.set_main_option("path_separator", "newline")
    config.set_main_option(
        "version_locations", f"{MIGRATIONS / 'versions'}\n{MIGRATIONS / 'retired'}"
    )
    command.downgrade(config, RETIRED[revision])


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def is_current(engine: Engine) -> bool:
    return current_revision(engine) == head_revision()


def _copy_aside(settings: Settings, revision: str | None) -> Path | None:
    """A consistent copy of the SQLite database, taken before the schema changes."""
    source = settings.database_file
    if not settings.is_sqlite or not source.exists():
        return None
    settings.backup_directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    destination = settings.backup_directory / f"before-upgrade-{revision or 'empty'}-{stamp}.db"
    reader = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        writer = sqlite3.connect(destination)
        try:
            reader.backup(writer)
        finally:
            writer.close()
    finally:
        reader.close()
    return destination


def ensure_current(settings: Settings, engine: Engine) -> tuple[str | None, str | None]:
    """Apply any outstanding migrations. Returns the revisions before and after."""
    before = current_revision(engine)
    head = head_revision()
    if before == head:
        return before, head
    if before is not None and before not in RETIRED and not _known(before):
        raise NewerDataError
    if before is not None:
        _copy_aside(settings, before)
    url = engine.url.render_as_string(hide_password=False)
    if before in RETIRED:
        _leave_retired(url, before)
    command.upgrade(_config(url), "head")
    return before, current_revision(engine)


def restore_copy(copy: Path, settings: Settings) -> None:
    """Put a pre-upgrade copy back, for use while the application is stopped."""
    shutil.copy2(copy, settings.database_file)


__all__ = [
    "MIGRATIONS",
    "RETIRED",
    "NewerDataError",
    "current_revision",
    "ensure_current",
    "head_revision",
    "is_current",
    "restore_copy",
]
