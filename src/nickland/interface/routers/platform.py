"""Health, backup and audit endpoints."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select

from nickland.application.services.archive import ReinstateService
from nickland.interface.dependencies import (
    ActorDependency,
    BackupDependency,
    HealthDependency,
    LocalGuard,
    RuntimeDependency,
    SessionDependency,
)
from nickland.interface.schemas import (
    AuditEventReply,
    BackupReply,
    CheckReply,
    HealthReply,
    PageReply,
    Reply,
    RestoreContract,
    RunBackupContract,
)
from nickland.persistence.models import AuditEvent

router = APIRouter(tags=["platform"])


@router.get("/health", response_model=HealthReply, summary="Report system health")
def health(health_service: HealthDependency, _local: LocalGuard) -> HealthReply:
    """Service, database, schema, storage, network and worker state.

    Unauthenticated, so the status strip can report a problem that prevents sign-in.
    The backup check is omitted here, because it is business-scoped.
    """
    report = health_service.report()
    return HealthReply(
        state=report.state.value,
        deployment_mode=report.deployment_mode,
        checks=[
            CheckReply(
                name=check.name,
                state=check.state.value,
                detail=check.detail,
                measurements=check.measurements,
            )
            for check in report.checks
        ],
    )


@router.get("/health/detail", response_model=HealthReply, summary="Full health report")
def health_detail(actor: ActorDependency, health_service: HealthDependency) -> HealthReply:
    """The full report, including the backup position."""
    actor.require("health.view")
    report = health_service.report(actor)
    return HealthReply(
        state=report.state.value,
        deployment_mode=report.deployment_mode,
        checks=[
            CheckReply(
                name=check.name,
                state=check.state.value,
                detail=check.detail,
                measurements=check.measurements,
            )
            for check in report.checks
        ],
    )


@router.get("/backups", response_model=list[BackupReply], summary="List backups")
def list_backups(
    actor: ActorDependency, backup: BackupDependency, limit: int = 30
) -> list[BackupReply]:
    return [BackupReply.model_validate(item) for item in backup.history(actor, limit)]


@router.post("/backups", response_model=BackupReply, status_code=201, summary="Take a backup")
def run_backup(
    contract: RunBackupContract,
    actor: ActorDependency,
    backup: BackupDependency,
    db: SessionDependency,
) -> BackupReply:
    """Take and verify a backup of the database and attachment store."""
    outcome = backup.run(actor, trigger="manual", include_attachments=contract.include_attachments)
    db.flush()
    from nickland.persistence.models import BackupRecord

    record = db.get(BackupRecord, outcome.record_id)
    return BackupReply.model_validate(record)


@router.post("/backups/restore", response_model=dict[str, str], summary="Stage a restore")
def restore(
    contract: RestoreContract, actor: ActorDependency, backup: BackupDependency
) -> dict[str, str]:
    """Stage a restore. The swap is applied at the next application start."""
    staged = backup.restore(
        actor,
        contract.archive_name,
        reason=contract.reason,
        confirm=contract.confirm,
    )
    return {
        "status": "staged",
        "detail": "The restore is staged and will be applied when the application next starts.",
        "path": str(staged),
    }


@router.get("/audit", response_model=PageReply, summary="Read the audit trail")
def audit_trail(
    actor: ActorDependency,
    db: SessionDependency,
    entity_type: str | None = None,
    action: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PageReply:
    """The audit trail, newest first. Read-only; the store is append-only."""
    actor.require("audit.view")
    conditions = [AuditEvent.business_id == actor.business_id]
    if entity_type:
        conditions.append(AuditEvent.entity_type == entity_type)
    if action:
        conditions.append(AuditEvent.action == action)

    total = db.scalar(select(func.count()).select_from(AuditEvent).where(*conditions)) or 0
    events = db.scalars(
        select(AuditEvent)
        .where(*conditions)
        .order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return PageReply(
        items=[AuditEventReply.model_validate(event) for event in events],
        total=total,
        offset=offset,
        limit=limit,
    )


class DocumentEntryReply(Reply):
    id: uuid.UUID
    number: str
    copy_number: int
    kind: str
    issued_on: date
    issued_at: datetime
    issued_by: str | None
    party: str | None
    source_type: str | None
    status: str
    record_id: uuid.UUID | None


class DocumentRegisterReply(Reply):
    items: list[DocumentEntryReply]
    total: int


class DeletionReply(Reply):
    id: uuid.UUID
    kind: str
    noun: str
    reference: str
    deleted_at: datetime
    deleted_by: str | None
    items: list[str]
    more: int
    counts: dict[str, int]
    reinstated_at: datetime | None
    reinstated_by: str | None


class DeletionsReply(Reply):
    items: list[DeletionReply]
    total: int


class ReinstatedReply(Reply):
    reinstated: list[str]


@router.get(
    "/audit/documents", response_model=DocumentRegisterReply, summary="Every document ever issued"
)
def document_register(
    actor: ActorDependency,
    db: SessionDependency,
    runtime: RuntimeDependency,
    kind: str | None = None,
    search: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DocumentRegisterReply:
    """Issued, replaced, cancelled and deleted documents together, newest first."""
    items, total = ReinstateService(db, clock=runtime.clock).documents(
        actor, kind=kind, search=search, offset=offset, limit=limit
    )
    return DocumentRegisterReply(
        items=[DocumentEntryReply.model_validate(item) for item in items], total=total
    )


@router.get(
    "/audit/documents/{document_id}/file",
    summary="Open a document deleted with its record",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def deleted_document(
    document_id: uuid.UUID,
    actor: ActorDependency,
    db: SessionDependency,
    runtime: RuntimeDependency,
) -> Response:
    kept = ReinstateService(db, clock=runtime.clock).document(actor, document_id)
    name = f"{kept.kind}-{kept.number.replace('/', '-')}.pdf"
    return Response(
        content=kept.content,
        media_type=kept.media_type,
        headers={"Content-Disposition": f'inline; filename="{name}"'},
    )


@router.get("/audit/deleted", response_model=DeletionsReply, summary="Permanent deletions")
def deletions(
    actor: ActorDependency,
    db: SessionDependency,
    runtime: RuntimeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DeletionsReply:
    rows, total = ReinstateService(db, clock=runtime.clock).deletions(
        actor, offset=offset, limit=limit
    )
    return DeletionsReply(
        items=[
            DeletionReply(
                id=row.id,
                kind=row.kind,
                noun=row.noun,
                reference=row.reference,
                deleted_at=row.deleted_at,
                deleted_by=by,
                items=row.summary.get("items", []),
                more=row.summary.get("more", 0),
                counts=row.summary.get("counts", {}),
                reinstated_at=row.reinstated_at,
                reinstated_by=undone,
            )
            for row, by, undone in rows
        ],
        total=total,
    )


@router.post(
    "/audit/deleted/{record_id}/reinstate",
    response_model=ReinstatedReply,
    summary="Undo a permanent deletion",
)
def reinstate(
    record_id: uuid.UUID,
    actor: ActorDependency,
    db: SessionDependency,
    runtime: RuntimeDependency,
) -> ReinstatedReply:
    """Put back the record, its documents and everything that went with it."""
    done = ReinstateService(db, clock=runtime.clock).reinstate(actor, record_id)
    return ReinstatedReply(reinstated=[f"{item.noun} {item.reference}" for item in done])
