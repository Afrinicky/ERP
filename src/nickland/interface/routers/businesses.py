"""The businesses an installation holds: listed, added and, before setup, removed.

ADR-0011. These endpoints belong to the installation, not to any one business, so they
take no business header and no sign-in. They disclose only what the list of businesses
shows before anyone signs in: each business's name and accent colour.
"""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from nickland.interface.dependencies import InstallationDependency, LocalGuard
from nickland.interface.schemas import (
    BusinessAddedReply,
    BusinessListReply,
    ListedBusinessReply,
)

router = APIRouter(prefix="/businesses", tags=["businesses"])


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
def add(installation: InstallationDependency, _local: LocalGuard) -> BusinessAddedReply:
    """A new, empty business with a database and folder of its own.

    It is set up with the setup wizard, addressed with the returned key. Nothing is
    carried over from any other business.
    """
    return BusinessAddedReply(key=installation.add())


@router.delete(
    "/{key}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove a business not set up"
)
def remove(key: str, installation: InstallationDependency, _local: LocalGuard) -> Response:
    """Remove a business that was added and never set up. One that holds records is
    never removed from here."""
    installation.remove(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
