"""The order file: everything about an order, for Finance and Reports."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Query

from nickland.application.services.order_file import OrderSummary
from nickland.interface.dependencies import ActorDependency, OrderFileDependency
from nickland.interface.finance_schemas import (
    OrderCostReply,
    OrderEntryReply,
    OrderFileReply,
    OrderFilesReply,
    OrderMoneyReply,
    OrderSummaryReply,
)

router = APIRouter(prefix="/order-files", tags=["order files"])


def _summary(item: OrderSummary) -> OrderSummaryReply:
    order = item.order
    return OrderSummaryReply(
        id=order.id,
        number=order.number,
        customer=item.customer,
        customer_reference=order.customer_reference,
        ordered_on=order.ordered_on,
        currency_code=order.currency_code,
        stage=item.stage,
        money=OrderMoneyReply.model_validate(item.money),
    )


@router.get("", response_model=OrderFilesReply, summary="Orders, with what each earned and cost")
def order_files(
    actor: ActorDependency,
    service: OrderFileDependency,
    search: str | None = Query(default=None, max_length=120),
    start: date | None = None,
    end: date | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
) -> OrderFilesReply:
    found, total = service.orders(
        actor, search=search, start=start, end=end, offset=offset, limit=limit
    )
    return OrderFilesReply(items=[_summary(item) for item in found], total=total)


@router.get("/{order_id}", response_model=OrderFileReply, summary="Everything about one order")
def order_file(
    order_id: uuid.UUID, actor: ActorDependency, service: OrderFileDependency
) -> OrderFileReply:
    kept = service.file(actor, order_id)
    return OrderFileReply(
        order=_summary(kept.summary),
        costs=[OrderCostReply.model_validate(item) for item in kept.costs],
        entries=[OrderEntryReply.model_validate(item) for item in kept.entries],
    )
