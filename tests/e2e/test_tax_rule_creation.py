"""A tax rule and its conditions are created together, or not at all."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

API = "/api/v1"


def _rule(code: str, conditions: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "code": code,
        "name": "Withholding on goods we sell",
        "category": "withholding",
        "treatment": "withheld",
        "rate": "0.03",
        "applies_to_sales": True,
        "recoverable_account_code": "11300",
        "conditions": conditions,
    }


class TestRuleWithConditions:
    def test_the_condition_is_saved_with_the_rule(self, admin_client: TestClient) -> None:
        response = admin_client.post(
            f"{API}/taxation/rules",
            json=_rule(
                "wht_goods_sold",
                [{"field": "party_is_withholding_agent", "operator": "equals", "value": "true"}],
            ),
        )
        assert response.status_code == 201, response.text
        assert [item["field"] for item in response.json()["conditions"]] == [
            "party_is_withholding_agent"
        ]

    def test_a_refused_condition_leaves_no_rule(self, admin_client: TestClient) -> None:
        response = admin_client.post(
            f"{API}/taxation/rules",
            json=_rule(
                "wht_refused",
                [{"field": "party_is_withholding_agent", "operator": "between", "value": "x"}],
            ),
        )
        assert response.status_code >= 400
        codes = {rule["code"] for rule in admin_client.get(f"{API}/taxation/rules").json()}
        assert "wht_refused" not in codes
