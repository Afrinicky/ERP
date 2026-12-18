"""A customer's address, kept on the party and printed where the customer is named.

The address is entered with the customer, amended with it and read back with it. The
quotation on paper carries the quotation's own number, and asking for it again returns
the copy kept rather than a second number.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import nickland.documents.service as document_service
from nickland.documents.render import render_html
from tests.e2e.conftest import API
from tests.e2e.test_editing_records import _party, _product, _quotation

ADDRESS = {
    "address_line": "Guggisberg Avenue",
    "city": "Korle Bu",
    "region": "Greater Accra",
    "digital_address": "GA-221-0544",
}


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


def _customer(client: TestClient) -> dict[str, Any]:
    response = client.post(
        f"{API}/parties",
        json={"name": "Korle Bu Teaching Hospital", "is_customer": True, **ADDRESS},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


class TestTheAddress:
    def test_it_is_kept_with_the_customer(self, admin_client: TestClient) -> None:
        customer = _customer(admin_client)
        for key, value in ADDRESS.items():
            assert customer[key] == value
        read = admin_client.get(f"{API}/parties/{customer['id']}").json()
        assert read["city"] == "Korle Bu"

    def test_it_is_amended_with_the_customer(self, admin_client: TestClient) -> None:
        customer = _customer(admin_client)
        amended = admin_client.patch(
            f"{API}/parties/{customer['id']}", json={"city": "Accra", "region": None}
        )
        assert amended.status_code == 200, amended.text
        assert amended.json()["city"] == "Accra"
        assert amended.json()["region"] is None
        assert amended.json()["address_line"] == "Guggisberg Avenue"

    def test_one_can_be_added_later(self, admin_client: TestClient) -> None:
        party = _party(admin_client, "Ridge Regional Hospital", is_customer=True)
        assert party["city"] is None
        amended = admin_client.patch(
            f"{API}/parties/{party['id']}", json={"address_line": "Castle Road", "city": "Accra"}
        )
        assert amended.status_code == 200, amended.text
        assert amended.json()["address_line"] == "Castle Road"

    def test_a_customer_with_an_address_can_still_be_deleted(
        self, admin_client: TestClient
    ) -> None:
        customer = _customer(admin_client)
        assert admin_client.delete(f"{API}/parties/{customer['id']}").status_code == 204


class TestTheQuotationOnPaper:
    def test_it_carries_the_quotation_number_and_the_address(
        self, admin_client: TestClient, printed: list[str]
    ) -> None:
        customer = _customer(admin_client)
        supplier = _party(admin_client, "MedSource", is_supplier=True)
        product = _product(admin_client, "INF001", "Infusion pump")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])
        issued = admin_client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        assert issued.status_code == 200, issued.text

        ask = {"type_code": "quotation", "source_type": "quotation", "source_id": quotation["id"]}
        first = admin_client.post(f"{API}/documents/issue", json=ask)
        assert first.status_code == 201, first.text
        assert first.json()["number"] == issued.json()["number"]
        page = printed[-1]
        assert "Guggisberg Avenue" in page and "GA-221-0544" in page

        again = admin_client.post(f"{API}/documents/issue", json=ask)
        assert again.status_code == 201, again.text
        assert again.json()["id"] == first.json()["id"]
        assert len(printed) == 1
