"""One order over HTTP, from the quotation to the receipt that closes it.

Quoted, agreed, bought in, delivered with a waybill, then paid for two months later. The
customer is never sent another invoice: delivery is what puts the amount due on their
account, and the payment closes the order.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import API
from tests.e2e.test_editing_records import _party, _product

D = Decimal


def _ok(response: Any) -> Any:
    assert response.status_code in (200, 201), response.text
    return response.json()


class Walk:
    """An order carried as far as a test needs it."""

    def __init__(self, client: TestClient, **product: Any) -> None:
        self.client = client
        self.customer = _party(client, "Banhart Hospital", is_customer=True)
        self.supplier = _party(client, "Shenzhen Medical", is_supplier=True)
        self.product = _product(client, "MON-1", "Patient monitor", **product)
        self.quotation = _ok(
            client.post(
                f"{API}/quotations",
                json={
                    "customer_id": self.customer["id"],
                    "lines": [
                        {
                            "description": "Patient monitor",
                            "quantity": "4",
                            "product_id": self.product["id"],
                            "unit_cost": "1000",
                            "margin_method": "markup_on_cost",
                            "margin_rate": "0.5",
                            "sources": [
                                {
                                    "kind": "supplier",
                                    "quantity": "4",
                                    "unit_cost": "1000",
                                    "supplier_id": self.supplier["id"],
                                }
                            ],
                        }
                    ],
                },
            )
        )
        _ok(client.post(f"{API}/quotations/{self.quotation['id']}/issue", json={}))
        self.pro_forma = self.print("pro_forma", "quotation", self.quotation["id"])
        _ok(
            client.post(
                f"{API}/orders/quotations/{self.quotation['id']}/acceptance",
                json={"method": "purchase_order", "reference": "LPO-7"},
            )
        )
        self.order = _ok(
            client.post(f"{API}/orders/quotations/{self.quotation['id']}/convert", json={})
        )

    def print(self, type_code: str, source_type: str, source_id: str, **more: Any) -> Any:
        return _ok(
            self.client.post(
                f"{API}/documents/issue",
                json={
                    "type_code": type_code,
                    "source_type": source_type,
                    "source_id": source_id,
                    **more,
                },
            )
        )

    def buy(self) -> Any:
        line = self.order["lines"][0]
        purchase = _ok(
            self.client.post(
                f"{API}/purchases/orders",
                json={
                    "supplier_id": self.supplier["id"],
                    "sales_order_id": self.order["id"],
                    "lines": [
                        {
                            "description": line["description"],
                            "quantity": "4",
                            "unit_cost": "1000",
                            "product_id": self.product["id"],
                            "sales_order_line_id": line["id"],
                        }
                    ],
                },
            )
        )
        _ok(self.client.post(f"{API}/purchases/orders/{purchase['id']}/approve"))
        sent = _ok(self.client.post(f"{API}/purchases/orders/{purchase['id']}/issue"))
        _ok(
            self.client.post(
                f"{API}/purchases/receipts",
                json={
                    "purchase_order_id": sent["id"],
                    "lines": [
                        {
                            "purchase_order_line_id": sent["lines"][0]["id"],
                            "quantity_received": "4",
                        }
                    ],
                },
            )
        )
        return sent

    def deliver(self, **more: Any) -> Any:
        shipment = _ok(
            self.client.post(
                f"{API}/dispatch/shipments",
                json={
                    "sales_order_id": self.order["id"],
                    "lines": [
                        {"sales_order_line_id": self.order["lines"][0]["id"], "quantity": "4"}
                    ],
                },
            )
        )
        base = f"{API}/dispatch/shipments/{shipment['id']}"
        _ok(self.client.post(f"{base}/pack", json={"package_count": 1}))
        sent = _ok(
            self.client.post(f"{base}/dispatch", json={"mode": "collection", "package_count": 1})
        )
        return _ok(
            self.client.post(
                f"{base}/deliver",
                json={
                    "outcomes": [{"shipment_line_id": sent["lines"][0]["id"], "delivered": "4"}],
                    "recipient_name": "Ama Serwaa",
                    "recipient_role": "Stores officer",
                    **more,
                },
            )
        )

    def now(self) -> Any:
        return _ok(self.client.get(f"{API}/orders/{self.order['id']}"))

    def pay(self, **more: Any) -> Any:
        return _ok(
            self.client.post(
                f"{API}/receivables/receipts",
                json={
                    "customer_id": self.customer["id"],
                    "sales_order_id": self.order["id"],
                    "reference": "TRF-1",
                    **more,
                },
            )
        )

    def file(self) -> Any:
        return _ok(self.client.get(f"{API}/order-files/{self.order['id']}"))


@pytest.fixture
def walk(admin_client: TestClient) -> Walk:
    return Walk(admin_client)


class TestTheOrderCloses:
    def test_paying_the_agreed_total_leaves_no_pesewa(self, walk: Walk) -> None:
        """The order is totalled once and the bill tax by tax; the customer pays the
        figure on the pro forma, and the order closes on it."""
        walk.buy()
        walk.deliver()
        waiting = walk.now()
        agreed = D(waiting["total_payable"]).quantize(D("0.01"))
        assert D(waiting["invoice_outstanding"]) == agreed
        assert D(waiting["balance_due"]) == agreed
        walk.pay(amount=str(agreed))
        closed = walk.now()
        assert closed["stage"] == "completed"
        assert D(closed["balance_due"]) == D("0")
        assert D(closed["amount_paid"]) == agreed

    def test_delivery_leaves_only_the_payment(self, walk: Walk) -> None:
        walk.buy()
        walk.deliver(payment_due_on="2027-02-28")
        waiting = walk.now()
        assert waiting["stage"] == "awaiting_payment"
        assert waiting["payment_due_on"] == "2027-02-28"

        owed = D(waiting["invoice_outstanding"]) - D(waiting["invoice_withholding"])
        receipt = walk.pay(amount=str(owed))
        assert walk.now()["stage"] == "completed"

        payments = _ok(walk.client.get(f"{API}/receivables/orders/{walk.order['id']}/payments"))
        assert [(item["kind"], item["id"]) for item in payments] == [
            ("customer_receipt", receipt["id"])
        ]
        printed = walk.print("receipt", "customer_receipt", receipt["id"])
        found = _ok(
            walk.client.get(
                f"{API}/documents/issued",
                params={"source_type": "customer_receipt", "source_id": receipt["id"]},
            )
        )
        assert [item["number"] for item in found] == [printed["number"]]

    def test_the_date_of_payment_can_be_moved(self, walk: Walk) -> None:
        walk.buy()
        walk.deliver()
        moved = walk.client.put(
            f"{API}/receivables/orders/{walk.order['id']}/payment-due",
            json={"due_on": "2027-03-15"},
        )
        assert moved.status_code == 204, moved.text
        assert walk.now()["payment_due_on"] == "2027-03-15"

    def test_the_pro_forma_already_issued_is_found(self, walk: Walk) -> None:
        found = _ok(
            walk.client.get(
                f"{API}/documents/issued",
                params={"source_type": "quotation", "source_id": walk.quotation["id"]},
            )
        )
        assert walk.pro_forma["number"] in [item["number"] for item in found]


class TestGoodsComeBack:
    """Goods sent back for good are taken off once: from the bill, the profit and the debt."""

    def _delivered(self, walk: Walk, **deposit: Any) -> tuple[Any, Decimal]:
        walk.buy()
        if deposit:
            _ok(
                walk.client.post(
                    f"{API}/receivables/deposits",
                    json={
                        "customer_id": walk.customer["id"],
                        "sales_order_id": walk.order["id"],
                        **deposit,
                    },
                )
            )
        shipment = walk.deliver()
        return shipment, D(walk.now()["total_payable"]).quantize(D("0.01"))

    def _send_back(self, walk: Walk, shipment: Any, quantity: str) -> None:
        _ok(
            walk.client.post(
                f"{API}/dispatch/shipments/{shipment['id']}/lines/"
                f"{shipment['lines'][0]['id']}/return",
                json={"quantity": quantity, "reason": "Not needed", "replacement_owed": False},
            )
        )

    def _owed(self, walk: Walk) -> Decimal:
        """What the ledger says the customer owes; below zero, what they are owed."""
        statement = _ok(
            walk.client.get(
                f"{API}/receivables/customers/{walk.customer['id']}/statement",
                params={"start": "2020-01-01", "end": "2030-12-31"},
            )
        )
        return D(statement["closing"])

    def test_a_return_before_payment_is_counted_once(self, walk: Walk) -> None:
        shipment, agreed = self._delivered(walk)
        before = walk.file()["order"]["money"]
        self._send_back(walk, shipment, "1")
        after = walk.file()["order"]["money"]
        assert abs(D(after["revenue"]) - D(before["revenue"]) * D("0.75")) <= D("0.01")
        assert D(after["goods"]) == D(before["goods"]) * D("0.75")
        assert abs(D(after["payable"]) - agreed * D("0.75")) <= D("0.02")
        assert D(after["received"]) == D("0")
        assert abs(D(after["outstanding"]) - D(after["payable"])) <= D("0.01")
        assert D(walk.now()["balance_due"]) == self._owed(walk)

    def test_a_part_paid_return_leaves_only_what_was_overpaid(self, walk: Walk) -> None:
        """60% paid and half the goods sent back: nothing is owed, a tenth is theirs."""
        shipment, agreed = self._delivered(walk)
        paid = (agreed * D("0.6")).quantize(D("0.01"))
        receipt = walk.pay(amount=str(paid))
        self._send_back(walk, shipment, "2")

        now = walk.now()
        assert D(now["balance_due"]) == D("0")
        assert now["stage"] == "completed"
        kept = next(
            item
            for item in _ok(walk.client.get(f"{API}/receivables/receipts"))
            if item["id"] == receipt["id"]
        )
        spare = D(kept["unapplied"])
        assert abs(spare - agreed * D("0.1")) <= D("0.02")
        assert self._owed(walk) == -spare
        figures = walk.file()["order"]["money"]
        assert D(figures["outstanding"]) == D("0")
        assert abs(D(figures["received"]) - D(figures["payable"])) <= D("0.02")

        _ok(
            walk.client.post(
                f"{API}/receivables/receipts/{receipt['id']}/refund",
                json={"amount": str(spare), "reason": "Goods returned"},
            )
        )
        assert self._owed(walk) == D("0")

    def test_a_deposit_on_returned_goods_is_held_again(self, walk: Walk) -> None:
        shipment, agreed = self._delivered(walk, amount="5000")
        self._send_back(walk, shipment, "4")
        deposit = _ok(walk.client.get(f"{API}/receivables/deposits"))[0]
        assert D(deposit["held"]) == D("5000")
        assert agreed > D("5000")
        assert D(walk.now()["balance_due"]) == D("0")


class TestWhatIsLeftToBuy:
    """An order asks for what nobody has supplied yet: no less, and nothing twice."""

    @staticmethod
    def suggested(walk: Walk, order_id: str | None = None) -> Any:
        order_id = order_id or walk.order["id"]
        return _ok(walk.client.get(f"{API}/purchases/orders/suggest/{order_id}"))

    def test_a_line_quoted_with_no_supplier_is_still_to_buy(self, walk: Walk) -> None:
        quotation = _ok(
            walk.client.post(
                f"{API}/quotations",
                json={
                    "customer_id": walk.customer["id"],
                    "lines": [
                        {
                            "description": "Sterile swab",
                            "quantity": "10",
                            "product_id": walk.product["id"],
                            "unit_cost": "100",
                            "margin_method": "markup_on_cost",
                            "margin_rate": "0.4",
                        }
                    ],
                },
            )
        )
        _ok(walk.client.post(f"{API}/quotations/{quotation['id']}/issue", json={}))
        _ok(
            walk.client.post(
                f"{API}/orders/quotations/{quotation['id']}/acceptance",
                json={"method": "purchase_order", "reference": "LPO-8"},
            )
        )
        order = _ok(walk.client.post(f"{API}/orders/quotations/{quotation['id']}/convert", json={}))
        assert D(order["lines"][0]["quantity_to_procure"]) == D("10")
        (found,) = self.suggested(walk, order["id"])
        assert found["supplier_id"] is None
        assert found["supplier_name"] is None
        (line,) = found["lines"]
        assert line["sales_order_line_id"] == order["lines"][0]["id"]
        assert (D(line["quantity"]), D(line["unit_cost"])) == (D("10"), D("100"))

        # The buyer names the supplier, and the order is then fully bought.
        purchase = _ok(
            walk.client.post(
                f"{API}/purchases/orders",
                json={
                    "supplier_id": walk.supplier["id"],
                    "sales_order_id": order["id"],
                    "lines": found["lines"],
                },
            )
        )
        assert self.suggested(walk, order["id"]) == []  # on a draft: not offered twice
        _ok(walk.client.post(f"{API}/purchases/orders/{purchase['id']}/approve"))
        _ok(walk.client.post(f"{API}/purchases/orders/{purchase['id']}/issue"))
        assert self.suggested(walk, order["id"]) == []

    def test_goods_delivered_from_stock_are_not_bought_again(self, walk: Walk) -> None:
        line = walk.order["lines"][0]
        assert len(self.suggested(walk)) == 1
        purchase = _ok(
            walk.client.post(
                f"{API}/purchases/orders",
                json={
                    "supplier_id": walk.supplier["id"],
                    "purpose": "replenishment",
                    "lines": [
                        {
                            "description": "Patient monitor",
                            "quantity": "4",
                            "unit_cost": "1000",
                            "product_id": walk.product["id"],
                        }
                    ],
                },
            )
        )
        _ok(walk.client.post(f"{API}/purchases/orders/{purchase['id']}/approve"))
        sent = _ok(walk.client.post(f"{API}/purchases/orders/{purchase['id']}/issue"))
        _ok(
            walk.client.post(
                f"{API}/purchases/receipts",
                json={
                    "purchase_order_id": sent["id"],
                    "lines": [
                        {
                            "purchase_order_line_id": sent["lines"][0]["id"],
                            "quantity_received": "4",
                        }
                    ],
                },
            )
        )
        reserve = f"{API}/inventory/assembly/{walk.order['id']}/lines/{line['id']}/reserve"
        _ok(walk.client.post(reserve, json={"quantity": "3"}))
        # Three are held from stock, so one is left to buy.
        assert D(self.suggested(walk)[0]["lines"][0]["quantity"]) == D("1")
        _ok(walk.client.post(reserve, json={"quantity": "1"}))
        assert self.suggested(walk) == []

        walk.deliver()
        assert self.suggested(walk) == []
        order = walk.now()
        assert order["stage"] == "awaiting_payment"
        assert (order["state"], order["lines"][0]["state"]) == ("fulfilled", "fulfilled")
        assert D(order["lines"][0]["quantity_to_procure"]) == 0
        refused = walk.client.post(
            f"{API}/orders/{walk.order['id']}/cancel", json={"reason": "Mistake"}
        )
        assert refused.status_code == 409

    def test_goods_bought_for_the_order_and_delivered_are_not_bought_again(
        self, walk: Walk
    ) -> None:
        walk.buy()
        assert self.suggested(walk) == []
        walk.deliver()
        assert self.suggested(walk) == []
        assert D(walk.now()["lines"][0]["quantity_to_procure"]) == 0

    def test_a_purchase_for_stock_can_be_tied_to_the_order(self, admin_client: TestClient) -> None:
        """Bought on demand, but recorded without saying who for."""
        walk = Walk(admin_client, item_class="non_stock")
        purchase = _ok(
            walk.client.post(
                f"{API}/purchases/orders",
                json={
                    "supplier_id": walk.supplier["id"],
                    "purpose": "replenishment",
                    "lines": [
                        {
                            "description": "Patient monitor",
                            "quantity": "4",
                            "unit_cost": "1000",
                            "product_id": walk.product["id"],
                        }
                    ],
                },
            )
        )
        base = f"{API}/purchases/orders/{purchase['id']}"
        _ok(walk.client.post(f"{base}/approve"))
        sent = _ok(walk.client.post(f"{base}/issue"))
        bought = sent["lines"][0]
        _ok(
            walk.client.post(
                f"{API}/purchases/receipts",
                json={
                    "purchase_order_id": sent["id"],
                    "lines": [{"purchase_order_line_id": bought["id"], "quantity_received": "4"}],
                },
            )
        )
        assert len(self.suggested(walk)) == 1
        line = {
            "line_id": bought["id"],
            "description": bought["description"],
            "quantity": "4",
            "unit_cost": "1000",
            "product_id": walk.product["id"],
        }
        tied = _ok(
            walk.client.put(
                base,
                json={
                    "supplier_id": walk.supplier["id"],
                    "sales_order_id": walk.order["id"],
                    "warehouse_id": sent["warehouse_fk"],
                    "lines": [line],
                },
            )
        )
        assert tied["sales_order_number"] == walk.order["number"]
        assert tied["lines"][0]["sales_order_line_fk"] == walk.order["lines"][0]["id"]
        assert self.suggested(walk) == []
        assert walk.now()["stage"] == "ready_to_ship"
        walk.deliver()
        assert walk.now()["stage"] == "awaiting_payment"

        # The purchase deleted afterwards does not make delivered goods wanted again.
        plan = _ok(walk.client.get(f"{API}/purge/purchase-order/{purchase['id']}"))
        _ok(
            walk.client.post(
                f"{API}/purge/purchase-order/{purchase['id']}",
                json={"confirmation": plan["sentence"], "fingerprint": plan["fingerprint"]},
            )
        )
        now = walk.now()
        assert D(now["lines"][0]["quantity_procured"]) == 0
        assert self.suggested(walk) == []
        assert now["stage"] == "awaiting_payment"

    def test_an_item_put_back_on_a_purchase_still_counts_for_the_order(self, walk: Walk) -> None:
        draft = self.suggested(walk)[0]
        purchase = _ok(
            walk.client.post(
                f"{API}/purchases/orders",
                json={
                    "supplier_id": draft["supplier_id"],
                    "sales_order_id": walk.order["id"],
                    "lines": draft["lines"],
                },
            )
        )
        base = f"{API}/purchases/orders/{purchase['id']}"
        _ok(walk.client.post(f"{base}/approve"))
        _ok(walk.client.post(f"{base}/issue"))
        _ok(
            walk.client.put(
                base,
                json={
                    "supplier_id": draft["supplier_id"],
                    "lines": [
                        {
                            "description": "Patient monitor",
                            "quantity": "4",
                            "unit_cost": "950",
                            "product_id": walk.product["id"],
                        }
                    ],
                },
            )
        )
        assert self.suggested(walk) == []
        assert D(walk.now()["lines"][0]["quantity_procured"]) == D("4")

    def test_an_item_on_the_order_is_replaced_by_another(self, walk: Walk) -> None:
        other = _product(walk.client, "MON-2", "Bedside monitor")
        changed = _ok(
            walk.client.put(
                f"{API}/orders/{walk.order['id']}",
                json={
                    "lines": [
                        {
                            "description": "Bedside monitor",
                            "quantity": "2",
                            "unit_price": "900",
                            "product_id": other["id"],
                        }
                    ]
                },
            )
        )
        assert [line["description"] for line in changed["lines"]] == ["Bedside monitor"]
        (found,) = self.suggested(walk)
        assert (found["supplier_id"], D(found["lines"][0]["quantity"])) == (None, D("2"))


class TestCostsAndTheOrderFile:
    def _spend(self, walk: Walk) -> list[Any]:
        return _ok(  # type: ignore[no-any-return]
            walk.client.post(
                f"{API}/expenses/orders/{walk.order['id']}",
                json={
                    "costs": [
                        {
                            "payee_name": "Kwame, taxi",
                            "description": "Tema to Accra",
                            "net": "120",
                            "settlement": "on_credit",
                            "cost_kind": "transport",
                            "without_receipt": True,
                        },
                        {
                            "payee_name": "Tollbooth",
                            "description": "Motorway",
                            "net": "5",
                            "settlement": "on_credit",
                            "cost_kind": "toll",
                            "without_receipt": True,
                        },
                    ]
                },
            )
        )

    def test_costs_lower_the_profit_and_are_all_or_none(self, walk: Walk) -> None:
        walk.buy()
        before = walk.file()["order"]["money"]
        self._spend(walk)
        after = walk.file()
        assert D(after["order"]["money"]["costs"]) == D("125")
        assert D(after["order"]["money"]["profit"]) == D(before["profit"]) - D("125")
        assert [item["kind"] for item in after["costs"]] == ["transport", "toll"]

        refused = walk.client.post(
            f"{API}/expenses/orders/{walk.order['id']}",
            json={
                "costs": [
                    {
                        "payee_name": "Port",
                        "description": "Duty",
                        "net": "50",
                        "settlement": "on_credit",
                        "cost_kind": "duty",
                    },
                    {"payee_name": "Nobody", "description": "No kind", "net": "1"},
                ]
            },
        )
        assert refused.status_code == 422, refused.text
        assert D(walk.file()["order"]["money"]["costs"]) == D("125")

    def test_profitability_counts_an_order_s_costs_once(self, walk: Walk) -> None:
        walk.buy()
        walk.deliver()
        self._spend(walk)
        report = _ok(
            walk.client.get(
                f"{API}/analytics/profitability",
                params={
                    "dimension": "order",
                    "start": "2026-01-01",
                    "end": "2027-12-31",
                    "allocate": True,
                },
            )
        )
        row = report["rows"][0]
        assert D(row["order_costs"]) == D("125")
        assert D(row["after_commission"]) == (D(row["gross"]) - D(row["commission"]) - D("125"))
        assert D(report["direct_pool"]) + D(report["overhead_pool"]) == D("0")

    def test_a_certificate_stands_for_missing_receipts(self, walk: Walk) -> None:
        first, second = self._spend(walk)
        certificate = walk.print(
            "honour_certificate", "expense", first["id"], with_ids=[second["id"]]
        )
        assert certificate["number"].startswith("HC-")
        kept = _ok(walk.client.get(f"{API}/expenses", params={"sales_order_id": walk.order["id"]}))
        assert {item["certificate_id"] for item in kept} == {certificate["id"]}

    def test_the_file_holds_everything_in_order(self, walk: Walk) -> None:
        walk.buy()
        walk.deliver(payment_due_on="2027-02-28")
        self._spend(walk)
        owed = walk.now()
        receipt = walk.pay(
            amount=str(D(owed["invoice_outstanding"]) - D(owed["invoice_withholding"]))
        )
        walk.print("receipt", "customer_receipt", receipt["id"])
        kept = walk.file()
        labels = [entry["label"] for entry in kept["entries"]]
        assert set(labels) >= {
            "Quotation",
            "Accepted by the customer",
            "Order",
            "Purchase order",
            "Goods received",
            "Delivered",
            "Transport",
            "Amount due",
            "Payment received",
        }
        papers = [paper["label"] for entry in kept["entries"] for paper in entry["papers"]]
        assert any(walk.pro_forma["number"] in label for label in papers)
        assert any(label.startswith("Waybill") for label in papers)
        assert any(label.startswith("Payment receipt") for label in papers)
        money = kept["order"]["money"]
        assert D(money["goods"]) == D("4000")
        assert D(money["outstanding"]) == D("0")

        listed = _ok(walk.client.get(f"{API}/order-files", params={"search": "banhart"}))
        assert [item["number"] for item in listed["items"]] == [walk.order["number"]]
        assert listed["items"][0]["money"] == money


class TestTheTrailOfDocuments:
    def test_a_deleted_order_is_found_and_brought_back(self, walk: Walk) -> None:
        walk.buy()
        walk.deliver()
        client = walk.client
        documents = _ok(client.get(f"{API}/audit/documents"))
        numbers = {item["number"] for item in documents["items"]}
        assert walk.pro_forma["number"] in numbers

        before = walk.file()
        plan = _ok(client.get(f"{API}/purge/quotation/{walk.quotation['id']}"))
        _ok(
            client.post(
                f"{API}/purge/quotation/{walk.quotation['id']}",
                json={"confirmation": plan["sentence"]},
            )
        )
        assert client.get(f"{API}/orders/{walk.order['id']}").status_code == 404

        found = _ok(
            client.get(f"{API}/audit/documents", params={"search": walk.pro_forma["number"]})
        )["items"][0]
        assert found["status"] == "deleted"
        opened = client.get(f"{API}/audit/documents/{found['id']}/file")
        assert opened.status_code == 200
        assert opened.content.startswith(b"%PDF")

        deletion = _ok(client.get(f"{API}/audit/deleted"))
        first = (deletion["items"] if isinstance(deletion, dict) else deletion)[0]
        _ok(client.post(f"{API}/audit/deleted/{first['id']}/reinstate"))
        assert walk.file() == before


class TestTheLocation:
    PLACE = {  # noqa: RUF012
        "line_one": "14 Harbour Road",
        "city": "Accra",
        "region": "Greater Accra",
        "digital_address": "GA-114-2211",
        "country": "Ghana",
    }

    def test_it_prints_where_chosen(
        self, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import nickland.documents.service as service

        drawn: list[Any] = []
        real = service.render_pdf

        def capture(context: Any, **kwargs: Any) -> Any:
            drawn.append(context)
            return real(context, **kwargs)

        monkeypatch.setattr(service, "render_pdf", capture)
        saved = _ok(
            admin_client.put(
                f"{API}/business/location",
                json={**self.PLACE, "show": True, "hidden_on": ["quotation"]},
            )
        )
        assert saved["digital_address"] == "GA-114-2211"
        assert saved["hidden_on"] == ["quotation"]
        assert _ok(admin_client.get(f"{API}/business/location")) == saved

        walk = Walk(admin_client)
        assert drawn[-1].issuer.address_lines == (
            "14 Harbour Road",
            "Accra, Greater Accra",
            "GA-114-2211",
            "Ghana",
        )
        walk.print("quotation", "quotation", walk.quotation["id"])
        assert drawn[-1].issuer.address_lines == ()

        _ok(admin_client.put(f"{API}/business/location", json={**self.PLACE, "show": False}))
        walk.print("pro_forma", "quotation", walk.quotation["id"])
        assert drawn[-1].issuer.address_lines == ()
