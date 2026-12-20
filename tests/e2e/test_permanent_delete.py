"""Permanent deletion over HTTP: the plan, the typed sentence, and the deletion."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import API
from tests.e2e.test_editing_records import _party, _product, _quotation


class TestPermanentDelete:
    def test_a_sent_quotation_is_deleted_with_its_revisions(self, admin_client: TestClient) -> None:
        customer = _party(admin_client, "Demo Clinic", is_customer=True)
        supplier = _party(admin_client, "Demo Supplies", is_supplier=True)
        product = _product(admin_client, "DEMO-1", "Demo tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])
        issued = admin_client.post(
            f"{API}/quotations/{quotation['id']}/issue", json={"valid_until": "2026-12-31"}
        )
        assert issued.status_code == 200, issued.text

        plan = admin_client.get(f"{API}/purge/quotation/{quotation['id']}")
        assert plan.status_code == 200, plan.text
        body = plan.json()
        assert body["sentence"] == f"Delete {issued.json()['number']} permanently"
        assert body["items"][0]["root"] is True

        refused = admin_client.post(
            f"{API}/purge/quotation/{quotation['id']}", json={"confirmation": "yes"}
        )
        assert refused.status_code == 409, refused.text

        done = admin_client.post(
            f"{API}/purge/quotation/{quotation['id']}",
            json={"confirmation": body["sentence"].lower()},
        )
        assert done.status_code == 200, done.text
        assert admin_client.get(f"{API}/quotations/{quotation['id']}").status_code == 404
        trail = admin_client.get(f"{API}/audit").json()["items"]
        assert any(item["action"] == "record_purged" for item in trail)

    def test_a_named_customer_is_deleted_with_what_names_them(
        self, admin_client: TestClient
    ) -> None:
        customer = _party(admin_client, "Test Hospital", is_customer=True)
        supplier = _party(admin_client, "Test Supplier", is_supplier=True)
        product = _product(admin_client, "TEST-1", "Test tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])
        plan = admin_client.get(f"{API}/purge/party/{customer['id']}").json()
        assert {item["noun"] for item in plan["items"]} >= {"Customer", "Quotation"}
        done = admin_client.post(
            f"{API}/purge/party/{customer['id']}", json={"confirmation": plan["sentence"]}
        )
        assert done.status_code == 200, done.text
        assert admin_client.get(f"{API}/parties/{customer['id']}").status_code == 404
        assert admin_client.get(f"{API}/quotations/{quotation['id']}").status_code == 404
        assert admin_client.get(f"{API}/parties/{supplier['id']}").status_code == 200

    def test_an_unknown_kind_is_not_found(self, admin_client: TestClient) -> None:
        response = admin_client.get(f"{API}/purge/business/00000000-0000-0000-0000-000000000000")
        assert response.status_code == 404
