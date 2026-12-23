"""A user's own profile as it is printed: the designation and signature they sign with."""

from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session as DbSession

from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor, SystemActor
from nickland.application.services.attachments import AttachmentService
from nickland.domain.errors import DomainError, NotFoundError, ValidationError
from nickland.persistence.models import User
from nickland.platform.clock import Clock, SystemClock
from nickland.platform.config import Settings

SIGNATURE_MEDIA = frozenset({"image/png", "image/jpeg", "image/webp"})
SIGNATURE_MAXIMUM_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class Profile:
    full_name: str
    designation: str | None
    signature_data_uri: str | None


class ProfileService:
    """Reads and changes the signed-in user's own designation and signature."""

    def __init__(
        self, session: DbSession, *, clock: Clock | None = None, settings: Settings | None = None
    ) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._settings = settings
        self._audit = AuditRecorder(session, self._clock)

    def _user(self, actor: AnyActor, user_id: uuid.UUID | None = None) -> User:
        """The acting user, or, for whoever manages users, another user of the business:
        a signature can be added on somebody's behalf, as a personnel office would."""
        if user_id is not None and user_id != actor.user_id:
            actor.require("user.manage")
            other = self._db.get(User, user_id)
            if other is None or other.business_id != actor.business_id:
                raise NotFoundError("User not found.")
            return other
        user = self._db.get(User, actor.user_id) if actor.user_id else None
        if user is None or user.business_id != actor.business_id:
            raise NotFoundError("Only a signed-in user has a profile.")
        return user

    def get(self, actor: AnyActor, *, user_id: uuid.UUID | None = None) -> Profile:
        user = self._user(actor, user_id)
        return Profile(
            full_name=user.full_name,
            designation=user.designation,
            signature_data_uri=self._signature(actor, user),
        )

    def _signature(self, actor: AnyActor, user: User) -> str | None:
        if user.signature_attachment_id is None:
            return None
        try:
            stored = AttachmentService(self._db, settings=self._settings, clock=self._clock).read(
                actor, user.signature_attachment_id
            )
        except DomainError:
            return None
        encoded = base64.b64encode(stored.content).decode("ascii")
        return f"data:{stored.attachment.media_type};base64,{encoded}"

    def set_designation(self, actor: AnyActor, designation: str | None) -> Profile:
        user = self._user(actor)
        cleaned = (designation or "").strip()[:120] or None
        before = {"designation": user.designation}
        user.designation = cleaned
        self._db.flush()
        self._audit.record_change(
            actor,
            "profile_amended",
            entity_type="user",
            entity_id=user.id,
            entity_label=user.username,
            before=before,
            after={"designation": cleaned},
        )
        return self.get(actor)

    def set_signature(
        self,
        actor: AnyActor,
        content: bytes,
        media_type: str,
        *,
        user_id: uuid.UUID | None = None,
    ) -> Profile:
        """Keep the image the user signs with. One upload serves every document after."""
        user = self._user(actor, user_id)
        media = media_type.split(";")[0].strip().lower()
        if media not in SIGNATURE_MEDIA:
            raise ValidationError(
                "Upload the signature as a PNG, JPEG or WebP image.", field="file"
            )
        if len(content) > SIGNATURE_MAXIMUM_BYTES:
            raise ValidationError("The signature image is larger than 1 MB.", field="file")
        # Stored on the user's behalf: signing needs no permission to attach files.
        keeper = SystemActor(business_id=user.business_id, reason="Signature", user_id=user.id)
        stored = AttachmentService(self._db, settings=self._settings, clock=self._clock).store(
            keeper,
            content=content,
            filename=f"signature-{user.username}",
            media_type=media,
            owner_type="user",
            owner_id=user.id,
            purpose="signature",
        )
        user.signature_attachment_id = stored.id
        self._db.flush()
        self._audit.record(
            actor,
            "signature_uploaded",
            entity_type="user",
            entity_id=user.id,
            entity_label=user.username,
            after={"attachment_id": str(stored.id)},
        )
        return self.get(actor, user_id=user.id)

    def remove_signature(self, actor: AnyActor, *, user_id: uuid.UUID | None = None) -> Profile:
        user = self._user(actor, user_id)
        user.signature_attachment_id = None
        self._db.flush()
        self._audit.record(
            actor,
            "signature_removed",
            entity_type="user",
            entity_id=user.id,
            entity_label=user.username,
        )
        return self.get(actor, user_id=user.id)
