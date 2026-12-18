"""Payment details on the documents a customer pays against.

The administrator keeps the business's bank accounts and mobile money wallets once,
marking which print by default. Generating a document prints the defaults unless the
operator chooses otherwise, and may add a detail for that one document.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import nickland.documents.service as document_service
from nickland.documents.render import render_html
from nickland.documents.service import _with_payment_section
from nickland.domain.documents import BankAccount, DocumentKind
from nickland.domain.templates import SectionKind, default_definition
from tests.e2e.conftest import API
from tests.e2e.test_editing_records import _party, _product, _quotation

ACCOUNTS = f"{API}/business/payment-accounts"


def _accounts(client: TestClient) -> dict[str, dict[str, Any]]:
    bank = client.post(
        ACCOUNTS,
        json={
            "kind": "bank",
            "provider": "GCB Bank",
            "branch": "Ring Road",
            "account_name": "Nickland Enterprise",
            "account_number": "1021130004455",
        },
    )
    momo = client.post(
        ACCOUNTS,
        json={
            "kind": "mobile_money",
            "provider": "MTN",
            "account_name": "Nickland Enterprise",
            "account_number": "0244 123 456",
        },
    )
    other = client.post(
        ACCOUNTS,
        json={
            "kind": "other",
            "provider": "Cheques",
            "note": "Payable to Nickland Enterprise",
            "print_by_default": False,
        },
    )
    for response in (bank, momo, other):
        assert response.status_code == 201, response.text
    return {"bank": bank.json(), "momo": momo.json(), "other": other.json()}


@pytest.fixture
def printed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The markup of every document rendered, beside the PDF that is kept."""
    pages: list[str] = []
    real = document_service.render_pdf

    def capture(context: Any, **kwargs: Any) -> Any:
        pages.append(
            render_html(
                context,
                options=kwargs.get("options"),
                definition=kwargs.get("definition"),
            )
        )
        return real(context, **kwargs)

    monkeypatch.setattr(document_service, "render_pdf", capture)
    return pages


def _issued_quotation(client: TestClient) -> str:
    customer = _party(client, "Ridge Hospital", is_customer=True)
    supplier = _party(client, "MedSource", is_supplier=True)
    product = _product(client, "INF001", "Infusion pump")
    quotation = _quotation(client, customer["id"], supplier["id"], product["id"])
    issued = client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
    assert issued.status_code == 200, issued.text
    return str(quotation["id"])


class TestPaymentAccounts:
    def test_accounts_are_kept_amended_and_removed(self, admin_client: TestClient) -> None:
        accounts = _accounts(admin_client)
        listed = admin_client.get(ACCOUNTS).json()
        assert [item["provider"] for item in listed] == ["GCB Bank", "MTN", "Cheques"]

        amended = admin_client.patch(
            f"{ACCOUNTS}/{accounts['momo']['id']}", json={"account_number": "0555 000 111"}
        )
        assert amended.status_code == 200, amended.text
        assert amended.json()["account_number"] == "0555 000 111"

        assert admin_client.delete(f"{ACCOUNTS}/{accounts['other']['id']}").status_code == 204
        assert len(admin_client.get(ACCOUNTS).json()) == 2

    def test_a_wallet_needs_its_number(self, admin_client: TestClient) -> None:
        refused = admin_client.post(ACCOUNTS, json={"kind": "mobile_money", "provider": "MTN"})
        assert refused.status_code == 422
        assert refused.json()["error"]["field"] == "account_number"


class TestOnDocuments:
    def test_a_pro_forma_prints_the_defaults(
        self, admin_client: TestClient, printed: list[str]
    ) -> None:
        _accounts(admin_client)
        quotation_id = _issued_quotation(admin_client)
        response = admin_client.post(
            f"{API}/documents/issue",
            json={"type_code": "pro_forma", "source_type": "quotation", "source_id": quotation_id},
        )
        assert response.status_code == 201, response.text
        page = printed[-1]
        assert "Payment details" in page
        assert "1021130004455" in page
        assert "0244 123 456" in page
        assert "MTN mobile money" in page
        assert "Cheques" not in page

    def test_the_operator_chooses_and_adds_for_one_document(
        self, admin_client: TestClient, printed: list[str]
    ) -> None:
        accounts = _accounts(admin_client)
        quotation_id = _issued_quotation(admin_client)
        response = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "quotation",
                "source_type": "quotation",
                "source_id": quotation_id,
                "payment_account_ids": [accounts["momo"]["id"], accounts["other"]["id"]],
                "extra_payment_details": [
                    {"label": "Vodafone Cash", "value": "0201 999 888 · Nickland"}
                ],
            },
        )
        assert response.status_code == 201, response.text
        page = printed[-1]
        assert "1021130004455" not in page
        assert "0244 123 456" in page
        assert "Payable to Nickland Enterprise" in page
        assert "Vodafone Cash" in page

    def test_choosing_none_prints_none(
        self, admin_client: TestClient, printed: list[str]
    ) -> None:
        _accounts(admin_client)
        quotation_id = _issued_quotation(admin_client)
        response = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "pro_forma",
                "source_type": "quotation",
                "source_id": quotation_id,
                "payment_account_ids": [],
            },
        )
        assert response.status_code == 201, response.text
        assert "Payment details" not in printed[-1]


def test_a_waybill_gains_a_payment_section_when_asked() -> None:
    definition = default_definition(DocumentKind.WAYBILL, priced=False)
    assert not any(section.kind is SectionKind.BANKING for section in definition.sections)
    widened = _with_payment_section(definition)
    kinds = [section.kind for section in widened.sections]
    assert SectionKind.BANKING in kinds
    assert kinds.index(SectionKind.BANKING) < kinds.index(SectionKind.SIGNATURES)
    assert BankAccount(bank="GCB", account_number="1", note="Ring Road").note == "Ring Road"
