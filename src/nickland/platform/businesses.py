"""The businesses one installation holds. ADR-0011.

Each business is kept apart from every other: its own database, its own attachments and
its own backups, in its own folder. The first business lives in the data directory
itself, where an installation has always kept it. Each business added later has a
folder under ``businesses/``, listed in ``businesses.json``. The list records where a
business is kept and nothing else; no record of one business refers to another.

Any business can be deleted, the first included. Its final backup is kept under
``deleted-businesses/``, and the list then says the first business is gone. An
installation always holds at least one business: deleting the last leaves a new, empty
first business in its place, ready to be set up.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from nickland.platform.config import Settings

PRIMARY_KEY = "main"
"""The business kept in the data directory itself."""

REGISTRY_FILE = "businesses.json"
FOLDER = "businesses"
DELETED_FOLDER = "deleted-businesses"
"""Where the final backup of each deleted business is kept, until its owner removes it."""
KEY_PATTERN = re.compile(r"^[a-z0-9]{1,32}$")
DATABASE_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


@dataclass(frozen=True, slots=True)
class RegisteredBusiness:
    """Where one business is kept."""

    key: str
    folder: Path
    database: str | None = None
    """On a LAN host, the PostgreSQL database that holds the business. A standalone
    business is a SQLite file in its folder, and this is empty."""
    added_at: datetime | None = None
    setup_code_digest: str | None = None
    """On a LAN host, the digest of the one-time code that sets the business up."""

    @property
    def is_primary(self) -> bool:
        return self.key == PRIMARY_KEY


def setup_code_digest(code: str) -> str:
    """The digest a setup code is kept as, so the list never holds the code itself."""
    import hashlib

    normalised = "".join(character for character in code.upper() if character.isalnum())
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


class BusinessRegistry:
    """The list of businesses, read from and written to the data directory."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._settings.data_directory / REGISTRY_FILE

    @property
    def root(self) -> Settings:
        return self._settings

    def signature(self) -> float | None:
        """When the list last changed on disk, so a running service sees additions."""
        try:
            return self.path.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    @property
    def deleted_directory(self) -> Path:
        return self._settings.data_directory / DELETED_FOLDER

    def entries(self) -> list[RegisteredBusiness]:
        """Every business, the first one first and the rest in the order added."""
        document = self._read()
        added = self._added(document)
        primary = RegisteredBusiness(key=PRIMARY_KEY, folder=self._settings.data_directory)
        if document.get("primary_removed") and added:
            return added
        return [primary, *added]

    @property
    def primary_removed(self) -> bool:
        """Whether the first business was deleted while others remained."""
        document = self._read()
        return bool(document.get("primary_removed")) and bool(self._added(document))

    def find(self, key: str) -> RegisteredBusiness | None:
        if not KEY_PATTERN.match(key):
            return None
        return next((entry for entry in self.entries() if entry.key == key), None)

    def add(
        self, *, database: str | None = None, setup_code_digest: str | None = None
    ) -> RegisteredBusiness:
        """Register a new business and make its folder."""
        if database is not None and not DATABASE_PATTERN.match(database):
            raise ValueError("A database name is lower-case letters, digits and underscores.")
        with self._lock:
            document = self._read()
            added = self._added(document)
            taken = {entry.key for entry in added} | {PRIMARY_KEY}
            key = secrets.token_hex(4)
            while key in taken:
                key = secrets.token_hex(4)
            if database is not None and any(entry.database == database for entry in added):
                raise ValueError(f"The database {database} already holds a business.")
            entry = RegisteredBusiness(
                key=key,
                folder=self._settings.data_directory / FOLDER / key,
                database=database,
                added_at=datetime.now(UTC),
                setup_code_digest=setup_code_digest,
            )
            entry.folder.mkdir(parents=True, exist_ok=True)
            self._write([*added, entry], primary_removed=bool(document.get("primary_removed")))
            return entry

    def remove(self, key: str) -> bool:
        """Take a business off the list and delete what it kept.

        The first business keeps the data directory, which also holds the list, the
        logs and every other business: only its own database, attachments and backups
        are deleted. Returns whether everything it kept could be deleted now; what could
        not, because a file was still open, goes when the service next starts.
        """
        with self._lock:
            document = self._read()
            added = self._added(document)
            primary_removed = bool(document.get("primary_removed"))
            if key == PRIMARY_KEY:
                # The last business leaves a new, empty one in its place.
                self._write(added, primary_removed=bool(added))
                return _erase(self.primary_files())
            entry = next((item for item in added if item.key == key), None)
            if entry is None:
                return True
            remaining = [item for item in added if item.key != key]
            erased = [entry.folder]
            if primary_removed and not remaining:
                # The first business comes back new and empty: nothing of the deleted one
                # may come back with it.
                erased += self.primary_files()
            self._write(remaining, primary_removed=primary_removed and bool(remaining))
            return _erase(erased)

    def primary_files(self) -> list[Path]:
        """What the first business keeps in the data directory, beside everything else."""
        root = self._settings.data_directory
        url = make_url(self._settings.resolved_database_url())
        kept: list[Path] = []
        if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
            database = Path(str(url.database))
            kept += [database]
            kept += [
                database.with_name(database.name + end) for end in ("-wal", "-shm", "-journal")
            ]
        kept += [
            self._settings.attachment_directory,
            self._settings.backup_directory,
            root / "restore-pending",
        ]
        kept += sorted(root.glob("nickland-superseded-*.db"))
        kept += sorted(root.glob("attachments-superseded-*"))
        return kept

    def purge_leftovers(self) -> None:
        """Delete what a deleted business left behind because a file was open.

        Run as the service starts, before anything opens a database.
        """
        with self._lock:
            listed = {entry.folder.resolve() for entry in self._added()}
            folder = self._settings.data_directory / FOLDER
            strays = (
                [
                    item
                    for item in folder.iterdir()
                    if item.is_dir() and item.resolve() not in listed
                ]
                if folder.is_dir()
                else []
            )
            if self.primary_removed:
                strays += self.primary_files()
            _erase(strays)

    def settings_for(self, entry: RegisteredBusiness) -> Settings:
        """The settings one business runs with: its own folder and its own database."""
        if entry.is_primary:
            return self._settings
        update: dict[str, object] = {
            "data_directory": entry.folder,
            "database_url": None,
            "migration_database_url": None,
        }
        if entry.database is not None:
            if not self._settings.database_url:
                raise RuntimeError(
                    "A LAN host names its PostgreSQL server in NICKLAND_DATABASE_URL."
                )
            update["database_url"] = _with_database(self._settings.database_url, entry.database)
            if self._settings.migration_database_url:
                update["migration_database_url"] = _with_database(
                    self._settings.migration_database_url, entry.database
                )
        return self._settings.model_copy(update=update)

    # -- the file ---------------------------------------------------------------------

    def _read(self) -> dict[str, object]:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return document if isinstance(document, dict) else {}

    def _added(self, document: dict[str, object] | None = None) -> list[RegisteredBusiness]:
        document = self._read() if document is None else document
        items = document.get("businesses", [])
        entries: list[RegisteredBusiness] = []
        for item in items if isinstance(items, list) else []:
            key = str(item.get("key", ""))
            if not KEY_PATTERN.match(key) or key == PRIMARY_KEY:
                continue
            added_at = item.get("added_at")
            entries.append(
                RegisteredBusiness(
                    key=key,
                    folder=self._settings.data_directory / FOLDER / key,
                    database=item.get("database"),
                    added_at=datetime.fromisoformat(added_at) if added_at else None,
                    setup_code_digest=item.get("setup_code_digest"),
                )
            )
        return entries

    def _write(self, entries: list[RegisteredBusiness], *, primary_removed: bool) -> None:
        document = {
            "version": 1,
            "primary_removed": primary_removed,
            "businesses": [
                {
                    "key": entry.key,
                    "database": entry.database,
                    "added_at": entry.added_at.isoformat() if entry.added_at else None,
                    "setup_code_digest": entry.setup_code_digest,
                }
                for entry in entries
            ],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Written aside and moved into place, so a reader never sees half a list.
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".businesses-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(document, stream, indent=2)
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _with_database(url: str, database: str) -> str:
    return make_url(url).set(database=database).render_as_string(hide_password=False)


__all__ = [
    "PRIMARY_KEY",
    "BusinessRegistry",
    "RegisteredBusiness",
    "setup_code_digest",
]


def _erase(paths: Iterable[Path], *, attempts: int = 12, pause: float = 0.25) -> bool:
    """Delete files and folders, waiting briefly for any still held open.

    Windows refuses to delete a file another handle holds, as a database file is until
    its last connection closes. Returns whether everything named is gone.
    """
    remaining = [path for path in paths if path.exists() or path.is_symlink()]
    for attempt in range(attempts):
        held: list[Path] = []
        for path in remaining:
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                held.append(path)
        remaining = held
        if not remaining:
            return True
        if attempt < attempts - 1:
            time.sleep(pause)
    return False
