"""How a business appears on its installation's list of businesses. ADR-0011.

The list is shown before anyone signs in, so it carries only what tells one business
from another at a glance: the name it trades under and its accent colour.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from nickland.domain.theme import ThemeDefinition, get_preset
from nickland.persistence.models import Business, ThemeProfile


@dataclass(frozen=True, slots=True)
class BusinessCard:
    name: str | None
    setup_required: bool
    accent: str | None
    text_on_accent: str | None


def describe_business(session: DbSession) -> BusinessCard:
    """The business held in this database, as the list of businesses shows it."""
    business = session.scalar(select(Business).order_by(Business.created_at).limit(1))
    if business is None:
        return BusinessCard(name=None, setup_required=True, accent=None, text_on_accent=None)
    profile = session.scalar(select(ThemeProfile).where(ThemeProfile.business_id == business.id))
    accent = text = None
    if profile is not None:
        colour = ThemeDefinition(
            preset=get_preset(profile.preset_code), overrides=dict(profile.overrides or {})
        ).colour
        accent = colour.get("accent-primary")
        text = colour.get("text-on-accent")
    return BusinessCard(
        name=business.trading_name or business.name,
        setup_required=False,
        accent=accent,
        text_on_accent=text,
    )
