"""What a permanent deletion took, kept whole, and putting it back.

A deletion removes a record and everything made from it from the books, the stock and
every list. ``Archive`` watches one being carried out and keeps two things: every row it
deleted, and what it changed on the rows that stayed, as each stood before and after.
From those, ``ReinstateService`` undoes it: the rows go back under their own numbers and
identifiers, and each change is taken back.

Other work goes on between a deletion and its reinstatement, so a change is taken back
rather than overwritten:

* a figure is moved by what the deletion moved it by, so an amount received since stays
  counted;
* any other value is put back only where it still stands as the deletion left it;
* stock balances are summed again from the movements, and the states of invoices, orders
  and deposits are worked out again;
* where what is put back no longer fits (stock since used, an invoice since settled by
  another payment, a number since taken) nothing is changed, and the reason is given.

A record made from another that was itself deleted later comes back with that one, as it
could not stand without it.
"""

from __future__ import annotations

import base64
import json
import uuid
import zlib
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Table, func, insert, null, select, update
from sqlalchemy import delete as sql_delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

import nickland.persistence.models  # noqa: F401  (every table is registered)
from nickland.application.audit import AuditRecorder
from nickland.application.context import AnyActor
from nickland.domain.errors import ConflictError, NotFoundError
from nickland.persistence.archive_models import DeletedDocument, DeletedRecord
from nickland.persistence.base import Base
from nickland.persistence.catalogue_models import Party
from nickland.persistence.document_models import IssuedDocument
from nickland.persistence.finance_models import SalesInvoice
from nickland.persistence.ledger_models import AccountingPeriod, JournalEntry
from nickland.persistence.models import User
from nickland.persistence.order_models import SupplierInvoice
from nickland.platform.clock import Clock, SystemClock
from nickland.platform.ids import new_id

ZERO = Decimal(0)
_CHUNK = 500


def _chunks(values: Iterable[Any]) -> Iterator[list[Any]]:
    items = list(values)
    for start in range(0, len(items), _CHUNK):
        yield items[start : start + _CHUNK]


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


# -- keeping values exactly ------------------------------------------------------------------


