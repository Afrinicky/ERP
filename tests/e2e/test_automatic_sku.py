"""A new product's SKU is filled in from the business's SKU series unless one is typed.

The series is the first letters of the product's name and a running number that never
restarts, ``PAT-MON-0001``, and is set out beside document numbering in Settings.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import API


def _add(client: TestClient, name: str, sku: str | None = None) -> dict[str, str]:
    unit = client.get(f"{API}/units").json()[0]
    body = {"name": name, "stock_unit_id": unit["id"]}
    if sku is not None:
        body["sku"] = sku
    response = client.post(f"{API}/products", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


class TestAutomaticSku:
    def test_a_product_saved_without_a_sku_is_given_one(self, admin_client: TestClient) -> None:
        assert _add(admin_client, "Patient monitor, 5-parameter")["sku"] == "PAT-MON-0001"
        assert _add(admin_client, "Syringe pump", sku="")["sku"] == "SYR-PUM-0002"

    def test_a_typed_sku_overrides_the_series(self, admin_client: TestClient) -> None:
        assert _add(admin_client, "Infusion stand", sku="inf-stand-5")["sku"] == "INF-STAND-5"
        assert _add(admin_client, "Pulse oximeter")["sku"] == "PUL-OXI-0001"

    def test_the_form_is_shown_the_sku_it_will_get(self, admin_client: TestClient) -> None:
        response = admin_client.get(
            f"{API}/products/next-sku", params={"name": "Wheelchair, folding"}
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"sku": "WHE-FOL-0001"}
        assert _add(admin_client, "Wheelchair, folding")["sku"] == "WHE-FOL-0001"


class TestSkuSeriesSettings:
    def test_the_series_is_listed_with_document_numbering(self, admin_client: TestClient) -> None:
        series = next(
            sequence
            for sequence in admin_client.get(f"{API}/numbering").json()
            if sequence["document_kind"] == "product"
        )
        assert series["document_label"] == "Product SKU"
        assert series["pattern"] == "{name}-{counter:4}"
        assert series["preview"] == "PAT-MON-0001"

    def test_the_category_can_be_put_first(self, admin_client: TestClient) -> None:
        preview = admin_client.get(
            f"{API}/numbering/product/preview",
            params={"pattern": "{category}-{name}-{counter:4}"},
        )
        assert preview.json() == "MED-PAT-MON-0001"
        response = admin_client.patch(
            f"{API}/numbering/product", json={"pattern": "{category}-{name}-{counter:4}"}
        )
        assert response.status_code == 200, response.text
        assert _add(admin_client, "Syringe pump")["sku"] == "SYR-PUM-0001"

    def test_a_document_pattern_cannot_take_the_product_name(
        self, admin_client: TestClient
    ) -> None:
        response = admin_client.patch(
            f"{API}/numbering/quotation", json={"pattern": "{name}-{counter:4}"}
        )
        assert response.status_code == 422, response.text
        assert response.json()["error"]["field"] == "pattern"
