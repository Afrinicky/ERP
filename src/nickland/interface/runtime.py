"""The runtime: what serves one business. ADR-0011.

Each business on an installation is served by a runtime of its own, holding its
settings (its folder and its database), its database engine and its session factory.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from nickland.domain.identity import LockoutPolicy, PasswordPolicy, SessionPolicy
from nickland.platform.businesses import PRIMARY_KEY
from nickland.platform.clock import Clock
from nickland.platform.config import Settings


@dataclass(slots=True)
class Runtime:
    """What serves one business: its settings, its database and its clock."""

    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    clock: Clock
    local_token: str | None = None
    setup_code: str | None = None
    """Issued by the LAN host when it starts on a database not yet set up. First-run
    setup must quote it, so only the person at the host can claim the administrator
    account; any computer on the network can otherwise reach the setup screen."""
    setup_code_digest: str | None = None
    """A business added to a LAN host with ``nickland-host business add`` is given its
    code by that command, which keeps only this digest of it."""
    key: str = PRIMARY_KEY
    """Which business on the installation this runtime serves."""

    @property
    def setup_code_required(self) -> bool:
        return self.setup_code is not None or self.setup_code_digest is not None

    @property
    def password_policy(self) -> PasswordPolicy:
        return PasswordPolicy(minimum_length=self.settings.password_minimum_length)

    @property
    def lockout_policy(self) -> LockoutPolicy:
        from datetime import timedelta

        return LockoutPolicy(
            threshold=self.settings.lockout_threshold,
            duration=timedelta(minutes=self.settings.lockout_minutes),
        )

    @property
    def session_policy(self) -> SessionPolicy:
        from datetime import timedelta

        return SessionPolicy(
            idle=timedelta(minutes=self.settings.session_idle_minutes),
            absolute=timedelta(hours=self.settings.session_absolute_hours),
        )


SETUP_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
"""No 0/O or 1/I, which are read aloud and typed from a screen."""


def issue_setup_code() -> str:
    """A one-time code of twelve characters in three groups: about sixty bits."""
    characters = "".join(secrets.choice(SETUP_CODE_ALPHABET) for _ in range(12))
    return "-".join(characters[index : index + 4] for index in range(0, 12, 4))


__all__ = ["SETUP_CODE_ALPHABET", "Runtime", "issue_setup_code"]