def _encode(value: Any) -> Any:
    """A value as JSON holds it, marked with its type where JSON has none for it."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, uuid.UUID):
        return {"u": value.hex}
    if isinstance(value, Decimal):
        return {"n": str(value)}
    if isinstance(value, datetime):
        return {"t": value.isoformat()}
    if isinstance(value, date):
        return {"d": value.isoformat()}
    if isinstance(value, bytes):
        return {"b": base64.b64encode(value).decode("ascii")}
    return {"j": value}


def _decode(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    ((mark, held),) = value.items()
    match mark:
        case "u":
            return uuid.UUID(held)
        case "n":
            return Decimal(held)
        case "t":
            return datetime.fromisoformat(held)
        case "d":
            return date.fromisoformat(held)
        case "b":
            return base64.b64decode(held)
        case _:
            return held


Rows = dict[str, dict[uuid.UUID, dict[str, Any]]]


def _pack(rows: Rows, changes: list[tuple[str, uuid.UUID, dict[str, tuple[Any, Any]]]]) -> bytes:
    body = {
        "rows": {
            table: [{key: _encode(value) for key, value in row.items()} for row in held.values()]
            for table, held in rows.items()
            if held
        },
        "changes": [
            [
                table,
                record_id.hex,
                {column: [_encode(was), _encode(now)] for column, (was, now) in values.items()},
            ]
            for table, record_id, values in changes
        ],
    }
    return zlib.compress(json.dumps(body, ensure_ascii=False).encode("utf-8"), 6)


@dataclass(slots=True)
class _Kept:
    rows: Rows
    changes: list[tuple[str, uuid.UUID, dict[str, tuple[Any, Any]]]]


def _unpack(payload: bytes) -> _Kept:
    body = json.loads(zlib.decompress(payload).decode("utf-8"))
    rows: Rows = {}
    for table, held in body["rows"].items():
        decoded = [{key: _decode(value) for key, value in row.items()} for row in held]
        rows[table] = {row["id"]: row for row in decoded}
    return _Kept(
        rows=rows,
        changes=[
            (
                table,
                uuid.UUID(record_id),
                {column: (_decode(was), _decode(now)) for column, (was, now) in values.items()},
            )
            for table, record_id, values in body["changes"]
        ],
    )


# -- keeping a deletion ----------------------------------------------------------------------


class Archive:
    """Watches one deletion: ``take`` what is about to go, ``watch`` what may change."""

    def __init__(self, db: DbSession, business_id: uuid.UUID) -> None:
        self.db = db
        self.business_id = business_id
        self._rows: Rows = defaultdict(dict)
        self._watched: Rows = defaultdict(dict)
        self._documents: list[dict[str, Any]] = []

    def _read(self, name: str, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
        table = _table(name)
        found: dict[uuid.UUID, dict[str, Any]] = {}
        for chunk in _chunks(ids):
            for row in self.db.execute(select(table).where(table.c.id.in_(chunk))).all():
                found[row.id] = dict(row._mapping)
        return found

    def take(self, name: str, ids: Iterable[uuid.UUID]) -> None:
        """Keep rows about to be deleted. Call before anything on them is cleared."""
        fresh = [item for item in ids if item not in self._rows[name]]
        for record_id, row in self._read(name, fresh).items():
            # A row changed earlier in the same deletion goes back as it first stood.
            row = self._watched[name].pop(record_id, row)
            if name == "issued_documents":
                self._documents.append(dict(row))
                row = {key: value for key, value in row.items() if key != "content"}
            self._rows[name][record_id] = row

    def watch(self, name: str, ids: Iterable[uuid.UUID | None]) -> None:
        """Note how rows that stay stand before the deletion touches them."""
        fresh = {
            item
            for item in ids
            if item is not None and item not in self._watched[name] and item not in self._rows[name]
        }
        self._watched[name].update(self._read(name, fresh))

    def keep(
        self,
        actor: AnyActor,
        *,
        kind: str,
        noun: str,
        entity_id: uuid.UUID,
        reference: str,
        summary: dict[str, Any],
        at: datetime,
    ) -> DeletedRecord:
        """Store the deletion, once it has been carried out."""
        self.db.flush()
        changes: list[tuple[str, uuid.UUID, dict[str, tuple[Any, Any]]]] = []
        for name, before in self._watched.items():
            after = self._read(name, before)
            for record_id, was in before.items():
                now = after.get(record_id)
                if now is None:
                    self._rows[name][record_id] = was
                    continue
                moved = {
                    column: (value, now[column])
                    for column, value in was.items()
                    if value != now[column] and column not in ("updated_at", "version")
                }
                if moved:
                    changes.append((name, record_id, moved))
        record = DeletedRecord(
            id=new_id(),
            business_id=self.business_id,
            kind=kind,
            noun=noun,
            entity_id=entity_id,
            reference=reference,
            deleted_at=at,
            deleted_by_id=actor.user_id,
            summary=summary,
            payload=_pack(self._rows, changes),
        )
        self.db.add(record)
        self.db.flush()
        parties = {
            row.id: row.name
            for row in self.db.execute(
                select(Party.id, Party.name).where(
                    Party.id.in_({item["party_fk"] for item in self._documents})
                )
            ).all()
        }
        parties.update({key: row["name"] for key, row in self._rows.get("parties", {}).items()})
        for item in self._documents:
            self.db.add(
                DeletedDocument(
                    id=item["id"],
                    business_id=self.business_id,
                    record_fk=record.id,
                    number=item["number"],
                    copy_number=item["copy_number"],
                    kind=item["kind"],
                    issued_on=item["issued_on"],
                    issued_at=item["issued_at"],
                    issued_by_id=item["issued_by_id"],
                    source_type=item["source_type"],
                    party_name=parties.get(item["party_fk"]),
                    media_type=item["media_type"],
                    content=item["content"],
                )
            )
        self.db.flush()
        return record


# -- putting it back -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DocumentEntry:
    """One document that was issued, whether or not it still stands."""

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
    """``current``, ``replaced``, ``cancelled`` or ``deleted``."""
    record_id: uuid.UUID | None
    """The deletion it went with, to reinstate it by."""


class ReinstateService:
    """The register of issued documents and deletions, and undoing a deletion."""

    def __init__(self, session: DbSession, *, clock: Clock | None = None) -> None:
        self._db = session
        self._clock = clock or SystemClock()
        self._audit = AuditRecorder(session, self._clock)

    # -- reading ------------------------------------------------------------------------

    def documents(
        self,
        actor: AnyActor,
        *,
        kind: str | None = None,
        search: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[DocumentEntry], int]:
        """Every document ever issued, newest first, the deleted ones among them."""
        actor.require("audit.view")
        live = select(
            IssuedDocument.id,
            IssuedDocument.number,
            IssuedDocument.copy_number,
            IssuedDocument.kind,
            IssuedDocument.issued_on,
            IssuedDocument.issued_at,
            IssuedDocument.issued_by_id,
            Party.name.label("party"),
            IssuedDocument.source_type,
            IssuedDocument.cancelled_at,
            IssuedDocument.replaced_at,
            null().label("record_fk"),
        ).outerjoin(Party, Party.id == IssuedDocument.party_fk)
        gone = select(
            DeletedDocument.id,
            DeletedDocument.number,
            DeletedDocument.copy_number,
            DeletedDocument.kind,
            DeletedDocument.issued_on,
            DeletedDocument.issued_at,
            DeletedDocument.issued_by_id,
            DeletedDocument.party_name.label("party"),
            DeletedDocument.source_type,
            DeletedDocument.record_fk,
        )
        live = live.where(IssuedDocument.business_id == actor.business_id)
        gone = gone.where(DeletedDocument.business_id == actor.business_id)
        if kind:
            live = live.where(IssuedDocument.kind == kind)
            gone = gone.where(DeletedDocument.kind == kind)
        if search and search.strip():
            like = f"%{search.strip()}%"
            live = live.where(IssuedDocument.number.ilike(like) | Party.name.ilike(like))
            gone = gone.where(
                DeletedDocument.number.ilike(like) | DeletedDocument.party_name.ilike(like)
            )
        total = sum(
            self._db.scalar(select(func.count()).select_from(query.subquery())) or 0
            for query in (live, gone)
        )
        # Each list is read as far as the page reaches and the two are merged by date.
        reach = offset + limit
        rows = [
            *self._db.execute(live.order_by(IssuedDocument.issued_at.desc()).limit(reach)).all(),
            *self._db.execute(gone.order_by(DeletedDocument.issued_at.desc()).limit(reach)).all(),
        ]
        rows.sort(key=lambda row: (row.issued_at, row.number, row.copy_number), reverse=True)
        page = rows[offset:reach]
        names = self._users(row.issued_by_id for row in page)
        return [
            DocumentEntry(
                id=row.id,
                number=row.number,
                copy_number=row.copy_number,
                kind=row.kind,
                issued_on=row.issued_on,
                issued_at=row.issued_at,
                issued_by=names.get(row.issued_by_id),
                party=row.party,
                source_type=row.source_type,
                status="deleted"
                if row.record_fk is not None
                else "cancelled"
                if row.cancelled_at
                else "replaced"
                if row.replaced_at
                else "current",
                record_id=row.record_fk,
            )
            for row in page
        ], total

    def document(self, actor: AnyActor, document_id: uuid.UUID) -> DeletedDocument:
        actor.require("audit.view")
        found = self._db.get(DeletedDocument, document_id)
        if found is None or found.business_id != actor.business_id:
            raise NotFoundError("Document not found.")
        return found

    def deletions(
        self, actor: AnyActor, *, offset: int = 0, limit: int = 50
    ) -> tuple[list[tuple[DeletedRecord, str | None, str | None]], int]:
        """Permanent deletions, newest first, with who made and who undid each."""
        actor.require("audit.view")
        mine = DeletedRecord.business_id == actor.business_id
        total = self._db.scalar(select(func.count()).select_from(DeletedRecord).where(mine)) or 0
        rows = list(
            self._db.scalars(
                select(DeletedRecord)
                .where(mine)
                .order_by(DeletedRecord.deleted_at.desc(), DeletedRecord.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        names = self._users(
            who for row in rows for who in (row.deleted_by_id, row.reinstated_by_id)
        )
        return [
            (row, names.get(row.deleted_by_id), names.get(row.reinstated_by_id)) for row in rows
        ], total

    def _users(self, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID | None, str]:
        wanted = {item for item in ids if item is not None}
        return {
            row.id: row.full_name
            for row in self._db.execute(
                select(User.id, User.full_name).where(User.id.in_(wanted))
            ).all()
        }

    # -- reinstating --------------------------------------------------------------------

    def reinstate(self, actor: AnyActor, record_id: uuid.UUID) -> list[DeletedRecord]:
        """Undo a deletion. Returns it, after any other it could not come back without."""
        from nickland.application.services.purge import _require

        _require(actor)
        record = self._db.get(DeletedRecord, record_id)
        if record is None or record.business_id != actor.business_id:
            raise NotFoundError("Deleted record not found.")
        if record.reinstated_at is not None:
            raise ConflictError(f"{record.reference} was already reinstated.")
        work = _Reinstatement(self._db, actor.business_id, self._clock)
        try:
            with self._db.begin_nested():
                work.bring_back(record)
                work.settle()
        except IntegrityError as error:
            raise ConflictError(
                f"{record.reference} cannot be reinstated: what was recorded since uses the "
                "same number, amount or stock."
            ) from error
        at = self._clock.now()
        for item in work.done:
            item.reinstated_at = at
            item.reinstated_by_id = actor.user_id
            item.payload = None
            self._db.execute(
                sql_delete(DeletedDocument).where(DeletedDocument.record_fk == item.id)
            )
            self._audit.record(
                actor,
                "record_reinstated",
                entity_type=str(item.summary.get("table") or item.kind),
                entity_id=item.entity_id,
                entity_label=f"{item.noun} {item.reference}",
                reason="Reinstated",
                before=None,
                after={
                    "items": item.summary.get("items", []),
                    "counts": item.summary.get("counts", {}),
                },
            )
        self._db.flush()
        self._db.expire_all()
        return work.done


class _Reinstatement:
    def __init__(self, db: DbSession, business_id: uuid.UUID, clock: Clock) -> None:
        self.db = db
        self.business_id = business_id
        self.clock = clock
        self.done: list[DeletedRecord] = []
        self._kept: dict[uuid.UUID, _Kept] = {}
        self._entered: set[uuid.UUID] = set()
        self.touched: dict[str, set[uuid.UUID]] = defaultdict(set)
        self.pools: set[tuple[uuid.UUID, uuid.UUID]] = set()
        self.serials: set[uuid.UUID] = set()

    def _contents(self, record: DeletedRecord) -> _Kept:
        if record.id not in self._kept:
            if record.payload is None:
                raise ConflictError(f"{record.reference} was not kept and cannot be reinstated.")
            self._kept[record.id] = _unpack(record.payload)
        return self._kept[record.id]

    def bring_back(self, record: DeletedRecord) -> None:
        if record.id in self._entered:
            return
        self._entered.add(record.id)
        kept = self._contents(record)
        absent = self._absent(kept.rows)
        # What it was made from may have been deleted after it: that comes back first.
        for table, record_id in sorted(absent, key=str):
            holder = self._holding(table, record_id)
            if holder is not None:
                self.bring_back(holder)
        absent = {key for key in absent if not self._exists(*key)}
        self._insert(record, kept.rows, absent)
        self._take_back(kept.changes)
        for name, rows in kept.rows.items():
            self.touched[name].update(rows)
        for row in kept.rows.get("stock_movements", {}).values():
            self.pools.add((row["product_fk"], row["warehouse_fk"]))
            if row["serial_fk"] is not None:
                self.serials.add(row["serial_fk"])
        self.done.append(record)

    # -- references ---------------------------------------------------------------------

    def _references(self, name: str) -> dict[str, str]:
        """Each column of a table that names a row of another, and which."""
        from nickland.application.services.purge import UNDECLARED

        table = _table(name)
        found = {key.parent.name: key.column.table.name for key in table.foreign_keys}
        found.update(
            {
                column: parent
                for (child, column), parent in UNDECLARED.items()
                # A journal line's party is whoever its subledger is kept by: a party, or a
                # product for stock, or a person. It always came with the entry, so it stays.
                if child == name and (child, column) != ("journal_lines", "party_fk")
            }
        )
        return found

    def _absent(self, rows: Rows) -> set[tuple[str, uuid.UUID]]:
        """Rows the kept ones name that are neither among them nor still in place."""
        wanted: dict[str, set[uuid.UUID]] = defaultdict(set)
        for name, held in rows.items():
            for column, parent in self._references(name).items():
                wanted[parent].update(
                    row[column] for row in held.values() if row.get(column) is not None
                )
            if name == "issued_documents":
                for row in held.values():
                    parent = SOURCES.get(row["source_type"] or "", "")
                    if parent and row["source_id"] is not None:
                        wanted[parent].add(row["source_id"])
        absent: set[tuple[str, uuid.UUID]] = set()
        for parent, ids in wanted.items():
            missing = ids - set(rows.get(parent, {}))
            absent.update((parent, item) for item in missing - self._present(parent, missing))
        return absent

    def _present(self, name: str, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        table = _table(name)
        found: set[uuid.UUID] = set()
        for chunk in _chunks(ids):
            found.update(self.db.scalars(select(table.c.id).where(table.c.id.in_(chunk))).all())
        return found

    def _exists(self, name: str, record_id: uuid.UUID) -> bool:
        return bool(self._present(name, [record_id]))

    def _holding(self, name: str, record_id: uuid.UUID) -> DeletedRecord | None:
        """The deletion a missing row went with, where it can still be undone."""
        for record in self.db.scalars(
            select(DeletedRecord)
            .where(
                DeletedRecord.business_id == self.business_id,
                DeletedRecord.reinstated_at.is_(None),
                DeletedRecord.payload.is_not(None),
            )
            .order_by(DeletedRecord.deleted_at.desc())
        ):
            if record_id in self._contents(record).rows.get(name, {}):
                return record
        return None

    # -- writing ------------------------------------------------------------------------

    def _insert(
        self, record: DeletedRecord, rows: Rows, absent: set[tuple[str, uuid.UUID]]
    ) -> None:
        order = {table.name: index for index, table in enumerate(Base.metadata.sorted_tables)}
        later: list[tuple[str, uuid.UUID, dict[str, Any]]] = []
        for name in sorted(rows, key=lambda item: order.get(item, 0)):
            table = _table(name)
            references = self._references(name)
            declared = {key.parent.name for key in table.foreign_keys}
            for record_id, row in rows[name].items():
                values = {key: value for key, value in row.items() if key in table.c}
                held_back: dict[str, Any] = {}
                for column, parent in references.items():
                    target = values.get(column)
                    if target is None:
                        continue
                    if (parent, target) in absent:
                        if not table.c[column].nullable:
                            raise ConflictError(
                                f"{record.reference} cannot be reinstated: something it "
                                "depends on no longer exists."
                            )
                        values[column] = None
                    elif (
                        column in declared
                        and table.c[column].nullable
                        and target in rows.get(parent, {})
                        and order.get(parent, 0) >= order.get(name, 0)
                    ):
                        held_back[column] = target
                        values[column] = None
                if name == "issued_documents":
                    values["content"] = self._bytes_of(record_id)
                if name == "journal_entries":
                    values["number"] = self._journal_number(values)
                for field in table.c:
                    if isinstance(field.type, JSON) and values.get(field.name) is None:
                        values[field.name] = null()
                self.db.execute(insert(table).values(values))
                if held_back:
                    later.append((name, record_id, held_back))
        for name, record_id, held_back in later:
            table = _table(name)
            self.db.execute(update(table).where(table.c.id == record_id).values(held_back))

    def _journal_number(self, entry: dict[str, Any]) -> str | None:
        """The entry's own number, or the next one where another has taken it since.

        Journal numbers run on from the highest in use, so what is posted after a deletion
        may take the numbers it freed. No customer or supplier holds a journal number.
        """
        from nickland.application.services.journals import JournalService

        number: str | None = entry["number"]
        taken = number is not None and self.db.scalar(
            select(JournalEntry.id).where(
                JournalEntry.business_id == self.business_id, JournalEntry.number == number
            )
        )
        period = self.db.get(AccountingPeriod, entry["period_fk"]) if taken else None
        if period is None:
            return number
        return JournalService(self.db, clock=self.clock)._next_number(self.business_id, period)

    def _bytes_of(self, document_id: uuid.UUID) -> bytes:
        content = self.db.scalar(
            select(DeletedDocument.content).where(DeletedDocument.id == document_id)
        )
        if content is None:
            raise ConflictError("An issued document is missing from what was kept.")
        return content

    def _take_back(self, changes: list[tuple[str, uuid.UUID, dict[str, tuple[Any, Any]]]]) -> None:
        for name, record_id, moved in changes:
            table = _table(name)
            current = self.db.execute(select(table).where(table.c.id == record_id)).first()
            if current is None:
                continue
            values: dict[str, Any] = {}
            for column, (was, now) in moved.items():
                stands = current._mapping[column]
                if _is_figure(was) and _is_figure(now) and _is_figure(stands):
                    values[column] = stands + (was - now)
                elif stands == now and self._still_there(name, column, was):
                    values[column] = null() if was is None else was
            if any(_is_figure(value) and value < 0 for value in values.values()) and name in (
                "cost_layers",
                "stock_reservations",
            ):
                raise ConflictError("The stock it used has since been used elsewhere.")
            if values:
                self.db.execute(update(table).where(table.c.id == record_id).values(values))
                self.touched[name].add(record_id)

    def _still_there(self, name: str, column: str, value: Any) -> bool:
        """Whether a reference about to be put back still leads somewhere."""
        parent = self._references(name).get(column)
        return parent is None or value is None or self._exists(parent, value)

    # -- settling -----------------------------------------------------------------------

    def settle(self) -> None:
        """Work out again what follows from the rows, as a deletion does."""
        from nickland.application.services.purge import (
            _rebuild_stock,
            _refresh_states,
            _replace_serials,
        )

        self.db.flush()
        self.db.expire_all()
        self._stock_holds()
        _rebuild_stock(self.db, self.business_id, self.pools)
        _replace_serials(self.db, self.business_id, self.serials)
        self._allocations_fit()
        orders = set(self.touched["sales_orders"])
        orders |= self._parents("sales_order_lines", "order_fk")
        purchases = set(self.touched["purchase_orders"])
        purchases |= self._parents("purchase_order_lines", "order_fk")
        _refresh_states(
            self.db,
            self.business_id,
            self.clock,
            deposits=self.touched["customer_deposits"],
            invoices=self.touched["sales_invoices"],
            supplier_invoices=self.touched["supplier_invoices"],
            sales=self.touched["pos_sales"],
            purchase_orders=purchases,
            sales_orders=orders,
            obligations=self.touched["tax_obligations"],
        )
        self.db.flush()

    def _parents(self, name: str, column: str) -> set[uuid.UUID]:
        table = _table(name)
        found: set[uuid.UUID] = set()
        for chunk in _chunks(self.touched[name]):
            found.update(self.db.scalars(select(table.c[column]).where(table.c.id.in_(chunk))))
        return found

    def _stock_holds(self) -> None:
        """Goods put back must still be there to put back."""
        movements = _table("stock_movements")
        for product, warehouse in self.pools:
            totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
            for state, quantity in self.db.execute(
                select(movements.c.state, movements.c.quantity).where(
                    movements.c.business_id == self.business_id,
                    movements.c.product_fk == product,
                    movements.c.warehouse_fk == warehouse,
                )
            ):
                totals[state] += quantity
            if any(quantity < ZERO for quantity in totals.values()) or (
                totals["reserved"] > totals["usable"]
            ):
                raise ConflictError("The stock it used has since been used elsewhere.")

    def _allocations_fit(self) -> None:
        """No invoice may end up settled twice over."""
        for record_id in self.touched["sales_invoices"]:
            invoice = self.db.get(SalesInvoice, record_id)
            if invoice is not None and invoice.outstanding < ZERO:
                raise ConflictError(f"{invoice.number} has since been settled by another payment.")
        for record_id in self.touched["supplier_invoices"]:
            bill = self.db.get(SupplierInvoice, record_id)
            if bill is not None and bill.amount_paid + bill.amount_credited > bill.base_total:
                raise ConflictError(
                    f"{bill.supplier_reference} has since been settled by another payment."
                )


SOURCES: dict[str, str] = {
    "quotation": "quotations",
    "sales_order": "sales_orders",
    "sales_invoice": "sales_invoices",
    "purchase_order": "purchase_orders",
    "shipment": "shipments",
    "customer_receipt": "customer_receipts",
    "customer_deposit": "customer_deposits",
    "expense": "expenses",
    "pos_sale": "pos_sales",
}
"""What an issued document names as its source, and where that is kept."""


def _is_figure(value: Any) -> bool:
    return isinstance(value, Decimal | int) and not isinstance(value, bool)


__all__ = ["Archive", "DocumentEntry", "ReinstateService"]
