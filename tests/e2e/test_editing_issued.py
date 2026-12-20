"""Editing issued records over HTTP: orders change in place, printed copies follow."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import API
from tests.e2e.test_editing_records import _party, _product, _quotation


def _order(client: TestClient) -> dict:
    customer = _party(client, "Edit Clinic", is_customer=True)
    supplier = _party(client, "Edit Supplies", is_supplier=True)
    product = _product(client, "EDIT-1", "Edit tubes")
    quotation = _quotation(client, customer["id"], supplier["id"], product["id"])
    issued = client.post(
        f"{API}/quotations/{quotation['id']}/issue", json={"valid_until": "2026-12-31"}
    )
    assert issued.status_code == 200, issued.text
    accepted = client.post(
        f"{API}/orders/quotations/{quotation['id']}/acceptance",
        json={"method": "purchase_order", "reference": "LPO-7"},
    )
    assert accepted.status_code in (200, 201), accepted.text
    converted = client.post(f"{API}/orders/quotations/{quotation['id']}/convert", json={})
    assert converted.status_code in (200, 201), converted.text
    return dict(converted.json())


class TestEditingIssued:
    def test_a_sales_order_is_changed_in_place(self, admin_client: TestClient) -> None:
        order = _order(admin_client)
        lines = [
            {
                "line_id": line["id"],
                "product_id": line["product_fk"],
                "description": line["description"],
                "quantity": line["quantity_ordered"],
                "unit_price": line["unit_price"],
            }
            for line in order["lines"]
        ]
        lines[1]["unit_price"] = "2.00"
        changed = admin_client.put(
            f"{API}/orders/{order['id']}",
            json={"lines": lines, "customer_reference": "LPO-7A"},
        )
        assert changed.status_code == 200, changed.text
        body = changed.json()
        assert body["number"] == order["number"]
        assert body["customer_reference"] == "LPO-7A"
        assert body["lines"][1]["unit_price"].startswith("2.00")

    def test_an_issued_purchase_order_is_changed_and_printed_again(
        self, admin_client: TestClient
    ) -> None:
        supplier = _party(admin_client, "Stock Supplies", is_supplier=True)
        raised = admin_client.post(
            f"{API}/purchases/orders",
            json={
                "supplier_id": supplier["id"],
                "purpose": "replenishment",
                "lines": [{"description": "Gloves", "quantity": "10", "unit_cost": "4"}],
            },
        )
        assert raised.status_code in (200, 201), raised.text
        order = raised.json()
        assert admin_client.post(f"{API}/purchases/orders/{order['id']}/approve").status_code == 200
        sent = admin_client.post(f"{API}/purchases/orders/{order['id']}/issue")
        assert sent.status_code == 200, sent.text
        printed = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "purchase_order",
                "source_type": "purchase_order",
                "source_id": order["id"],
            },
        )
        assert printed.status_code in (200, 201), printed.text

        line = sent.json()["lines"][0]
        changed = admin_client.put(
            f"{API}/purchases/orders/{order['id']}",
            json={
                "supplier_id": supplier["id"],
                "exchange_rate": sent.json()["exchange_rate"],
                "currency_code": sent.json()["currency_code"],
                "lines": [
                    {
                        "line_id": line["id"],
                        "description": "Gloves, nitrile",
                        "quantity": "12",
                        "unit_cost": "4",
                    }
                ],
            },
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["number"] == sent.json()["number"]
        assert changed.json()["total"].startswith("48")

        copies = [
            item
            for item in admin_client.get(f"{API}/documents/issued").json()
            if item["number"] == printed.json()["number"]
        ]
        assert sorted(item["copy_number"] for item in copies) == [1, 2]
        assert [
            item["replaced_at"] is not None
            for item in sorted(copies, key=lambda item: item["copy_number"])
        ] == [True, False]
