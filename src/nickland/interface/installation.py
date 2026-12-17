"""Every business an installation holds, each served by a runtime of its own. ADR-0011.

A request names its business in a header. The installation answers with that business's
runtime: its own settings, its own database engine and its own folders. Services are
handed that runtime and nothing else, so no service can reach another business's
records, users, attachments or backups.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass

from nickland.application.services.directory import BusinessCard, describe_business
from nickland.domain.errors import (
    BusinessNotChosenError,
    BusinessUnknownError,
    ConflictError,
    ManagedOnHostError,
)
from nickland.interface.runtime import Runtime, issue_setup_code
from nickland.persistence.engine import create_database_engine, create_session_factory
from nickland.persistence.schema import ensure_current, is_current
from nickland.platform.businesses import PRIMARY_KEY, BusinessRegistry, RegisteredBusiness
from nickland.platform.config import DeploymentMode, Settings
from nickland.platform.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ListedBusiness:
    key: str
    card: BusinessCard | None
    """None when the business could not be read: its database is unreachable or behind."""


class Installation:
    """The businesses of one installation and the runtime serving each."""

    def __init__(self, primary: Runtime) -> None:
        self._settings = primary.settings
        self._registry = BusinessRegistry(primary.settings)
        self._clock = primary.clock
        self.local_token = primary.local_token
        self._runtimes: dict[str, Runtime] = {PRIMARY_KEY: primary}
        self._lock = threading.RLock()

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def registry(self) -> BusinessRegistry:
        return self._registry

    @property
    def primary(self) -> Runtime:
        return self._runtimes[PRIMARY_KEY]

    @property
    def lan_host(self) -> bool:
        return self._settings.deployment_mode is DeploymentMode.LAN_HOST

    @property
    def can_add(self) -> bool:
        """A standalone installation adds a business from its window. A LAN host's
        businesses each need a database made on the server, by its operator."""
        return not self.lan_host

    def runtime(self, key: str | None) -> Runtime:
        """The runtime serving the named business.

        A request that names none is served by the only business, when there is only
        one; with several, it must say which.
        """
        if not key:
            if len(self._registry.entries()) > 1:
                raise BusinessNotChosenError("Choose a business first.")
            return self.primary
        with self._lock:
            cached = self._runtimes.get(key)
            if cached is not None:
                return cached
            entry = self._registry.find(key)
            if entry is None:
                raise BusinessUnknownError("This business is not on this installation.")
            runtime = self._build(entry)
            self._runtimes[key] = runtime
            return runtime

    def each(self) -> Iterator[tuple[str, Runtime]]:
        """Every business's runtime, for the background work done for each in turn.

        A business that cannot be opened is passed over and logged, so it never holds
        up the others.
        """
        for entry in self._registry.entries():
            try:
                yield entry.key, self.runtime(entry.key)
            except Exception:
                logger.exception("Business %s could not be opened", entry.key)

    def listing(self) -> list[ListedBusiness]:
        """Every business, as the list of businesses shows it."""
        listed: list[ListedBusiness] = []
        for entry in self._registry.entries():
            try:
                runtime = self.runtime(entry.key)
                session = runtime.session_factory()
                try:
                    card = describe_business(session)
                finally:
                    session.close()
            except Exception:
                logger.exception("Business %s could not be read", entry.key)
                card = None
            listed.append(ListedBusiness(key=entry.key, card=card))
        return listed

    def add(self) -> str:
        """A new, empty business in a folder of its own. It is set up like a new
        installation, by the setup wizard."""
        if not self.can_add:
            raise ManagedOnHostError(
                "Businesses are added on the host computer, with nickland-host business add."
            )
        entry = self._registry.add()
        try:
            self.runtime(entry.key)
        except Exception:
            self._discard(entry.key)
            raise
        logger.info("Business %s added", entry.key)
        return entry.key

    def remove(self, key: str) -> None:
        """Remove a business that was added and never set up, folder and all.

        A business that has been set up holds records, and is never removed from here.
        """
        if not self.can_add:
            raise ManagedOnHostError("A business on the host computer is removed by its operator.")
        if key == PRIMARY_KEY:
            raise ConflictError("The first business on this installation cannot be removed.")
        runtime = self.runtime(key)
        session = runtime.session_factory()
        try:
            empty = describe_business(session).setup_required
        finally:
            session.close()
        if not empty:
            raise ConflictError("Only a business that has not been set up can be removed.")
        self._discard(key)
        logger.info("Business %s removed before it was set up", key)

    def dispose(self) -> None:
        with self._lock:
            for runtime in self._runtimes.values():
                runtime.engine.dispose()

    # -- inside -----------------------------------------------------------------------

    def _discard(self, key: str) -> None:
        with self._lock:
            runtime = self._runtimes.pop(key, None)
            if runtime is not None:
                runtime.engine.dispose()
            self._registry.remove(key)

    def _build(self, entry: RegisteredBusiness) -> Runtime:
        settings = self._registry.settings_for(entry)
        for directory in (settings.attachment_directory, settings.backup_directory):
            directory.mkdir(parents=True, exist_ok=True)
        engine = create_database_engine(settings)
        try:
            if self.lan_host:
                # The host never changes a schema itself; its operator does, with the
                # schema owner's role, as for the first business.
                if not is_current(engine):
                    raise ConflictError(
                        "This business's database is behind this version. "
                        "Run nickland-host upgrade on the host."
                    )
            else:
                before, after = ensure_current(settings, engine)
                if before != after:
                    logger.info(
                        "Business %s schema upgraded from %s to %s",
                        entry.key,
                        before or "nothing",
                        after,
                    )
        except Exception:
            engine.dispose()
            raise
        runtime = Runtime(
            settings=settings,
            engine=engine,
            session_factory=create_session_factory(engine),
            clock=self._clock,
            local_token=self.local_token,
            setup_code_digest=entry.setup_code_digest,
        )
        if self.lan_host and not runtime.setup_code_required and self._setup_required(runtime):
            # Added by hand rather than with nickland-host business add, so no code was
            # given out. One is issued now, and only the host's log holds it.
            runtime.setup_code = issue_setup_code()
            logger.warning(
                "Business %s is not set up. One-time setup code: %s", entry.key, runtime.setup_code
            )
        return runtime

    @staticmethod
    def _setup_required(runtime: Runtime) -> bool:
        session = runtime.session_factory()
        try:
            return describe_business(session).setup_required
        finally:
            session.close()


__all__ = ["Installation", "ListedBusiness"]
