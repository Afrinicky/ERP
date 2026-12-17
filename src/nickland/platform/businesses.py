"""The businesses one installation holds. ADR-0011.

Each business is kept apart from every other: its own database, its own attachments and
its own backups, in its own folder. The first business lives in the data directory
itself, where an installation has always kept it. Each business added later has a
folder under ``businesses/``, listed in ``businesses.json``. The list records where a
business is kept and nothing else; no record of one business refers to another.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from nickland.platform.config import Settings

PRIMARY_KEY = "main"
"""The business kept in the data directory itself."""

REGISTRY_FILE = "businesses.json"
FOLDER = "businesses"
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

    def entries(self) -> list[RegisteredBusiness]:
        """Every business, the first one first and the rest in the order added."""
        primary = RegisteredBusiness(key=PRIMARY_KEY, folder=self._settings.data_directory)
        return [primary, *self._added()]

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
            added = self._added()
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
            self._write([*added, entry])
            return entry

    def remove(self, key: str) -> None:
        """Take a business off the list and delete its folder. The first one stays."""
        if key == PRIMARY_KEY:
            raise ValueError("The first business cannot be removed.")
        with self._lock:
            added = self._added()
            entry = next((item for item in added if item.key == key), None)
            if entry is None:
                return
            self._write([item for item in added if item.key != key])
            shutil.rmtree(entry.folder, ignore_errors=True)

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

    def _added(self) -> list[RegisteredBusiness]:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        entries: list[RegisteredBusiness] = []
        for item in document.get("businesses", []):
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

    def _write(self, entries: list[RegisteredBusiness]) -> None:
        document = {
            "version": 1,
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
