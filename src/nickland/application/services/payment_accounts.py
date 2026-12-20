"""Where the business is paid, as printed on its documents.

A quotation, pro forma, invoice or waybill carries a payment details block: the bank
accounts and mobile money wallets the customer may pay into. The administrator keeps
the list once, marking which print by default; whoever generates a document may leave
some out or add a one-off detail for that document alone.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor
from nickland.domain.documents import BankAccount
from nickland.domain.errors import NotFoundError, ValidationError
from nickland.persistence.base import as_dict
from nickland.persistence.models import PaymentAccount
from nickland.platform.clock import Clock, SystemClock

KINDS = frozenset({"bank", "mobile_money", "other"})


@dataclass(frozen=True, slots=True)
class PaymentAccountDraft:
    kind: str
    provider: str
    account_name: str | None = None
    account_number: str | None = None
    branch: str | None = None
    swift: str | None = None
    currency_code: str | None = None
    note: str | None = None
    print_by_default: bool = True


@dataclass(frozen=True, slots=True)
class PaymentChoice:
    """What one document prints: chosen accounts, and details for it alone.

    ``account_ids`` of ``None`` means the defaults.
    """

    account_ids: tuple[uuid.UUID, ...] | None = None
    extra: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class PaymentBlock:
    banking: list[BankAccount] = field(default_factory=list)
    other: list[tuple[str, str]] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.banking or self.other)


_EDITABLE = (
    "kind",
    "provider",
    "account_name",
    "account_number",
    "branch",
    "swift",
    "currency_code",
    "note",
    "print_by_default",
    "position",
    "is_active",
)


class PaymentAccountService:
    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._audit = AuditRecorder(session, self._clock)

    # -- the list -------------------------------------------------------------------

    def accounts(self, actor: AnyActor, *, include_inactive: bool = False) -> list[PaymentAccount]:
        """Read by whoever keeps the business's settings or puts documents on paper."""
        actor.require_any("business.view", "document.issue")
        statement = select(PaymentAccount).where(PaymentAccount.business_id == actor.business_id)
        if not include_inactive:
            statement = statement.where(PaymentAccount.is_active.is_(True))
        return list(
            self._db.scalars(statement.order_by(PaymentAccount.position, PaymentAccount.created_at))
        )

    def require(self, actor: AnyActor, account_id: uuid.UUID) -> PaymentAccount:
        account = self._db.get(PaymentAccount, account_id)
        if account is None or account.business_id != actor.business_id:
            raise NotFoundError("No such payment account.")
        return account

    def create(self, actor: AnyActor, draft: PaymentAccountDraft) -> PaymentAccount:
        actor.require("business.manage")
        values = _clean(asdict(draft))
        last = self._db.scalars(
            select(PaymentAccount.position)
            .where(PaymentAccount.business_id == actor.business_id)
            .order_by(PaymentAccount.position.desc())
        ).first()
        account = PaymentAccount(
            business_id=actor.business_id,
            position=(last or 0) + 1,
            is_active=True,
            **values,
        )
        self._db.add(account)
        self._db.flush()
        self._audit.record(
            actor,
            "payment_account_added",
            entity_type="payment_account",
            entity_id=account.id,
            entity_label=account.provider,
            before=None,
            after=as_dict(account),
        )
        return account

    def amend(
        self, actor: AnyActor, account_id: uuid.UUID, changes: dict[str, object]
    ) -> PaymentAccount:
        actor.require("business.manage")
        account = self.require(actor, account_id)
        before = as_dict(account)
        merged = {key: getattr(account, key) for key in _EDITABLE}
        merged.update({key: value for key, value in changes.items() if key in _EDITABLE})
        cleaned = _clean(merged)
        for key in _EDITABLE:
            if key in cleaned:
                setattr(account, key, cleaned[key])
        self._db.flush()
        self._audit.record(
            actor,
            "payment_account_amended",
            entity_type="payment_account",
            entity_id=account.id,
            entity_label=account.provider,
            before=before,
            after=as_dict(account),
        )
        return account

    def remove(self, actor: AnyActor, account_id: uuid.UUID) -> None:
        """Documents already issued keep the details they were printed with."""
        actor.require("business.manage")
        account = self.require(actor, account_id)
        before = as_dict(account)
        self._db.delete(account)
        self._db.flush()
        self._audit.record(
            actor,
            "payment_account_removed",
            entity_type="payment_account",
            entity_id=account_id,
            entity_label=before.get("provider"),
            before=before,
            after=None,
        )

    # -- on a document ----------------------------------------------------------------

    def block(self, business_id: uuid.UUID, choice: PaymentChoice | None = None) -> PaymentBlock:
        """The payment details to print: the defaults, or the operator's choice."""
        statement = select(PaymentAccount).where(
            PaymentAccount.business_id == business_id, PaymentAccount.is_active.is_(True)
        )
        chosen = choice.account_ids if choice is not None else None
        if chosen is None:
            statement = statement.where(PaymentAccount.print_by_default.is_(True))
        elif chosen:
            statement = statement.where(PaymentAccount.id.in_(chosen))
        accounts = (
            list(
                self._db.scalars(
                    statement.order_by(PaymentAccount.position, PaymentAccount.created_at)
                )
            )
            if chosen is None or chosen
            else []
        )
        block = PaymentBlock()
        for account in accounts:
            if account.kind == "bank":
                block.banking.append(
                    BankAccount(
                        bank=account.provider,
                        branch=account.branch,
                        account_name=account.account_name,
                        account_number=account.account_number,
                        currency=account.currency_code,
                        swift=account.swift,
                        note=account.note,
                    )
                )
            else:
                label = (
                    f"{account.provider} mobile money"
                    if account.kind == "mobile_money"
                    and "money" not in account.provider.lower()
                    and "momo" not in account.provider.lower()
                    else account.provider
                )
                value = " · ".join(
                    part
                    for part in (account.account_number, account.account_name, account.note)
                    if part
                )
                block.other.append((label, value))
        for label, value in choice.extra if choice is not None else ():
            if label.strip() or value.strip():
                block.other.append((label.strip(), value.strip()))
        return block


def _clean(values: dict[str, object]) -> dict[str, object]:
    cleaned: dict[str, object] = {}
    for key, value in values.items():
        if key not in _EDITABLE:
            continue
        cleaned[key] = value.strip() or None if isinstance(value, str) else value
    kind = cleaned.get("kind")
    if kind not in KINDS:
        raise ValidationError("Choose a bank, mobile money or another method.", field="kind")
    if not cleaned.get("provider"):
        message = {
            "bank": "Name the bank.",
            "mobile_money": "Name the mobile money network.",
            "other": "Give the method a heading.",
        }[str(kind)]
        raise ValidationError(message, field="provider")
    if kind in {"bank", "mobile_money"} and not cleaned.get("account_number"):
        raise ValidationError(
            "Give the account number." if kind == "bank" else "Give the wallet number.",
            field="account_number",
        )
    currency = cleaned.get("currency_code")
    if isinstance(currency, str):
        cleaned["currency_code"] = currency.upper()[:3]
    return cleaned
