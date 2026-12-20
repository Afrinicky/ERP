"""The businesses an installation holds: listed, added, removed before setup, deleted
and brought back.

ADR-0011. The list and what changes it belong to the installation, not to any one
business, so they take no business header and no sign-in. They disclose only what the
list of businesses shows before anyone signs in: each business's name and accent colour,
and the names of deleted businesses whose final backups are kept. Deleting a business
that has been set up is the exception: only its own administrator may, signed in to it.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from nickland.application.services.directory import describe_business
from nickland.application.services.retirement import record_deletion, record_deletion_failed
from nickland.domain.errors import ManagedOnHostError, ValidationError
from nickland.interface.dependencies import (
    ActorDependency,
    IdentityDependency,
    InstallationDependency,
    LocalGuard,
    RuntimeDependency,
    SessionDependency,
)
from nickland.interface.schemas import (
    BusinessAddedReply,
    BusinessDeletedReply,
    BusinessListReply,
    DeleteBusinessContract,
    DeletedBusinessReply,
    ListedBusinessReply,
    RestoreBusinessContract,
)

router = APIRouter(prefix="/businesses", tags=["businesses"])
current = APIRouter(tags=["businesses"])


def managed_here(installation: InstallationDependency) -> None:
    """Refuse, on a LAN host, what its operator does there with nickland-host business.

    Checked before the request is read, so no client of the host reaches these at all.
    """
    if not installation.can_add:
        raise ManagedOnHostError(
            "Businesses on the host computer are added, deleted and restored there, "
            "with nickland-host business."
        )


ManagedHere = Annotated[None, Depends(managed_here)]


@router.get("", response_model=BusinessListReply, summary="List the businesses")
def listing(installation: InstallationDependency, _local: LocalGuard) -> BusinessListReply:
    """Every business on this installation, the first one first."""
    return BusinessListReply(
        businesses=[
            ListedBusinessReply(
                key=item.key,
                name=item.card.name,
                setup_required=item.card.setup_required,
                accent=item.card.accent,
                text_on_accent=item.card.text_on_accent,
            )
            if item.card is not None
            else ListedBusinessReply(key=item.key, name=None, setup_required=False, available=False)
            for item in installation.listing()
        ],
        can_add=installation.can_add,
    )


@router.post("", response_model=BusinessAddedReply, status_code=201, summary="Add a business")
def add(
    installation: InstallationDependency, _local: LocalGuard, _here: ManagedHere
) -> BusinessAddedReply:
    """A new, empty business with a database and folder of its own.

    It is set up with the setup wizard, addressed with the returned key. Nothing is
    carried over from any other business.
    """
    return BusinessAddedReply(key=installation.add())


@router.delete(
    "/{key}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove a business not set up"
)
def remove(
    key: str, installation: InstallationDependency, _local: LocalGuard, _here: ManagedHere
) -> Response:
    """Remove a business that was added and never set up. One that holds records is
    never removed from here."""
    installation.remove(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/deleted", response_model=list[DeletedBusinessReply], summary="List deleted businesses"
)
def deleted(installation: InstallationDependency, _local: LocalGuard) -> list[DeletedBusinessReply]:
    """The deleted businesses whose final backups are kept, the most recent first."""
    return [DeletedBusinessReply.model_validate(item) for item in installation.deleted()]


@router.post(
    "/restore",
    response_model=BusinessAddedReply,
    status_code=201,
    summary="Restore a deleted business",
)
def restore(
    contract: RestoreBusinessContract,
    installation: InstallationDependency,
    _local: LocalGuard,
    _here: ManagedHere,
) -> BusinessAddedReply:
    """A deleted business back on the list, from its final backup, with its own users."""
    return BusinessAddedReply(key=installation.restore(contract.file))


@current.post(
    "/business/deletion", response_model=BusinessDeletedReply, summary="Delete this business"
)
def delete_business(
    _here: ManagedHere,
    contract: DeleteBusinessContract,
    installation: InstallationDependency,
    runtime: RuntimeDependency,
    session: SessionDependency,
    identity: IdentityDependency,
    actor: ActorDependency,
    _local: LocalGuard,
) -> BusinessDeletedReply:
    """Delete the business signed in to, with all its users and records.

    Its administrator confirms with their password and the business's name. A final
    backup is taken and verified first; nothing is deleted if it does not verify.
    """
    actor.require("business.manage")
    name = describe_business(session).name or ""
    if contract.confirm_name != name:
        raise ValidationError(
            "Type the business name exactly as it is shown.", field="confirm_name"
        )
    identity.confirm_password(actor, contract.password)
    record_deletion(session, actor, runtime.clock, name)
    # Committed and closed here, not when the request ends: the business's files are
    # deleted next, and a database still held open cannot be.
    session.commit()
    session.close()
    try:
        archive = installation.delete(runtime.key, name=name, deleted_by=actor.full_name)
    except Exception as error:
        record_deletion_failed(runtime.session_factory, actor, runtime.clock, name, error)
        raise
    return BusinessDeletedReply(backup=archive.name)
