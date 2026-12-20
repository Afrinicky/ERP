"""A business deleted from its installation, and a deleted business brought back. ADR-0011.

A business is deleted only after a final backup of it has been taken and verified. The
backup is kept beside the installation's other businesses, under ``deleted-businesses/``,
with a note of what was deleted, when and by whom, until its owner removes the file. The
deletion itself is recorded in the business's own audit trail first, so the final backup
holds the record of its own deletion, and every session is ended, so a business brought
back is signed in to afresh.
"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from nickland.application.audit import AuditAction, AuditRecorder
from nickland.application.context import AnyActor, SystemActor
from nickland.application.services.backup import BackupService, verify_archive
from nickland.domain.errors import ConflictError, NotFoundError
from nickland.persistence.engine import unit_of_work
from nickland.persistence.models import Business
from nickland.persistence.models import Session as SessionRecord
from nickland.platform.clock import Clock
from nickland.platform.config import Settings
from nickland.platform.logging import get_logger

logger = get_logger(__name__)

DELETION_NOTE = "deleted.json"
"""The archive member that marks a backup as the final one of a deleted business."""


@dataclass(frozen=True, slots=True)
class DeletedBusiness:
    """A deleted business, as its final backup describes it."""

    file: str
    name: str
    deleted_at: datetime | None
    deleted_by: str | None
    engine: str


def record_deletion(session: DbSession, actor: AnyActor, clock: Clock, name: str) -> None:
    """Record the deletion in the business's own trail, and end every session in it."""
    AuditRecorder(session, clock).record(
        actor,
        AuditAction.BUSINESS_DELETED,
        entity_type="business",
        entity_id=actor.business_id,
        entity_label=name,
    )
    session.execute(
        update(SessionRecord)
        .where(SessionRecord.business_id == actor.business_id, SessionRecord.revoked_at.is_(None))
        .values(revoked_at=clock.now())
    )


def record_deletion_failed(
    session_factory: sessionmaker[DbSession],
    actor: AnyActor,
    clock: Clock,
    name: str,
    error: Exception,
) -> None:
    """Record that a deletion recorded a moment ago did not happen, and why, so the trail
    does not say a business still here was deleted."""
    try:
        with unit_of_work(session_factory) as session:
            AuditRecorder(session, clock).record(
                actor,
                AuditAction.BUSINESS_DELETION_FAILED,
                entity_type="business",
                entity_id=actor.business_id,
                entity_label=name,
                context={"error": str(error)[:500]},
            )
    except Exception:
        logger.exception("The failed deletion of %s could not be recorded", name)


