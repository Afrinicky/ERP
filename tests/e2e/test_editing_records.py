"""Editing, copying and deleting what the operator has written.

A customer, supplier or affiliate can be edited at any time and deleted until a record
names it; after that it is withdrawn instead. A quotation can be edited or deleted
until it is sent to the customer, and any quotation can be the start of a new one.
"""

from __future__ import annotations

from decimal import Decimal

from fastapi.testclient import TestClient

from tests.e2e.conftest import API


def _party(client: TestClient, name: str, **roles: bool | str) -> dict[str, str]:
    response = client.post(f"{API}/parties", json={"name": name, **roles})
    assert response.status_code == 201, response.text
    return dict(response.json())


def _product(client: TestClient, sku: str, name: str, **more: str) -> dict[str, str]:
    unit = client.get(f"{API}/units").json()[0]
    response = client.post(
        f"{API}/products", json={"sku": sku, "name": name, "stock_unit_id": unit["id"], **more}
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def _quotation(client: TestClient, customer: str, supplier: str, product: str) -> dict:
    response = client.post(
        f"{API}/quotations",
        json={
            "customer_id": customer,
            "customer_reference": "BSH/RFQ/88",
            "terms": "Delivery within two weeks.",
            "lines": [
                {
                    "description": "EDTA tubes",
                    "quantity": "500",
                    "product_id": product,
                    "unit_cost": "1.20",
                    "margin_method": "markup_on_cost",
                    "margin_rate": "0.25",
                    "sources": [
                        {
                            "kind": "supplier",
                            "quantity": "500",
                            "unit_cost": "1.20",
                            "supplier_id": supplier,
                            "lead_time_days": 7,
                        }
                    ],
                },
                {"description": "Plain tubes", "quantity": "200", "unit_cost": "0.80"},
            ],
            "expenses": [{"category": "Freight", "amount": "50", "method": "by_value"}],
        },
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


class TestParties:
    def test_a_party_is_edited(self, admin_client: TestClient) -> None:
        party = _party(admin_client, "Banhart Hospital", is_customer=True)
        response = admin_client.patch(
            f"{API}/parties/{party['id']}",
            json={"name": "Banhart Specialist Hospital", "telephone": "0302 123 456"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["name"] == "Banhart Specialist Hospital"

    def test_an_unused_party_is_deleted(self, admin_client: TestClient) -> None:
        party = _party(admin_client, "Typo Supplies", is_supplier=True)
        assert admin_client.delete(f"{API}/parties/{party['id']}").status_code == 204
        assert admin_client.get(f"{API}/parties/{party['id']}").status_code == 404
        trail = admin_client.get(f"{API}/audit").json()["items"]
        assert any(item["action"] == "party_deleted" for item in trail)

    def test_a_party_named_on_a_record_is_withdrawn_not_deleted(
        self, admin_client: TestClient
    ) -> None:
        customer = _party(admin_client, "Banhart Hospital", is_customer=True)
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        _quotation(admin_client, customer["id"], supplier["id"], product["id"])

        refused = admin_client.delete(f"{API}/parties/{customer['id']}")
        assert refused.status_code == 409
        assert "quotations" in refused.json()["error"]["message"]
        assert "Withdraw" in refused.json()["error"]["message"]

        withdrawn = admin_client.patch(f"{API}/parties/{customer['id']}", json={"is_active": False})
        assert withdrawn.status_code == 200
        assert withdrawn.json()["is_active"] is False

    def test_a_supplier_is_linked_to_a_product_and_unlinked(self, admin_client: TestClient) -> None:
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        linked = admin_client.put(
            f"{API}/supplier-products",
            json={
                "supplier_id": supplier["id"],
                "product_id": product["id"],
                "last_price": "1.20",
                "lead_time_days": 7,
                "is_preferred": True,
            },
        )
        assert linked.status_code == 200, linked.text
        assert linked.json()["supplier_party_name"] == "DCL Ghana"

        listed = admin_client.get(f"{API}/products/{product['id']}/suppliers").json()
        assert [item["supplier_party_name"] for item in listed] == ["DCL Ghana"]

        assert admin_client.delete(f"{API}/supplier-products/{listed[0]['id']}").status_code == 204
        assert admin_client.get(f"{API}/products/{product['id']}/suppliers").json() == []

        again = admin_client.put(
            f"{API}/supplier-products",
            json={"supplier_id": supplier["id"], "product_id": product["id"]},
        )
        assert again.status_code == 200
        assert len(admin_client.get(f"{API}/products/{product['id']}/suppliers").json()) == 1


class TestQuotations:
    def test_the_draft_carries_everything_needed_to_write_it_again(
        self, admin_client: TestClient
    ) -> None:
        customer = _party(admin_client, "Banhart Hospital", is_customer=True)
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])

        response = admin_client.get(f"{API}/quotations/{quotation['id']}/draft")
        assert response.status_code == 200, response.text
        draft = response.json()
        assert draft["customer_name"] == "Banhart Hospital"
        assert draft["customer_reference"] == "BSH/RFQ/88"
        assert [line["description"] for line in draft["lines"]] == ["EDTA tubes", "Plain tubes"]
        first = draft["lines"][0]
        assert first["sku"] == "ED001"
        assert Decimal(first["margin_rate"]) == Decimal("0.25")
        assert first["sources"][0]["supplier_name"] == "DCL Ghana"
        assert first["sources"][0]["lead_time_days"] == 7
        assert draft["lines"][1]["margin_rate"] is None
        assert draft["expenses"][0]["category"] == "Freight"

    def test_a_draft_is_edited_and_keeps_its_number(self, admin_client: TestClient) -> None:
        customer = _party(
            admin_client, "Banhart Hospital", is_customer=True, tax_treatment="not_withholding"
        )
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])

        edited = admin_client.put(
            f"{API}/quotations/{quotation['id']}",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "EDTA tubes",
                        "quantity": "600",
                        "unit_cost": "1.20",
                        "margin_method": "markup_on_cost",
                        "margin_rate": "0.30",
                    }
                ],
            },
        )
        assert edited.status_code == 200, edited.text
        body = edited.json()
        assert body["number"] == quotation["number"]
        assert [line["quantity"] for line in body["lines"]] == ["600.000000"]
        assert Decimal(body["lines"][0]["unit_net_price"]) == Decimal("1.56")

    def test_a_sent_quotation_is_not_edited_or_deleted(self, admin_client: TestClient) -> None:
        customer = _party(admin_client, "Banhart Hospital", is_customer=True)
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])
        issued = admin_client.post(
            f"{API}/quotations/{quotation['id']}/issue", json={"valid_until": "2026-12-31"}
        )
        assert issued.status_code == 200, issued.text

        draft = admin_client.get(f"{API}/quotations/{quotation['id']}/draft").json()
        body = {
            "customer_id": draft["customer_id"],
            "lines": [{"description": "x", "quantity": "1", "unit_cost": "1"}],
        }
        assert admin_client.put(f"{API}/quotations/{quotation['id']}", json=body).status_code == 409
        assert admin_client.delete(f"{API}/quotations/{quotation['id']}").status_code == 409

    def test_any_quotation_starts_a_new_one_for_another_customer(
        self, admin_client: TestClient
    ) -> None:
        customer = _party(admin_client, "Banhart Hospital", is_customer=True)
        other = _party(admin_client, "Korle Bu Laboratory", is_customer=True)
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])
        admin_client.post(
            f"{API}/quotations/{quotation['id']}/issue", json={"valid_until": "2026-12-31"}
        )

        draft = admin_client.get(f"{API}/quotations/{quotation['id']}/draft").json()
        lines = [
            {
                key: line[key]
                for key in (
                    "description",
                    "quantity",
                    "product_id",
                    "unit_cost",
                    "margin_method",
                    "margin_rate",
                )
            }
            | {
                "sources": [
                    {key: source[key] for key in ("kind", "quantity", "unit_cost", "supplier_id")}
                    for source in line["sources"]
                ]
            }
            for line in draft["lines"]
        ]
        expenses = [
            {key: expense[key] for key in ("category", "amount", "method")}
            for expense in draft["expenses"]
        ]
        copy = admin_client.post(
            f"{API}/quotations",
            json={"customer_id": other["id"], "lines": lines, "expenses": expenses},
        )
        assert copy.status_code == 200, copy.text
        assert copy.json()["number"] != quotation["number"]
        assert copy.json()["customer_name"] == "Korle Bu Laboratory"
        original = admin_client.get(f"{API}/quotations/{quotation['id']}").json()
        assert copy.json()["lines"][0]["unit_net_price"] == original["lines"][0]["unit_net_price"]

    def test_a_draft_is_deleted(self, admin_client: TestClient) -> None:
        customer = _party(admin_client, "Banhart Hospital", is_customer=True)
        supplier = _party(admin_client, "DCL Ghana", is_supplier=True)
        product = _product(admin_client, "ED001", "EDTA tubes")
        quotation = _quotation(admin_client, customer["id"], supplier["id"], product["id"])
        assert admin_client.delete(f"{API}/quotations/{quotation['id']}").status_code == 204
        assert admin_client.get(f"{API}/quotations/{quotation['id']}").status_code == 404
        # With its only quotation gone, the customer can be deleted too.
        assert admin_client.delete(f"{API}/parties/{customer['id']}").status_code == 204
