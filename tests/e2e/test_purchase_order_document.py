"""A purchase order on paper, to send to the supplier.

The page carries the order's own number, so the supplier's invoice quotes the number
the file holds; asking again returns the copy kept; a draft cannot be sent.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import nickland.documents.service as document_service
from nickland.documents.render import render_html
from tests.e2e.conftest import API
from tests.e2e.test_editing_records import _party, _product


@pytest.fixture
def printed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    pages: list[str] = []
    real = document_service.render_pdf

    def capture(context: Any, **kwargs: Any) -> Any:
        pages.append(
            render_html(context, options=kwargs.get("options"), definition=kwargs.get("definition"))
        )
        return real(context, **kwargs)

    monkeypatch.setattr(document_service, "render_pdf", capture)
    return pages


def _draft_order(client: TestClient) -> dict[str, Any]:
    supplier = _party(client, "MedEquip Supplies", is_supplier=True)
    product = _product(client, "SYR-PUMP", "Syringe pump")
    raised = client.post(
        f"{API}/purchases/orders",
        json={
            "supplier_id": supplier["id"],
            "purpose": "replenishment",
            "lines": [
                {
                    "product_id": product["id"],
                    "description": "Syringe pump",
                    "quantity": "6",
                    "unit_cost": "4200",
                }
            ],
        },
    )
    assert raised.status_code == 201, raised.text
    return dict(raised.json())


def _paper(client: TestClient, order_id: str) -> Any:
    return client.post(
        f"{API}/documents/issue",
        json={
            "type_code": "purchase_order",
            "source_type": "purchase_order",
            "source_id": order_id,
        },
    )


def test_an_issued_order_prints_under_its_own_number(
    admin_client: TestClient, printed: list[str]
) -> None:
    order = _draft_order(admin_client)
    assert admin_client.post(f"{API}/purchases/orders/{order['id']}/approve").status_code == 200
    issued = admin_client.post(f"{API}/purchases/orders/{order['id']}/issue").json()

    first = _paper(admin_client, order["id"])
    assert first.status_code == 201, first.text
    assert first.json()["number"] == issued["number"]
    page = printed[-1]
    assert "MedEquip Supplies" in page and "Syringe pump" in page

    again = _paper(admin_client, order["id"])
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert len(printed) == 1


def test_a_draft_order_is_not_sent(admin_client: TestClient) -> None:
    order = _draft_order(admin_client)
    refused = _paper(admin_client, order["id"])
    assert refused.status_code == 409, refused.text