def take_final_backup(
    session_factory: sessionmaker[DbSession],
    engine: Engine,
    settings: Settings,
    clock: Clock,
    *,
    destination: Path,
    key: str,
    name: str,
    deleted_by: str,
) -> Path:
    """Back the business up, verify the backup and keep it under ``destination``.

    Nothing is deleted unless this returns: a backup that does not verify is refused.
    """
    with unit_of_work(session_factory) as session:
        business = session.scalar(select(Business.id).order_by(Business.created_at).limit(1))
        if business is None:
            raise ConflictError("This business has not been set up.")
        actor = SystemActor(business_id=business, reason="Final backup before deletion")
        outcome = BackupService(session, engine, settings, clock=clock).run(actor, trigger="final")
    if not outcome.verified:
        outcome.path.unlink(missing_ok=True)
        raise ConflictError(
            f"The final backup did not verify, so nothing was deleted. {outcome.note}"
        )
    destination.mkdir(parents=True, exist_ok=True)
    deleted_at = clock.now()
    target = _unused(destination, f"{_slug(name)}-{deleted_at:%Y%m%d-%H%M%S}.zip")
    shutil.move(str(outcome.path), str(target))
    with zipfile.ZipFile(target, "a", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(
            DELETION_NOTE,
            json.dumps(
                {
                    "key": key,
                    "name": name,
                    "deleted_at": deleted_at.isoformat(),
                    "deleted_by": deleted_by,
                    "engine": engine.dialect.name,
                },
                indent=1,
            ),
        )
    return target


def deleted_businesses(directory: Path) -> list[DeletedBusiness]:
    """The final backups kept in ``directory``, the most recently deleted first."""
    found: list[DeletedBusiness] = []
    for archive in directory.glob("*.zip") if directory.is_dir() else []:
        note = _note(archive)
        if note is None:
            continue
        stamp = note.get("deleted_at")
        found.append(
            DeletedBusiness(
                file=archive.name,
                name=str(note.get("name") or archive.stem),
                deleted_at=datetime.fromisoformat(stamp) if isinstance(stamp, str) else None,
                deleted_by=str(note["deleted_by"]) if note.get("deleted_by") else None,
                engine=str(note.get("engine") or "sqlite"),
            )
        )
    return sorted(
        found, key=lambda item: item.deleted_at or datetime.min.replace(tzinfo=UTC), reverse=True
    )


def final_backup(directory: Path, file: str) -> Path:
    """The final backup named ``file`` in ``directory``, or NotFoundError."""
    archive = directory / Path(file).name
    if archive.suffix != ".zip" or not archive.is_file() or _note(archive) is None:
        raise NotFoundError("That deleted business is not kept here.")
    return archive


def unpack(archive: Path, folder: Path, *, postgres_bin: Path | None = None) -> None:
    """Put a standalone business's final backup in place in its new folder."""
    verified, note = verify_archive(archive, postgres_bin=postgres_bin)
    if not verified:
        raise ConflictError(f"This backup did not verify and was not restored. {note}")
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        if "database/nickland.db" not in names:
            raise ConflictError(
                "This business was kept on a network host. Restore it there, with "
                "nickland-host business restore."
            )
        root = folder.resolve()
        for member in names:
            if not (folder / member).resolve().is_relative_to(root):
                raise ConflictError(f"The backup holds an unsafe path: {member}")
        with (
            bundle.open("database/nickland.db") as source,
            (folder / "nickland.db").open("wb") as target,
        ):
            shutil.copyfileobj(source, target)
        for member in names:
            if member.startswith("attachments/") and not member.endswith("/"):
                destination = folder / member
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source, destination.open("wb") as target:
                    shutil.copyfileobj(source, target)


def record_restored(session_factory: sessionmaker[DbSession], clock: Clock, archive: Path) -> str:
    """Record in the business brought back where it came from. Returns its name."""
    with unit_of_work(session_factory) as session:
        business = session.scalar(select(Business).order_by(Business.created_at).limit(1))
        if business is None:
            raise ConflictError("The backup holds no business.")
        AuditRecorder(session, clock).record(
            SystemActor(business_id=business.id, reason="Deleted business restored"),
            AuditAction.BUSINESS_RESTORED,
            entity_type="business",
            entity_id=business.id,
            entity_label=business.trading_name or business.name,
            context={"backup": archive.name},
        )
        return business.trading_name or business.name


def keep_beside(archive: Path, backups: Path) -> Path:
    """Move a final backup that has been restored among the business's own backups, so
    it is not offered again and is not lost."""
    backups.mkdir(parents=True, exist_ok=True)
    target = _unused(backups, archive.name)
    shutil.move(str(archive), str(target))
    return target


def _note(archive: Path) -> dict[str, object] | None:
    try:
        with zipfile.ZipFile(archive) as bundle:
            note = json.loads(bundle.read(DELETION_NOTE))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None
    return note if isinstance(note, dict) else None


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "business"


def _unused(directory: Path, name: str) -> Path:
    candidate = directory / name
    stem, suffix = candidate.stem, candidate.suffix
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{counter}{suffix}"
        counter += 1
    return candidate


__all__ = [
    "DELETION_NOTE",
    "DeletedBusiness",
    "deleted_businesses",
    "final_backup",
    "keep_beside",
    "record_deletion",
    "record_deletion_failed",
    "record_restored",
    "take_final_backup",
    "unpack",
]
