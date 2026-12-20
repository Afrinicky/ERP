"""Permanent deletion: what a record takes with it, and the deletion itself."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from nickland.application.services.purge import PurgeService
from nickland.interface.dependencies import ActorDependency, RuntimeDependency, SessionDependency
from nickland.interface.schemas import Contract, Reply

router = APIRouter(prefix="/purge", tags=["permanent delete"])


class PurgeItemReply(Reply):
    noun: str
    reference: str
    root: bool


class PurgeCountReply(Reply):
    label: str
    count: int


class PurgePlanReply(Reply):
    kind: str
    record_id: uuid.UUID
    reference: str
    sentence: str
    items: list[PurgeItemReply]
    more: int
    counts: list[PurgeCountReply]
    fingerprint: str


class PurgeContract(Contract):
    confirmation: str
    fingerprint: str | None = None


class PurgeReply(Reply):
    kind: str
    reference: str
    deleted: int


@router.get("/{kind}/{record_id}", response_model=PurgePlanReply, summary="What a deletion takes")
def plan_purge(
    kind: str,
    record_id: uuid.UUID,
    actor: ActorDependency,
    session: SessionDependency,
    runtime: RuntimeDependency,
) -> PurgePlanReply:
    """Everything that deleting the record permanently would take, and the sentence to type."""
    plan = PurgeService(session, clock=runtime.clock).plan(actor, kind, record_id)
    return PurgePlanReply.model_validate(plan)


@router.post("/{kind}/{record_id}", response_model=PurgeReply, summary="Delete permanently")
def purge(
    kind: str,
    record_id: uuid.UUID,
    contract: PurgeContract,
    actor: ActorDependency,
    session: SessionDependency,
    runtime: RuntimeDependency,
) -> PurgeReply:
    """Delete the record and everything made from it, once the sentence is typed."""
    outcome = PurgeService(session, clock=runtime.clock).purge(
        actor,
        kind,
        record_id,
        confirmation=contract.confirmation,
        fingerprint=contract.fingerprint,
    )
    return PurgeReply.model_validate(outcome)
