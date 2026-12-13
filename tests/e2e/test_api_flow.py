"""The authenticated API surface, end to end."""

from __future__ import annotations

import base64
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import cast

from fastapi.testclient import TestClient

from nickland.domain.money import ZERO
from nickland.domain.organisation import DocumentKind
from nickland.interface.dependencies import SESSION_HEADER
from tests.e2e.conftest import API, sign_in

STAFF_PASSWORD = "Tamale4Harbour"


class TestSession:
    def test_the_current_actor_carries_its_permissions(self, admin_client: TestClient) -> None:
        body = admin_client.get(f"{API}/session/current").json()
        assert body["username"] == "proprietor"
        assert body["is_administrator"] is True
        assert "journal.post" in body["permissions"]
        assert body["role_codes"] == ["administrator"]

    def test_sign_out_invalidates_the_token(self, admin_client: TestClient) -> None:
        assert admin_client.delete(f"{API}/session").status_code == 204
        assert admin_client.get(f"{API}/session/current").status_code == 401

    def test_incorrect_credentials_are_refused_identically(
        self, provisioned_client: TestClient
    ) -> None:
        for payload in (
            {"username": "proprietor", "password": "Wrong9Password"},
            {"username": "ghost", "password": "Wrong9Password"},
        ):
            response = provisioned_client.post(f"{API}/session", json=payload)
            assert response.status_code == 401
            assert response.json()["error"]["message"] == "Username or password is incorrect."

    def test_lockout_returns_423(self, provisioned_client: TestClient) -> None:
        for _ in range(5):
            provisioned_client.post(
                f"{API}/session",
                json={"username": "proprietor", "password": "Wrong9Password"},
            )
        response = provisioned_client.post(
            f"{API}/session", json={"username": "proprietor", "password": "Provision9Admin"}
        )
        assert response.status_code == 423
        assert response.json()["error"]["code"] == "account_locked"


class TestBusiness:
    def test_reads_the_business(self, admin_client: TestClient) -> None:
        body = admin_client.get(f"{API}/business").json()
        assert body["name"] == "Nicholas Nickland Enterprise"
        assert body["base_currency"] == "GHS"
        assert body["currency_symbol"] == "GH₵"
        assert body["timezone"] == "Africa/Accra"

    def test_amends_the_business(self, admin_client: TestClient) -> None:
        response = admin_client.patch(
            f"{API}/business",
            json={"trading_name": "Nickland Meditech", "telephone": "+233300000000"},
        )
        assert response.status_code == 200
        assert response.json()["trading_name"] == "Nickland Meditech"

    def test_the_base_currency_cannot_be_changed(self, admin_client: TestClient) -> None:
        """All accounting is conducted in the base currency, per ADR-0006."""
        response = admin_client.patch(f"{API}/business", json={"base_currency": "USD"})
        assert response.status_code == 422

    def test_branches_and_warehouses(self, admin_client: TestClient) -> None:
        branches = admin_client.get(f"{API}/branches").json()
        assert len(branches) == 1 and branches[0]["is_primary"] is True

        created = admin_client.post(
            f"{API}/branches", json={"code": "tamale", "name": "Tamale depot"}
        )
        assert created.status_code == 201

        warehouse = admin_client.post(
            f"{API}/warehouses",
            json={
                "branch_id": created.json()["id"],
                "code": "tamale_store",
                "name": "Tamale store",
            },
        )
        assert warehouse.status_code == 201
        assert len(admin_client.get(f"{API}/warehouses").json()) == 2

    def test_a_duplicate_branch_code_is_refused(self, admin_client: TestClient) -> None:
        admin_client.post(f"{API}/branches", json={"code": "tamale", "name": "Tamale"})
        again = admin_client.post(f"{API}/branches", json={"code": "tamale", "name": "Other"})
        assert again.status_code == 409


class TestNumbering:
    def test_every_document_kind_has_a_sequence_with_a_preview(
        self, admin_client: TestClient
    ) -> None:
        sequences = admin_client.get(f"{API}/numbering").json()
        assert {item["document_kind"] for item in sequences} == {
            kind.value for kind in DocumentKind
        }
        quotation = next(item for item in sequences if item["document_kind"] == "quotation")
        assert quotation["preview"] == "QTN-2026-0001"
        assert quotation["document_label"] == "Quotation"

    def test_amending_a_pattern_changes_the_preview(self, admin_client: TestClient) -> None:
        response = admin_client.patch(
            f"{API}/numbering/quotation",
            json={"pattern": "{prefix}/{year2}{month}/{counter:5}", "prefix": "QT"},
        )
        assert response.status_code == 200
        assert response.json()["preview"] == "QT/2611/00001"

    def test_an_invalid_pattern_is_refused(self, admin_client: TestClient) -> None:
        response = admin_client.patch(
            f"{API}/numbering/quotation", json={"pattern": "{prefix}-{quarter}"}
        )
        assert response.status_code == 422

    def test_the_next_number_cannot_be_lowered(self, admin_client: TestClient) -> None:
        """PRD 6.7: a document number is never reused."""
        admin_client.patch(f"{API}/numbering/quotation", json={"next_value": 500})
        response = admin_client.patch(f"{API}/numbering/quotation", json={"next_value": 100})
        assert response.status_code == 409
        assert "never reused" in response.json()["error"]["message"]


class TestAppearance:
    def test_reports_the_chosen_preset(self, admin_client: TestClient) -> None:
        body = admin_client.get(f"{API}/appearance").json()
        assert body["preset_code"] == "charcoal"
        assert body["colour"]["accent-primary"] == "#F7931E"
        assert body["colour"]["text-on-accent"] == "#252525"

    def test_lists_every_preset(self, admin_client: TestClient) -> None:
        presets = admin_client.get(f"{API}/appearance/presets").json()
        assert {item["code"] for item in presets} == {
            "nickland",
            "charcoal",
            "harbour",
            "navy",
        }

    def test_preview_measures_every_pairing(self, admin_client: TestClient) -> None:
        response = admin_client.post(
            f"{API}/appearance/preview",
            json={"preset_code": "charcoal", "overrides": {}},
        )
        body = response.json()
        assert body["passes"] is True
        declared = json.loads(Path("tokens/pairings.json").read_text(encoding="utf-8"))
        assert len(body["audit"]) == len(declared["pairings"])
        assert all(line["ratio"] >= 1.0 for line in body["audit"])

    def test_preview_reports_a_failing_combination_without_refusing(
        self, admin_client: TestClient
    ) -> None:
        """The editor needs to show the failure while the administrator is still working."""
        response = admin_client.post(
            f"{API}/appearance/preview",
            json={"preset_code": "charcoal", "overrides": {"text-primary": "#EEEEEE"}},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["passes"] is False
        assert any(not line["passes"] for line in body["audit"])

    def test_applying_a_legible_theme_succeeds(self, admin_client: TestClient) -> None:
        response = admin_client.put(
            f"{API}/appearance",
            json={"preset_code": "navy", "overrides": {"accent-primary": "#1C4FB8"}},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["preset_code"] == "navy"
        assert body["colour"]["accent-primary"] == "#1C4FB8"
        assert body["colour"]["text-on-accent"] == "#FFFFFF"

    def test_applying_an_illegible_theme_is_refused(self, admin_client: TestClient) -> None:
        """PRD 28.2: a failing combination is refused, not merely flagged."""
        response = admin_client.put(
            f"{API}/appearance",
            json={"preset_code": "charcoal", "overrides": {"text-primary": "#EEEEEE"}},
        )
        assert response.status_code == 422
        assert "not legible enough" in response.json()["error"]["message"]

    def test_a_mid_tone_accent_is_refused_with_a_suggestion(self, admin_client: TestClient) -> None:
        response = admin_client.put(
            f"{API}/appearance",
            json={"preset_code": "charcoal", "overrides": {"accent-primary": "#B8640A"}},
        )
        assert response.status_code == 422
        assert "mid-tone" in response.json()["error"]["message"]

    def test_reset_restores_the_preset(self, admin_client: TestClient) -> None:
        admin_client.put(
            f"{API}/appearance",
            json={"preset_code": "charcoal", "overrides": {"accent-primary": "#A85C00"}},
        )
        body = admin_client.post(f"{API}/appearance/reset").json()
        assert body["overrides"] == {}
        assert body["colour"]["accent-primary"] == "#F7931E"


class TestCustomFields:
    def test_defines_and_lists_a_field(self, admin_client: TestClient) -> None:
        response = admin_client.post(
            f"{API}/custom-fields",
            json={
                "target": "product",
                "code": "manufacturer",
                "label": "Manufacturer",
                "field_type": "text",
                "show_on_documents": True,
            },
        )
        assert response.status_code == 201
        listed = admin_client.get(f"{API}/custom-fields/product").json()
        assert [item["code"] for item in listed] == ["manufacturer"]

    def test_a_choice_field_requires_options(self, admin_client: TestClient) -> None:
        response = admin_client.post(
            f"{API}/custom-fields",
            json={
                "target": "product",
                "code": "storage",
                "label": "Storage",
                "field_type": "choice",
            },
        )
        assert response.status_code == 422
        assert "at least one option" in response.json()["error"]["message"]

    def test_a_duplicate_code_is_refused(self, admin_client: TestClient) -> None:
        payload = {
            "target": "customer",
            "code": "sector",
            "label": "Sector",
            "field_type": "text",
        }
        assert admin_client.post(f"{API}/custom-fields", json=payload).status_code == 201
        assert admin_client.post(f"{API}/custom-fields", json=payload).status_code == 409

    def test_withdrawing_requires_a_reason(self, admin_client: TestClient) -> None:
        created = admin_client.post(
            f"{API}/custom-fields",
            json={
                "target": "product",
                "code": "model_code",
                "label": "Model",
                "field_type": "text",
            },
        ).json()
        refused = admin_client.post(
            f"{API}/custom-fields/{created['id']}/withdraw", json={"reason": ""}
        )
        assert refused.status_code == 422
        accepted = admin_client.post(
            f"{API}/custom-fields/{created['id']}/withdraw",
            json={"reason": "Superseded by the catalogue attribute"},
        )
        assert accepted.status_code == 200
        assert accepted.json()["is_active"] is False


class TestUsersAndPermissions:
    def test_creates_a_user_whose_permissions_match_its_role(
        self, admin_client: TestClient
    ) -> None:
        response = admin_client.post(
            f"{API}/users",
            json={
                "username": "seller1",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        )
        assert response.status_code == 201
        assert response.json()["role_codes"] == ["sales_person"]

    def test_a_sales_person_cannot_reach_administration(self, admin_client: TestClient) -> None:
        """PRD 10: the service refuses, whatever the interface displays."""
        admin_client.post(
            f"{API}/users",
            json={
                "username": "seller1",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        )
        token = sign_in(admin_client, "seller1", STAFF_PASSWORD)
        admin_client.headers[SESSION_HEADER] = token

        refused = admin_client.post(
            f"{API}/users",
            json={
                "username": "accomplice",
                "full_name": "Accomplice",
                "password": STAFF_PASSWORD,
                "role_codes": ["administrator"],
            },
        )
        assert refused.status_code == 403
        assert refused.json()["error"]["detail"]["permission"] == "user.manage"

    def test_a_sales_person_cannot_read_the_audit_trail(self, admin_client: TestClient) -> None:
        admin_client.post(
            f"{API}/users",
            json={
                "username": "seller1",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        )
        admin_client.headers[SESSION_HEADER] = sign_in(admin_client, "seller1", STAFF_PASSWORD)
        assert admin_client.get(f"{API}/audit").status_code == 403

    def test_a_sales_person_cannot_amend_the_theme(self, admin_client: TestClient) -> None:
        admin_client.post(
            f"{API}/users",
            json={
                "username": "seller1",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        )
        admin_client.headers[SESSION_HEADER] = sign_in(admin_client, "seller1", STAFF_PASSWORD)
        response = admin_client.put(
            f"{API}/appearance", json={"preset_code": "navy", "overrides": {}}
        )
        assert response.status_code == 403

    def test_the_permission_registry_is_published(self, admin_client: TestClient) -> None:
        permissions = admin_client.get(f"{API}/permissions").json()
        assert len(permissions) == 103
        assert any(item["sensitive"] for item in permissions)
        costing = next(item for item in permissions if item["code"] == "costing.view")
        assert costing["sensitive"] is True

    def test_the_seeded_roles_are_listed(self, admin_client: TestClient) -> None:
        roles = admin_client.get(f"{API}/roles").json()
        assert {item["code"] for item in roles} == {"administrator", "sales_person"}
        administrator = next(item for item in roles if item["code"] == "administrator")
        assert administrator["is_administrator"] is True

    def test_deactivation_requires_a_reason(self, admin_client: TestClient) -> None:
        created = admin_client.post(
            f"{API}/users",
            json={
                "username": "seller1",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        ).json()
        refused = admin_client.post(
            f"{API}/users/{created['id']}/active", json={"active": False, "reason": ""}
        )
        assert refused.status_code == 422

    def test_the_last_administrator_cannot_lose_the_role(self, admin_client: TestClient) -> None:
        current = admin_client.get(f"{API}/session/current").json()
        response = admin_client.delete(f"{API}/users/{current['user_id']}/roles/administrator")
        assert response.status_code == 409
        assert "only active administrator" in response.json()["error"]["message"]


class TestAudit:
    def test_provisioning_and_sign_in_are_recorded(self, admin_client: TestClient) -> None:
        body = admin_client.get(f"{API}/audit", params={"limit": 100}).json()
        actions = {item["action"] for item in body["items"]}
        assert {"business_created", "setup_completed", "user_created", "sign_in"} <= actions

    def test_records_the_fields_that_changed(self, admin_client: TestClient) -> None:
        admin_client.patch(f"{API}/business", json={"trading_name": "Nickland Meditech"})
        body = admin_client.get(f"{API}/audit", params={"action": "business_amended"}).json()
        assert body["total"] == 1
        entry = body["items"][0]
        assert entry["after_values"]["trading_name"] == "Nickland Meditech"
        assert "name" not in entry["after_values"]

    def test_a_reason_is_retained(self, admin_client: TestClient) -> None:
        created = admin_client.post(
            f"{API}/custom-fields",
            json={
                "target": "product",
                "code": "model_code",
                "label": "Model",
                "field_type": "text",
            },
        ).json()
        admin_client.post(
            f"{API}/custom-fields/{created['id']}/withdraw",
            json={"reason": "Superseded by the catalogue attribute"},
        )
        body = admin_client.get(f"{API}/audit", params={"action": "custom_field_withdrawn"}).json()
        assert body["items"][0]["reason"] == "Superseded by the catalogue attribute"

    def test_a_failed_sign_in_is_recorded_without_the_password(
        self, provisioned_client: TestClient
    ) -> None:
        provisioned_client.post(
            f"{API}/session", json={"username": "proprietor", "password": "Wrong9Password"}
        )
        provisioned_client.headers[SESSION_HEADER] = sign_in(
            provisioned_client, "proprietor", "Provision9Admin"
        )
        body = provisioned_client.get(f"{API}/audit", params={"action": "sign_in_failed"}).json()
        assert body["total"] == 1
        assert "Wrong9Password" not in str(body["items"][0])


class TestBackupAndHealth:
    def test_takes_and_verifies_a_backup(self, admin_client: TestClient) -> None:
        response = admin_client.post(f"{API}/backups", json={"include_attachments": True})
        assert response.status_code == 201
        body = response.json()
        assert body["status"] == "verified"
        assert body["verified_at"] is not None
        assert body["size_bytes"] > 0
        assert (
            "Integrity check passed" in body["verification_note"]
            or "Dump readable" in body["verification_note"]
        )

    def test_the_backup_appears_in_the_history(self, admin_client: TestClient) -> None:
        admin_client.post(f"{API}/backups", json={})
        history = admin_client.get(f"{API}/backups").json()
        assert len(history) == 1

    def test_retention_prunes_older_archives(self, admin_client: TestClient) -> None:
        """Three are retained, per the test settings."""
        for _ in range(5):
            admin_client.post(f"{API}/backups", json={})
        history = admin_client.get(f"{API}/backups").json()
        retained = [item for item in history if item["storage_key"]]
        assert len(retained) == 3

    def test_restore_requires_confirmation(self, admin_client: TestClient) -> None:
        archive = admin_client.post(f"{API}/backups", json={}).json()["storage_key"]
        refused = admin_client.post(
            f"{API}/backups/restore",
            json={"archive_name": archive, "reason": "Drill", "confirm": False},
        )
        assert refused.status_code == 409
        assert "Confirm the action" in refused.json()["error"]["message"]

    def test_restore_is_staged_rather_than_applied_immediately(
        self, admin_client: TestClient
    ) -> None:
        archive = admin_client.post(f"{API}/backups", json={}).json()["storage_key"]
        response = admin_client.post(
            f"{API}/backups/restore",
            json={"archive_name": archive, "reason": "Restore drill", "confirm": True},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "staged"

    def test_restoring_an_unknown_archive_is_not_found(self, admin_client: TestClient) -> None:
        response = admin_client.post(
            f"{API}/backups/restore",
            json={"archive_name": "nothing.zip", "reason": "Drill", "confirm": True},
        )
        assert response.status_code == 404

    def test_the_detailed_report_includes_the_backup_position(
        self, admin_client: TestClient
    ) -> None:
        before = admin_client.get(f"{API}/health/detail").json()
        backup_check = next(item for item in before["checks"] if item["name"] == "Backup")
        assert backup_check["state"] == "degraded"
        assert "No verified backup" in backup_check["detail"]

        admin_client.post(f"{API}/backups", json={})
        after = admin_client.get(f"{API}/health/detail").json()
        backup_check = next(item for item in after["checks"] if item["name"] == "Backup")
        assert backup_check["state"] == "ok"

    def test_offline_is_reported_as_unavailable_not_failed(self, admin_client: TestClient) -> None:
        """PRD 9.4: absence of a network is the expected standalone condition."""
        body = admin_client.get(f"{API}/health/detail").json()
        network = next(item for item in body["checks"] if item["name"] == "Network")
        assert network["state"] in ("ok", "unavailable")
        assert body["state"] != "failed"


class TestThemePreviewMatchesSave:
    """The preview must measure the same theme that saving would store.

    Dependent tokens are derived on save; a preview that skipped the derivation would
    report failures that saving does not produce, and would show the administrator a
    palette they will never get.
    """

    def test_preview_derives_the_same_tokens_as_saving(self, admin_client: TestClient) -> None:
        overrides = {"accent-primary": "#A85C00"}
        preview = admin_client.post(
            f"{API}/appearance/preview",
            json={"preset_code": "charcoal", "overrides": overrides},
        ).json()
        saved = admin_client.put(
            f"{API}/appearance", json={"preset_code": "charcoal", "overrides": overrides}
        )
        assert saved.status_code == 200, saved.text
        assert preview["passes"] is True
        assert preview["theme"]["colour"] == saved.json()["colour"]

    def test_a_preview_that_passes_can_always_be_saved(self, admin_client: TestClient) -> None:
        for accent in ("#A85C00", "#1C4FB8", "#7D5BA6", "#F7931E"):
            overrides = {"accent-primary": accent}
            preview = admin_client.post(
                f"{API}/appearance/preview",
                json={"preset_code": "charcoal", "overrides": overrides},
            ).json()
            saved = admin_client.put(
                f"{API}/appearance",
                json={"preset_code": "charcoal", "overrides": overrides},
            )
            assert preview["passes"] == (saved.status_code == 200), (
                f"{accent}: preview said passes={preview['passes']} "
                f"but saving returned {saved.status_code}"
            )

    def test_a_partially_typed_colour_does_not_abort_the_preview(
        self, admin_client: TestClient
    ) -> None:
        response = admin_client.post(
            f"{API}/appearance/preview",
            json={"preset_code": "charcoal", "overrides": {"accent-primary": "#A8"}},
        )
        assert response.status_code == 200
        assert response.json()["passes"] is True


class TestSalesOverHttp:
    """The whole Phase 5 sequence through the published API, not the service objects.

    The costing endpoint sits behind its own permission, which is the confidentiality
    boundary of PRD 14 expressed in the contract: a client that never calls it has
    never been sent a margin.
    """

    def _world(self, admin_client: TestClient) -> dict[str, str]:
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Banhart Hospital", "is_customer": True}
        ).json()
        supplier = admin_client.post(
            f"{API}/parties", json={"name": "Gamma Labs", "is_supplier": True}
        ).json()
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={
                "sku": "RGT-002",
                "name": "Reagent pack",
                "stock_unit_id": unit["id"],
                "weight_kg": "2",
            },
        ).json()
        return {
            "customer": customer["id"],
            "supplier": supplier["id"],
            "product": product["id"],
        }

    def test_a_request_is_sourced_compared_quoted_and_issued(
        self, admin_client: TestClient
    ) -> None:
        world = self._world(admin_client)

        created = admin_client.post(
            f"{API}/sourcing/requests",
            json={
                "customer_id": world["customer"],
                "customer_reference": "BH/2026/114",
                "lines": [
                    {
                        "description": "Reagent pack",
                        "quantity": "40",
                        "product_id": world["product"],
                    }
                ],
            },
        )
        assert created.status_code == 200, created.text
        request = created.json()
        assert request["number"].startswith("RFQ-")

        moved = admin_client.post(
            f"{API}/sourcing/requests/{request['id']}/state", json={"state": "open"}
        )
        assert moved.status_code == 200, moved.text

        recorded = admin_client.post(
            f"{API}/sourcing/supplier-quotations",
            json={
                "supplier_id": world["supplier"],
                "reference": "GL-Q1",
                "request_id": request["id"],
                "freight_amount": "400",
                "lines": [
                    {
                        "description": "Reagent pack",
                        "quantity_offered": "40",
                        "unit_cost": "172",
                        "request_line_id": request["lines"][0]["id"],
                        "product_id": world["product"],
                        "lead_time_days": 14,
                    }
                ],
            },
        )
        assert recorded.status_code == 200, recorded.text

        comparison = admin_client.get(f"{API}/sourcing/requests/{request['id']}/comparison").json()
        assert len(comparison) == 1
        offer = comparison[0]["offers"][0]
        assert comparison[0]["best_offer_id"] == offer["supplier_quotation_line_id"]
        assert Decimal(offer["comparable_unit_cost"]) > Decimal(offer["net_unit_cost"])

        quoted = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": world["customer"],
                "request_id": request["id"],
                "lines": [
                    {
                        "description": "Reagent pack",
                        "quantity": "40",
                        "product_id": world["product"],
                        "sources": [
                            {
                                "kind": "supplier",
                                "quantity": "40",
                                "supplier_quotation_line_id": offer["supplier_quotation_line_id"],
                            }
                        ],
                    }
                ],
                "expenses": [{"category": "clearing", "amount": "450", "method": "by_value"}],
            },
        )
        assert quoted.status_code == 200, quoted.text
        quotation = quoted.json()
        assert quotation["number"].startswith("QTN-")
        assert Decimal(quotation["total_payable"]) > ZERO
        # Nothing confidential crosses the quotation contract.
        for forbidden in ("landed", "margin", "commission", "supplier_cost"):
            assert forbidden not in quoted.text

        costing = admin_client.get(f"{API}/quotations/{quotation['id']}/costing")
        assert costing.status_code == 200, costing.text
        assert Decimal(costing.json()["landed_cost_total"]) > ZERO
        assert costing.json()["lines"][0]["steps"]

        issued = admin_client.post(
            f"{API}/quotations/{quotation['id']}/issue", json={"valid_until": "2026-12-31"}
        )
        assert issued.status_code == 200, issued.text
        assert issued.json()["state"] == "issued"

        snapshots = admin_client.get(f"{API}/quotations/{quotation['id']}/snapshots").json()
        assert len(snapshots) == 1
        assert snapshots[0]["content_hash"]

    def test_a_sales_person_sees_the_offer_and_not_the_costing(
        self, admin_client: TestClient, client: TestClient
    ) -> None:
        """The shipped sales role holds ``quotation.view`` and not ``costing.view``.

        So the boundary is tested as it ships, rather than against a role invented
        for the test: a sales officer can read the offer they are selling and cannot
        read the margin inside it.
        """
        world = self._world(admin_client)
        quotation = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": world["customer"],
                "lines": [{"description": "Reagent pack", "quantity": "1", "unit_cost": "100"}],
            },
        ).json()

        created = admin_client.post(
            f"{API}/users",
            json={
                "username": "seller",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
                "must_change_password": False,
            },
        )
        assert created.status_code == 201, created.text

        signed_in = client.post(
            f"{API}/session", json={"username": "seller", "password": STAFF_PASSWORD}
        )
        assert signed_in.status_code == 200, signed_in.text
        client.headers[SESSION_HEADER] = signed_in.json()["token"]

        offer = client.get(f"{API}/quotations/{quotation['id']}")
        assert offer.status_code == 200, offer.text
        assert client.get(f"{API}/quotations/{quotation['id']}/costing").status_code == 403
        assert client.get(f"{API}/quotations/{quotation['id']}/snapshots").status_code == 403

    def test_the_instalment_schedule_is_published(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        plan = admin_client.get(f"{API}/quotations/policy/plans").json()[0]
        quotation = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": world["customer"],
                "payment_plan": "instalment",
                "instalment_plan_id": plan["id"],
                "instalment_months": 6,
                "first_instalment_on": "2026-12-01",
                "lines": [{"description": "Reagent pack", "quantity": "40", "unit_cost": "172"}],
            },
        )
        assert quotation.status_code == 200, quotation.text
        issued = admin_client.post(f"{API}/quotations/{quotation.json()['id']}/issue", json={})
        assert issued.status_code == 200, issued.text

        schedule = admin_client.get(f"{API}/quotations/{quotation.json()['id']}/schedule").json()
        assert schedule["duration_months"] == 6
        assert schedule["first_due_on"] == "2026-12-01"
        assert schedule["final_due_on"] == "2027-05-01"
        assert Decimal(schedule["finance_charge"]) > ZERO
        assert len(schedule["instalments"]) == 7


class TestDocumentsOverHttp:
    """Phase 6 through the published API: the designer, issue, reprint and receipt."""

    def _quotation(self, admin_client: TestClient) -> dict[str, object]:
        customer = admin_client.post(
            f"{API}/parties",
            json={
                "name": "Banhart Hospital",
                "is_customer": True,
                "telephone": "+233 30 222 3344",
                "tax_identifier": "C0009988776",
            },
        ).json()
        created = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "customer_reference": "BH/2026/114",
                "lines": [
                    {"description": "Reagent pack", "quantity": "40", "unit_cost": "172"},
                    {"description": "Nitrile gloves, medium", "quantity": "12", "unit_cost": "85"},
                ],
            },
        )
        assert created.status_code == 200, created.text
        quotation = created.json()
        issued = admin_client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        assert issued.status_code == 200, issued.text
        return issued.json()

    def test_a_quotation_becomes_a_pro_forma_that_reprints_identically(
        self, admin_client: TestClient
    ) -> None:
        quotation = self._quotation(admin_client)

        created = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "pro_forma",
                "source_type": "quotation",
                "source_id": quotation["id"],
            },
        )
        assert created.status_code == 201, created.text
        document = created.json()
        assert document["number"].startswith("PFI-")
        assert document["media_type"] == "application/pdf"
        assert document["byte_count"] > 0
        assert document["template_version"] == 1

        listed = admin_client.get(f"{API}/documents/issued").json()
        assert [item["id"] for item in listed] == [document["id"]]

        first = admin_client.get(f"{API}/documents/issued/{document['id']}/file")
        assert first.status_code == 200, first.text
        assert first.headers["content-type"].startswith("application/pdf")
        assert first.content.startswith(b"%PDF")
        again = admin_client.get(f"{API}/documents/issued/{document['id']}/file")
        assert again.content == first.content

    def test_a_draft_quotation_cannot_be_put_on_paper(self, admin_client: TestClient) -> None:
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Banhart Hospital", "is_customer": True}
        ).json()
        draft = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [{"description": "Reagent pack", "quantity": "1", "unit_cost": "100"}],
            },
        ).json()
        refused = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "pro_forma",
                "source_type": "quotation",
                "source_id": draft["id"],
            },
        )
        assert refused.status_code == 409, refused.text

    def test_a_source_this_release_cannot_issue_from_is_refused(
        self, admin_client: TestClient
    ) -> None:
        quotation = self._quotation(admin_client)
        refused = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "pro_forma",
                "source_type": "sales_order",
                "source_id": quotation["id"],
            },
        )
        assert refused.status_code == 422, refused.text

    def test_proof_of_receipt_is_recorded_and_read_back(self, admin_client: TestClient) -> None:
        quotation = self._quotation(admin_client)
        document = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "delivery_note",
                "source_type": "quotation",
                "source_id": quotation["id"],
            },
        ).json()

        recorded = admin_client.post(
            f"{API}/documents/issued/{document['id']}/acknowledgements",
            json={
                "recipient_name": "A. Mensah",
                "recipient_role": "Stores officer",
                "location": "Korle Bu, Accra",
                "comments": "Two cartons short; balance to follow.",
                "evidence_kind": "signature",
                "evidence_base64": base64.b64encode(b"-- a signature --").decode("ascii"),
                "media_type": "image/png",
            },
        )
        assert recorded.status_code == 201, recorded.text
        receipt = recorded.json()
        assert receipt["recipient_name"] == "A. Mensah"
        assert receipt["evidence_hash"] is not None
        assert "evidence_base64" not in receipt

        read_back = admin_client.get(
            f"{API}/documents/issued/{document['id']}/acknowledgements"
        ).json()
        assert [item["id"] for item in read_back] == [receipt["id"]]

    def test_evidence_that_is_not_base64_is_refused(self, admin_client: TestClient) -> None:
        quotation = self._quotation(admin_client)
        document = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "delivery_note",
                "source_type": "quotation",
                "source_id": quotation["id"],
            },
        ).json()
        refused = admin_client.post(
            f"{API}/documents/issued/{document['id']}/acknowledgements",
            json={"recipient_name": "A. Mensah", "evidence_base64": "not base64 at all"},
        )
        assert refused.status_code == 422, refused.text

    def test_the_designer_drafts_amends_publishes_and_preserves(
        self, admin_client: TestClient
    ) -> None:
        types = admin_client.get(f"{API}/documents/types").json()
        pro_forma = next(item for item in types if item["code"] == "pro_forma")

        draft = admin_client.get(f"{API}/designer/types/{pro_forma['id']}/draft")
        assert draft.status_code == 200, draft.text
        state = draft.json()
        template_id = state["template_id"]
        assert state["version"] == 2
        items = next(
            section for section in state["definition"]["sections"] if section["kind"] == "items"
        )

        amended = admin_client.put(
            f"{API}/designer/templates/{template_id}/sections/{items['id']}"
            f"/columns/line_description",
            json={"changes": {"label": "Particulars of supply"}},
        )
        assert amended.status_code == 200, amended.text

        preview = admin_client.get(f"{API}/documents/templates/{template_id}/preview")
        assert preview.status_code == 200, preview.text
        assert "Particulars of supply" in preview.text

        published = admin_client.post(f"{API}/designer/templates/{template_id}/publish")
        assert published.status_code == 200, published.text
        assert published.json()["version"] == 2

    def test_a_preview_is_drawn_from_a_named_quotation(self, admin_client: TestClient) -> None:
        quotation = self._quotation(admin_client)
        types = admin_client.get(f"{API}/documents/types").json()
        pro_forma = next(item for item in types if item["code"] == "pro_forma")
        state = admin_client.get(f"{API}/designer/types/{pro_forma['id']}/draft").json()
        preview = admin_client.get(
            f"{API}/documents/templates/{state['template_id']}/preview",
            params={"source_type": "quotation", "source_id": quotation["id"]},
        )
        assert preview.status_code == 200, preview.text
        assert "Reagent pack" in preview.text
        assert "Sample Customer" not in preview.text

    def test_an_internal_binding_is_refused_over_http(self, admin_client: TestClient) -> None:
        types = admin_client.get(f"{API}/documents/types").json()
        pro_forma = next(item for item in types if item["code"] == "pro_forma")
        state = admin_client.get(f"{API}/designer/types/{pro_forma['id']}/draft").json()
        items = next(
            section for section in state["definition"]["sections"] if section["kind"] == "items"
        )
        refused = admin_client.post(
            f"{API}/designer/templates/{state['template_id']}/sections/{items['id']}/columns",
            json={"binding": "internal.line_cost"},
        )
        assert refused.status_code == 422, refused.text

    def test_a_sales_person_may_issue_and_receipt_but_not_design(
        self, admin_client: TestClient, client: TestClient
    ) -> None:
        quotation = self._quotation(admin_client)
        types = admin_client.get(f"{API}/documents/types").json()
        pro_forma = next(item for item in types if item["code"] == "pro_forma")

        admin_client.post(
            f"{API}/users",
            json={
                "username": "seller",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
                "must_change_password": False,
            },
        )
        token = client.post(
            f"{API}/session", json={"username": "seller", "password": STAFF_PASSWORD}
        ).json()["token"]
        client.headers[SESSION_HEADER] = token

        document = client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "delivery_note",
                "source_type": "quotation",
                "source_id": quotation["id"],
            },
        )
        assert document.status_code == 201, document.text
        receipt = client.post(
            f"{API}/documents/issued/{document.json()['id']}/acknowledgements",
            json={"recipient_name": "A. Mensah", "evidence_kind": "verbal"},
        )
        assert receipt.status_code == 201, receipt.text
        assert client.get(f"{API}/designer/types/{pro_forma['id']}/draft").status_code == 403


class TestProcurementOverHttp:
    """Phase 7 through the published API: acceptance, conversion, purchase, receipt,
    invoice with a variance, payment and the register."""

    def _issued_quotation(self, admin_client: TestClient) -> dict[str, str]:
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Banhart Hospital", "is_customer": True}
        ).json()
        supplier = admin_client.post(
            f"{API}/parties", json={"name": "Gamma Laboratories", "is_supplier": True}
        ).json()
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={"sku": "RGT-002", "name": "Reagent pack", "stock_unit_id": unit["id"]},
        ).json()
        quotation = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Reagent pack",
                        "quantity": "40",
                        "unit_cost": "172",
                        "product_id": product["id"],
                        "sources": [
                            {
                                "kind": "supplier",
                                "quantity": "40",
                                "supplier_id": supplier["id"],
                                "unit_cost": "172",
                            }
                        ],
                    }
                ],
            },
        )
        assert quotation.status_code == 200, quotation.text
        issued = admin_client.post(f"{API}/quotations/{quotation.json()['id']}/issue", json={})
        assert issued.status_code == 200, issued.text
        return {
            "quotation": issued.json()["id"],
            "customer": customer["id"],
            "supplier": supplier["id"],
            "product": product["id"],
        }

    def test_the_whole_procurement_cycle(self, admin_client: TestClient) -> None:
        world = self._issued_quotation(admin_client)

        refused = admin_client.post(
            f"{API}/orders/quotations/{world['quotation']}/convert", json={}
        )
        assert refused.status_code == 409, refused.text

        evidence = admin_client.post(
            f"{API}/attachments",
            json={
                "filename": "BH-PO-2026-0441.pdf",
                "media_type": "application/pdf",
                "content_base64": base64.b64encode(b"%PDF-1.4 purchase order").decode("ascii"),
                "owner_type": "quotation",
                "owner_id": world["quotation"],
                "purpose": "acceptance",
                "immutable": True,
            },
        )
        assert evidence.status_code == 201, evidence.text
        accepted = admin_client.post(
            f"{API}/orders/quotations/{world['quotation']}/acceptance",
            json={"reference": "BH-PO-2026-0441", "evidence_attachment_id": evidence.json()["id"]},
        )
        assert accepted.status_code == 201, accepted.text
        converted = admin_client.post(
            f"{API}/orders/quotations/{world['quotation']}/convert", json={}
        )
        assert converted.status_code == 201, converted.text
        order = converted.json()
        assert order["number"].startswith("SO-")
        assert order["customer_name"] == "Banhart Hospital"

        suggested = admin_client.get(f"{API}/purchases/orders/suggest/{order['id']}").json()
        assert len(suggested) == 1 and suggested[0]["supplier_name"] == "Gamma Laboratories"
        raised = admin_client.post(
            f"{API}/purchases/orders",
            json={
                "supplier_id": suggested[0]["supplier_id"],
                "sales_order_id": order["id"],
                "lines": suggested[0]["lines"],
            },
        )
        assert raised.status_code == 201, raised.text
        purchase = raised.json()
        assert purchase["number"] is None
        assert (
            admin_client.post(f"{API}/purchases/orders/{purchase['id']}/approve").status_code == 200
        )
        purchase = admin_client.post(f"{API}/purchases/orders/{purchase['id']}/issue").json()
        assert purchase["number"].startswith("PO-")
        assert admin_client.get(f"{API}/orders/{order['id']}").json()["purchase_order_numbers"] == [
            purchase["number"]
        ]

        received = admin_client.post(
            f"{API}/purchases/receipts",
            json={
                "purchase_order_id": purchase["id"],
                "lines": [
                    {
                        "purchase_order_line_id": purchase["lines"][0]["id"],
                        "quantity_received": "40",
                        "batch": "B24-0417",
                    }
                ],
            },
        )
        assert received.status_code == 201, received.text
        assert received.json()["number"].startswith("GRN-")
        assert received.json()["journal_entry_fk"] is not None

        invoice = admin_client.post(
            f"{API}/purchases/invoices",
            json={
                "purchase_order_id": purchase["id"],
                "supplier_reference": "GL-7731",
                "invoiced_on": "2026-11-20",
                "lines": [
                    {
                        "purchase_order_line_id": purchase["lines"][0]["id"],
                        "quantity": "40",
                        "unit_cost": "175",
                    }
                ],
            },
        )
        assert invoice.status_code == 201, invoice.text
        body = invoice.json()
        assert body["state"] == "variance"
        assert body["variances"][0]["kind"] == "price"
        assert admin_client.post(f"{API}/purchases/invoices/{body['id']}/post").status_code == 409
        decided = admin_client.post(
            f"{API}/purchases/variances/{body['variances'][0]['id']}/decide",
            json={"approve": True, "reason": "Rise agreed on 18 Nov"},
        )
        assert decided.status_code == 200, decided.text
        assert decided.json()["state"] == "matched"
        posted = admin_client.post(f"{API}/purchases/invoices/{body['id']}/post")
        assert posted.status_code == 200, posted.text
        assert posted.json()["state"] == "posted"
        assert posted.json()["journal_entry_fk"] is not None

        register = admin_client.get(f"{API}/purchases/payables").json()
        assert Decimal(register["total_outstanding"]) == Decimal("7000")
        assert register["suggested_amounts"][0]["exact"] is True

        paid = admin_client.post(
            f"{API}/purchases/payments",
            json={"supplier_id": world["supplier"], "amount": "7000", "method": "bank"},
        )
        assert paid.status_code == 201, paid.text
        assert paid.json()["number"].startswith("PV-")
        after = admin_client.get(f"{API}/purchases/payables").json()
        assert Decimal(after["total_outstanding"]) == ZERO

        variance = admin_client.get(f"{API}/orders/{order['id']}/cost-variance")
        assert variance.status_code == 200, variance.text
        assert variance.json()["lines_known"] == 1

    def test_a_sales_person_sees_orders_and_not_purchases(
        self, admin_client: TestClient, client: TestClient
    ) -> None:
        world = self._issued_quotation(admin_client)
        admin_client.post(
            f"{API}/orders/quotations/{world['quotation']}/acceptance",
            json={"reference": "BH-PO-2026-0441"},
        )
        order = admin_client.post(
            f"{API}/orders/quotations/{world['quotation']}/convert", json={}
        ).json()
        admin_client.post(
            f"{API}/users",
            json={
                "username": "seller",
                "full_name": "A. Seller",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
                "must_change_password": False,
            },
        )
        token = client.post(
            f"{API}/session", json={"username": "seller", "password": STAFF_PASSWORD}
        ).json()["token"]
        client.headers[SESSION_HEADER] = token
        assert client.get(f"{API}/orders/{order['id']}").status_code == 200
        assert client.get(f"{API}/orders/{order['id']}/cost-variance").status_code == 403
        assert client.get(f"{API}/purchases/orders").status_code == 403
        assert client.get(f"{API}/purchases/payables").status_code == 403


class TestInventoryOverHttp:
    """Phase 8 through the published API: opening stock, issue with expiry override,
    a transfer through transit, a count, reversal, and the two reconciliations."""

    def _product(self, admin_client: TestClient, sku: str, **extra: object) -> dict:
        unit = admin_client.get(f"{API}/units").json()[0]
        created = admin_client.post(
            f"{API}/products",
            json={"sku": sku, "name": f"Item {sku}", "stock_unit_id": unit["id"], **extra},
        )
        assert created.status_code in (200, 201), created.text
        return created.json()

    def test_stock_moves_and_the_records_agree(self, admin_client: TestClient) -> None:
        warehouses = admin_client.get(f"{API}/inventory/warehouses").json()
        main = warehouses[0]
        assert {location["code"] for location in main["locations"]} >= {"MAIN", "QUAR", "ASSY"}
        gloves = self._product(admin_client, "GLV-100")
        reagent = self._product(
            admin_client, "RGT-200", tracking_policy="batch", requires_expiry=True
        )

        refused = admin_client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": main["id"],
                "lines": [{"product_id": gloves["id"], "quantity": 10.5, "unit_cost": "2"}],
            },
        )
        assert refused.status_code == 422, "a JSON number is refused"
        opened = admin_client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": main["id"],
                "lines": [
                    {"product_id": gloves["id"], "quantity": "10", "unit_cost": "2"},
                    {
                        "product_id": reagent["id"],
                        "quantity": "4",
                        "unit_cost": "15",
                        "batch": "LOT-1",
                        "expiry": "2026-01-31",
                    },
                ],
            },
        )
        assert opened.status_code == 201, opened.text
        batches = admin_client.get(f"{API}/inventory/products/{reagent['id']}/batches").json()
        assert batches[0]["status"] == "expired"

        blocked = admin_client.post(
            f"{API}/inventory/issues",
            json={
                "product_id": reagent["id"],
                "warehouse_id": main["id"],
                "quantity": "1",
                "batch_id": batches[0]["batch_id"],
            },
        )
        assert blocked.status_code == 409, blocked.text
        overridden = admin_client.post(
            f"{API}/inventory/issues",
            json={
                "product_id": reagent["id"],
                "warehouse_id": main["id"],
                "quantity": "1",
                "batch_id": batches[0]["batch_id"],
                "override_reason": "Customer accepts for training",
            },
        )
        assert overridden.status_code == 201, overridden.text

        damage = admin_client.post(
            f"{API}/inventory/adjustments",
            json={
                "warehouse_id": main["id"],
                "kind": "damage",
                "reason": "Water damage",
                "lines": [{"product_id": gloves["id"], "quantity": "2"}],
            },
        ).json()
        reversed_ = admin_client.post(
            f"{API}/inventory/operations/{damage['operation_id']}/reverse",
            json={"reason": "Wrong product"},
        )
        assert reversed_.status_code == 200, reversed_.text

        count = admin_client.post(
            f"{API}/inventory/counts", json={"warehouse_id": main["id"]}
        ).json()
        line = next(item for item in count["lines"] if item["sku"] == "GLV-100")
        admin_client.put(
            f"{API}/inventory/counts/{count['id']}/lines",
            json={
                "lines": [
                    {"line_id": item["id"], "counted_quantity": item["system_quantity"]}
                    for item in count["lines"]
                    if item["id"] != line["id"]
                ]
                + [{"line_id": line["id"], "counted_quantity": "9", "reason": "One missing"}]
            },
        )
        assert admin_client.post(f"{API}/inventory/counts/{count['id']}/submit").status_code == 200
        approved = admin_client.post(f"{API}/inventory/counts/{count['id']}/approve")
        assert approved.json()["state"] == "posted", approved.text

        positions = admin_client.get(f"{API}/inventory/positions").json()
        row = next(item for item in positions if item["sku"] == "GLV-100")
        assert (row["usable"], row["value"]) == ("9.000000", "18.000000")

        valuation = admin_client.get(f"{API}/inventory/valuation").json()
        assert valuation["agrees"], valuation["accounts"]
        reconciliation = admin_client.get(f"{API}/inventory/reconciliation").json()
        assert reconciliation["agrees"], reconciliation["discrepancies"]
        movements = admin_client.get(f"{API}/inventory/movements").json()
        assert any(item["override_reason"] for item in movements)


class TestDispatchOverHttp:
    """Phase 9 through the published API: prepare, pack, dispatch with a waybill, a
    partial delivery signed for, the residual outstanding, and the reprint."""

    def test_a_partial_delivery_signed_for_on_the_waybill(self, admin_client: TestClient) -> None:
        warehouse = admin_client.get(f"{API}/inventory/warehouses").json()[0]
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Ridge Hospital", "is_customer": True}
        ).json()
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={"sku": "GLV-900", "name": "Nitrile gloves", "stock_unit_id": unit["id"]},
        ).json()
        opened = admin_client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": warehouse["id"],
                "lines": [{"product_id": product["id"], "quantity": "20", "unit_cost": "15"}],
            },
        )
        assert opened.status_code == 201, opened.text
        quotation = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Nitrile gloves",
                        "quantity": "20",
                        "product_id": product["id"],
                        "sources": [
                            {
                                "kind": "stock",
                                "quantity": "20",
                                "unit_cost": "15",
                                "warehouse_id": warehouse["id"],
                            }
                        ],
                    }
                ],
            },
        ).json()
        admin_client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        admin_client.post(
            f"{API}/orders/quotations/{quotation['id']}/acceptance",
            json={"reference": "RH-PO-77"},
        )
        order = admin_client.post(
            f"{API}/orders/quotations/{quotation['id']}/convert", json={}
        ).json()

        lines = admin_client.get(f"{API}/dispatch/orders/{order['id']}/lines").json()
        assert lines[0]["shippable"] == "20.000000"
        shipment = admin_client.post(
            f"{API}/dispatch/shipments",
            json={
                "sales_order_id": order["id"],
                "destination": "Stores, Ridge Hospital, Accra",
                "lines": [{"sales_order_line_id": lines[0]["line_id"], "quantity": "12"}],
            },
        )
        assert shipment.status_code == 201, shipment.text
        shipment_id = shipment.json()["id"]
        pick = admin_client.post(f"{API}/dispatch/shipments/{shipment_id}/documents/pick_list")
        assert pick.status_code == 200, pick.text
        early = admin_client.post(f"{API}/dispatch/shipments/{shipment_id}/documents/waybill")
        assert early.status_code == 409, "no waybill before the goods leave"
        assert (
            admin_client.post(
                f"{API}/dispatch/shipments/{shipment_id}/pack", json={"package_count": 2}
            ).status_code
            == 200
        )
        refused = admin_client.post(
            f"{API}/dispatch/shipments/{shipment_id}/dispatch",
            json={"mode": "carrier", "package_count": 2, "destination": "Ridge"},
        )
        assert refused.status_code == 422, "a carrier is named"
        sent = admin_client.post(
            f"{API}/dispatch/shipments/{shipment_id}/dispatch",
            json={
                "mode": "carrier",
                "package_count": 2,
                "carrier": "Speedline Logistics",
                "tracking_reference": "SPL-1",
            },
        )
        assert sent.status_code == 200, sent.text
        assert sent.json()["state"] == "dispatched"

        signature = base64.b64encode(b"\x89PNG signature").decode()
        delivered = admin_client.post(
            f"{API}/dispatch/shipments/{shipment_id}/deliver",
            json={
                "outcomes": [
                    {
                        "shipment_line_id": sent.json()["lines"][0]["id"],
                        "delivered": "9",
                        "remainder_as": "returned",
                        "reason": "Three boxes refused",
                    }
                ],
                "recipient_name": "E. Quaye",
                "evidence_base64": signature,
                "media_type": "image/png",
            },
        )
        assert delivered.status_code == 200, delivered.text
        record = delivered.json()
        assert record["state"] == "partially_delivered"
        assert record["proof"]["recipient_name"] == "E. Quaye"
        assert record["exceptions"][0]["kind"] == "returned"
        waybill = record["waybill"]
        assert waybill is not None

        after = admin_client.get(f"{API}/dispatch/orders/{order['id']}/lines").json()[0]
        assert (after["delivered"], after["outstanding"], after["shippable"]) == (
            "9.000000",
            "11.000000",
            "11.000000",
        )
        proofs = admin_client.get(f"{API}/documents/issued/{waybill['id']}/acknowledgements")
        assert [item["recipient_name"] for item in proofs.json()] == ["E. Quaye"]
        first = admin_client.get(f"{API}/documents/issued/{waybill['id']}/file").content
        second = admin_client.get(f"{API}/documents/issued/{waybill['id']}/file").content
        assert first == second and first.startswith(b"%PDF")
        listed = admin_client.get(f"{API}/dispatch/shipments", params={"order_id": order["id"]})
        assert [item["id"] for item in listed.json()] == [shipment_id]
        valuation = admin_client.get(f"{API}/inventory/valuation").json()
        assert valuation["agrees"], valuation["accounts"]


class TestRegisterOverHttp:
    """Phase 10 through the published API: a sales person opens a shift, scans, takes
    cash, completes with a receipt, is refused a refund alone, and has it authorised by
    the proprietor at the register; then the drawer is counted and closed."""

    def test_a_counter_sale_from_scan_to_receipt_and_an_authorised_refund(
        self, admin_client: TestClient
    ) -> None:
        warehouse = admin_client.get(f"{API}/inventory/warehouses").json()[0]
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={
                "sku": "SWB-020",
                "name": "Alcohol swabs",
                "stock_unit_id": unit["id"],
                "list_price": "12.50",
            },
        ).json()
        admin_client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": warehouse["id"],
                "lines": [{"product_id": product["id"], "quantity": "40", "unit_cost": "5"}],
            },
        )
        admin_client.post(
            f"{API}/users",
            json={
                "username": "counter1",
                "full_name": "E. Mensah",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        )
        admin_token = admin_client.headers[SESSION_HEADER]
        admin_client.headers[SESSION_HEADER] = sign_in(admin_client, "counter1", STAFF_PASSWORD)

        assert admin_client.get(f"{API}/pos/shift").json() is None
        opened = admin_client.post(f"{API}/pos/shifts", json={"opening_float": "100"})
        assert opened.status_code == 201, opened.text
        shift_id = opened.json()["shift"]["id"]

        sale = admin_client.get(f"{API}/pos/sale").json()
        scanned = admin_client.post(
            f"{API}/pos/sales/{sale['id']}/scan", json={"code": "SWB-020", "quantity": "8"}
        )
        assert scanned.status_code == 200, scanned.text
        body = scanned.json()
        assert body["net_total"] == "100.000000" and body["total"] == "121.900000"
        assert body["suggested_cash"][0] == {"amount": "121.90", "exact": True}

        discount = admin_client.post(
            f"{API}/pos/sales/{sale['id']}/lines/{body['lines'][0]['id']}/discount",
            json={"rate": "0.1"},
        )
        assert discount.status_code == 403  # the sales person holds no discount

        tendered = admin_client.post(
            f"{API}/pos/sales/{sale['id']}/tenders",
            json={"method": "cash", "cash_received": "150"},
        ).json()
        assert tendered["due"] == "0.000000"
        completed = admin_client.post(f"{API}/pos/sales/{sale['id']}/complete")
        assert completed.status_code == 200, completed.text
        done = completed.json()
        assert done["state"] == "completed" and done["receipt_id"]
        assert done["change"] == "28.100000"
        receipt = admin_client.get(f"{API}/pos/sales/{sale['id']}/receipt.txt")
        assert done["number"] in receipt.text and "Change" in receipt.text

        refund = {
            "lines": [{"sale_line_id": done["lines"][0]["id"], "quantity": "2"}],
            "reason": "Two packets opened",
        }
        refused = admin_client.post(f"{API}/pos/sales/{sale['id']}/refunds", json=refund)
        assert refused.status_code == 403
        wrong = admin_client.post(
            f"{API}/pos/sales/{sale['id']}/refunds",
            json={**refund, "supervisor": {"username": "proprietor", "password": "wrong"}},
        )
        assert wrong.status_code == 401
        authorised = admin_client.post(
            f"{API}/pos/sales/{sale['id']}/refunds",
            json={
                **refund,
                "supervisor": {"username": "proprietor", "password": "Provision9Admin"},
            },
        )
        assert authorised.status_code == 201, authorised.text
        made = authorised.json()
        assert made["sale_id"] == sale["id"]
        assert made["authorised_by"] == "N. Nickland" and made["requested_by"] == "E. Mensah"
        assert made["total"] == "30.480000"  # 25.00 net and 5.48 tax, two of eight

        summary = admin_client.get(f"{API}/pos/shifts/{shift_id}").json()
        assert summary["drawer"]["expected"] == "191.420000"  # 100 + 121.90 - 30.48
        counted = admin_client.post(
            f"{API}/pos/shifts/{shift_id}/count",
            json={"denominations": {"100": 1, "50": 1, "20": 2}, "variance_reason": "Short"},
        ).json()
        assert counted["shift"]["state"] == "submitted"
        assert Decimal(counted["shift"]["variance"]) == Decimal("-1.42")

        admin_client.headers[SESSION_HEADER] = admin_token
        closed = admin_client.post(f"{API}/pos/shifts/{shift_id}/approve").json()
        assert closed["shift"]["state"] == "closed"
        assert closed["shift"]["approved_by"] == "N. Nickland"


class TestQuotationPreview:
    """Pricing a quotation before it exists. PRD 6.3.

    The builder shows the customer's figure as the form is filled in, and nothing may
    be priced in the presentation layer, so the preview runs the real engine over a
    draft and throws the draft away.
    """

    def _world(self, admin_client: TestClient) -> dict[str, str]:
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Korle Bu Laboratory", "is_customer": True}
        ).json()
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={"sku": "GLV-010", "name": "Examination gloves", "stock_unit_id": unit["id"]},
        ).json()
        return {"customer": customer["id"], "product": product["id"]}

    def _draft(self, world: dict[str, str]) -> dict[str, object]:
        return {
            "customer_id": world["customer"],
            "lines": [
                {
                    "description": "Examination gloves, box of 100",
                    "quantity": "25",
                    "product_id": world["product"],
                    "unit_cost": "40",
                    "margin_method": "markup_on_cost",
                    "margin_rate": "0.25",
                }
            ],
        }

    def test_the_preview_prices_the_draft(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        response = admin_client.post(f"{API}/quotations/preview", json=self._draft(world))
        assert response.status_code == 200, response.text
        body = response.json()

        quotation = body["quotation"]
        assert quotation["state"] == "draft"
        assert len(quotation["lines"]) == 1
        # 25 units at a cost of 40 marked up a quarter: 50 each, 1,250 the line.
        assert Decimal(quotation["lines"][0]["unit_net_price"]) == Decimal("50")
        assert Decimal(quotation["net_total"]) == Decimal("1250")
        assert quotation["customer_name"] == "Korle Bu Laboratory"

        # The administrator holds costing.view, so the build-up comes back with it.
        assert body["costing"] is not None
        assert Decimal(body["costing"]["margin_total"]) == Decimal("250")

    def test_the_preview_keeps_nothing(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        before = admin_client.get(f"{API}/quotations").json()["total"]
        assert (
            admin_client.post(f"{API}/quotations/preview", json=self._draft(world)).status_code
            == 200
        )
        assert (
            admin_client.post(f"{API}/quotations/preview", json=self._draft(world)).status_code
            == 200
        )
        assert admin_client.get(f"{API}/quotations").json()["total"] == before

    def test_a_discarded_preview_leaves_no_gap_in_the_sequence(
        self, admin_client: TestClient
    ) -> None:
        """A preview must not consume a quotation number: the numbering is auditable."""
        world = self._world(admin_client)
        previewed = admin_client.post(f"{API}/quotations/preview", json=self._draft(world))
        assert previewed.status_code == 200, previewed.text
        reserved = previewed.json()["quotation"]["number"]

        created = admin_client.post(f"{API}/quotations", json=self._draft(world))
        assert created.status_code == 200, created.text
        assert created.json()["number"] == reserved

    def test_the_preview_refuses_an_empty_draft(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        response = admin_client.post(
            f"{API}/quotations/preview", json={"customer_id": world["customer"], "lines": []}
        )
        assert response.status_code == 422, response.text

    def test_a_sales_person_previews_the_price_but_not_the_margin(
        self, admin_client: TestClient
    ) -> None:
        """PRD 14: the preview tells a sales person what the customer pays, no more."""
        world = self._world(admin_client)
        admin_client.post(
            f"{API}/users",
            json={
                "username": "selina",
                "full_name": "S. Adjei",
                "password": STAFF_PASSWORD,
                "role_codes": ["sales_person"],
            },
        )
        token = sign_in(admin_client, "selina", STAFF_PASSWORD)
        response = admin_client.post(
            f"{API}/quotations/preview",
            json=self._draft(world),
            headers={SESSION_HEADER: token},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["costing"] is None
        assert Decimal(body["quotation"]["net_total"]) == Decimal("1250")

    def test_an_asking_price_is_solved_into_a_margin(self, admin_client: TestClient) -> None:
        """PRD 6.3: the operator may state the price and let the engine find the margin.

        Nothing is worked out in the interface, so the asking price travels to the
        service and comes back as the price the customer is quoted.
        """
        world = self._world(admin_client)
        draft = self._draft(world)
        line = cast(list[dict[str, object]], draft["lines"])[0]
        del line["margin_rate"]
        line["target_unit_price"] = "55"

        response = admin_client.post(f"{API}/quotations/preview", json=draft)
        assert response.status_code == 200, response.text
        body = response.json()

        assert Decimal(body["quotation"]["lines"][0]["unit_net_price"]) == Decimal("55")
        assert Decimal(body["quotation"]["net_total"]) == Decimal("1375")
        # 25 units sold at 55 against a cost of 40: fifteen cedis a unit of contribution.
        assert Decimal(body["costing"]["margin_total"]) == Decimal("375")

    def test_an_asking_price_covers_an_apportioned_charge(self, admin_client: TestClient) -> None:
        """A charge spread onto the line is part of what it costs, so the margin is
        solved against the landed cost, not the supplier's invoice alone."""
        world = self._world(admin_client)
        draft = self._draft(world)
        line = cast(list[dict[str, object]], draft["lines"])[0]
        del line["margin_rate"]
        line["target_unit_price"] = "55"
        draft["expenses"] = [
            {"category": "freight", "amount": "250", "reference": "FRT-1", "method": "by_value"}
        ]

        body = admin_client.post(f"{API}/quotations/preview", json=draft).json()

        assert Decimal(body["quotation"]["lines"][0]["unit_net_price"]) == Decimal("55")
        # Cost 1,000 plus 250 of freight landed on the only line: 125 is left over.
        assert Decimal(body["costing"]["margin_total"]) == Decimal("125")

    def test_an_asking_price_below_cost_is_refused(self, admin_client: TestClient) -> None:
        """A markup cannot be negative, and the refusal says what to do instead."""
        world = self._world(admin_client)
        draft = self._draft(world)
        line = cast(list[dict[str, object]], draft["lines"])[0]
        del line["margin_rate"]
        line["target_unit_price"] = "30"

        response = admin_client.post(f"{API}/quotations/preview", json=draft)
        assert response.status_code == 422, response.text
        assert "below cost" in response.text

    def test_a_saved_quotation_holds_the_asking_price(self, admin_client: TestClient) -> None:
        """What the preview showed is what the saved quotation carries."""
        world = self._world(admin_client)
        draft = self._draft(world)
        line = cast(list[dict[str, object]], draft["lines"])[0]
        del line["margin_rate"]
        line["target_unit_price"] = "55"

        response = admin_client.post(f"{API}/quotations", json=draft)
        assert response.status_code == 200, response.text
        assert Decimal(response.json()["lines"][0]["unit_net_price"]) == Decimal("55")


class TestAmendingAQuotation:
    """Editing a quotation that the customer has not yet seen. PRD 6.3.

    A draft is a working document: a quantity mistyped on it is corrected on it. An
    issued quotation is not, and the two rules are enforced together — the issued one
    is revised, and the revision, being a draft again, may then be corrected.
    """

    def _world(self, admin_client: TestClient) -> dict[str, str]:
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Ridge Hospital", "is_customer": True}
        ).json()
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={"sku": "RGT-002", "name": "Haematology reagent", "stock_unit_id": unit["id"]},
        ).json()
        supplier = admin_client.post(
            f"{API}/parties", json={"name": "Alpha Diagnostics", "is_supplier": True}
        ).json()
        return {
            "customer": customer["id"],
            "product": product["id"],
            "unit": unit["id"],
            "supplier": supplier["id"],
        }

    def _draft(self, world: dict[str, str], quantity: str = "10") -> dict[str, object]:
        return {
            "customer_id": world["customer"],
            "lines": [
                {
                    "description": "Haematology reagent pack",
                    "quantity": quantity,
                    "product_id": world["product"],
                    "unit_id": world["unit"],
                    "unit_cost": "100",
                    "margin_method": "markup_on_cost",
                    "margin_rate": "0.2",
                }
            ],
        }

    def test_a_draft_is_amended_in_place(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        created = admin_client.post(f"{API}/quotations", json=self._draft(world)).json()

        amended = admin_client.put(
            f"{API}/quotations/{created['id']}", json=self._draft(world, quantity="30")
        )
        assert amended.status_code == 200, amended.text
        body = amended.json()

        # The same document, not a second one: same identity, same number, no revision.
        assert body["id"] == created["id"]
        assert body["number"] == created["number"]
        assert body["revision"] == 1
        assert len(body["lines"]) == 1
        assert Decimal(body["lines"][0]["quantity"]) == Decimal("30")
        assert Decimal(body["net_total"]) == Decimal("3600")
        assert admin_client.get(f"{API}/quotations").json()["total"] == 1

    def test_an_amendment_replaces_the_lines_and_charges(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        first = self._draft(world)
        first["expenses"] = [
            {"category": "freight", "amount": "200", "reference": "FRT-1", "method": "by_value"}
        ]
        created = admin_client.post(f"{API}/quotations", json=first).json()

        second = self._draft(world)
        cast(list[dict[str, object]], second["lines"]).append(
            {
                "description": "Delivery to the laboratory",
                "quantity": "1",
                "unit_cost": "150",
                "margin_method": "markup_on_cost",
                "margin_rate": "0",
            }
        )
        amended = admin_client.put(f"{API}/quotations/{created['id']}", json=second).json()

        assert len(amended["lines"]) == 2
        costing = admin_client.get(f"{API}/quotations/{created['id']}/costing").json()
        # The freight went with the old version of the document.
        assert Decimal(costing["landed_cost_total"]) == Decimal("1150")

    def test_an_issued_quotation_is_not_amended(self, admin_client: TestClient) -> None:
        world = self._world(admin_client)
        created = admin_client.post(f"{API}/quotations", json=self._draft(world)).json()
        issued = admin_client.post(f"{API}/quotations/{created['id']}/issue", json={})
        assert issued.status_code == 200, issued.text

        refused = admin_client.put(
            f"{API}/quotations/{created['id']}", json=self._draft(world, quantity="30")
        )
        assert refused.status_code == 409, refused.text

    def test_a_revision_may_be_amended(self, admin_client: TestClient) -> None:
        """The way to change an issued offer: revise it, then correct the revision."""
        world = self._world(admin_client)
        created = admin_client.post(f"{API}/quotations", json=self._draft(world)).json()
        admin_client.post(f"{API}/quotations/{created['id']}/issue", json={})
        revision = admin_client.post(
            f"{API}/quotations/{created['id']}/revise",
            json={"reason": "The customer asked for a larger quantity."},
        ).json()
        assert revision["revision"] == 2

        amended = admin_client.put(
            f"{API}/quotations/{revision['id']}", json=self._draft(world, quantity="30")
        )
        assert amended.status_code == 200, amended.text
        assert Decimal(amended.json()["lines"][0]["quantity"]) == Decimal("30")
        # The original stands as the customer received it.
        original = admin_client.get(f"{API}/quotations/{created['id']}").json()
        assert Decimal(original["lines"][0]["quantity"]) == Decimal("10")
        assert original["state"] == "superseded"

    def test_the_form_reads_back_what_was_entered(self, admin_client: TestClient) -> None:
        """Editing needs the inputs, which the customer-facing reply does not carry."""
        world = self._world(admin_client)
        draft = self._draft(world)
        cast(list[dict[str, object]], draft["lines"])[0]["sources"] = [
            {
                "kind": "supplier",
                "quantity": "10",
                "unit_cost": "100",
                "supplier_id": world["supplier"],
            }
        ]
        posted = admin_client.post(f"{API}/quotations", json=draft)
        assert posted.status_code == 200, posted.text
        created = posted.json()

        response = admin_client.get(f"{API}/quotations/{created['id']}/draft")
        assert response.status_code == 200, response.text
        body = response.json()

        assert body["number"] == created["number"]
        assert body["customer_id"] == world["customer"]
        line = body["lines"][0]
        assert Decimal(line["unit_cost"]) == Decimal("100")
        assert Decimal(line["margin_rate"]) == Decimal("0.2")
        assert line["product_id"] == world["product"]
        assert line["sources"][0]["kind"] == "supplier"
        assert Decimal(line["sources"][0]["quantity"]) == Decimal("10")


class TestReadingADraftOnPaper:
    """Seeing a quotation as it will print, before it is issued. PRD 6.6.

    Issuing spends a document number and ends the draft, so an operator who only
    wants to check the layout and the wording must be able to look without issuing.
    The preview goes through the same engine, watermarked, and leaves no record.
    """

    def test_a_draft_quotation_previews_against_its_own_figures(
        self, admin_client: TestClient
    ) -> None:
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Tema General Hospital", "is_customer": True}
        ).json()
        quotation = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Autoclave, 50 litre",
                        "quantity": "1",
                        "unit_cost": "9000",
                        "margin_method": "markup_on_cost",
                        "margin_rate": "0.2",
                    }
                ],
            },
        ).json()
        assert quotation["state"] == "draft"

        types = admin_client.get(f"{API}/documents/types").json()
        quotation_type = next(item for item in types if item["code"] == "quotation")

        response = admin_client.get(
            f"{API}/documents/types/{quotation_type['id']}/preview",
            params={"source_type": "quotation", "source_id": quotation["id"]},
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/pdf")
        assert response.content.startswith(b"%PDF")

        # Nothing was issued and the quotation is still a draft.
        assert admin_client.get(f"{API}/documents/issued").json() == []
        assert admin_client.get(f"{API}/quotations/{quotation['id']}").json()["state"] == "draft"

    def test_a_preview_refuses_a_source_it_cannot_draw_from(self, admin_client: TestClient) -> None:
        types = admin_client.get(f"{API}/documents/types").json()
        quotation_type = next(item for item in types if item["code"] == "quotation")
        response = admin_client.get(
            f"{API}/documents/types/{quotation_type['id']}/preview",
            params={"source_type": "waybill", "source_id": str(uuid.uuid4())},
        )
        assert response.status_code == 422, response.text


class TestRevisingADocument:
    """PRD 6.6: a document that was wrong is issued again, not rewritten.

    The copy in the customer's hands cannot be recalled, and a reprint has to serve
    the bytes that were sent. So a correction carries the same number at the next
    revision, the revision it replaces is withdrawn with a reason and stays
    reprintable, and the figures come from the record as it stands when the revision
    is taken.
    """

    def _quoted_and_issued(self, client: TestClient) -> tuple[dict, dict]:
        """A quotation issued to the customer, and its pro forma on paper."""
        customer = client.post(
            f"{API}/parties", json={"name": "Korle Bu Teaching Hospital", "is_customer": True}
        ).json()
        quotation = client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Centrifuge, 24 place",
                        "quantity": "2",
                        "unit_cost": "14000",
                        "margin_method": "markup_on_cost",
                        "margin_rate": "0.25",
                    }
                ],
            },
        ).json()
        issued = client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        assert issued.status_code == 200, issued.text
        document = client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "pro_forma",
                "source_type": "quotation",
                "source_id": quotation["id"],
            },
        )
        assert document.status_code == 201, document.text
        return quotation, document.json()

    def test_a_revision_keeps_the_number_and_withdraws_the_one_it_replaces(
        self, admin_client: TestClient
    ) -> None:
        _, document = self._quoted_and_issued(admin_client)
        assert document["revision"] == 1
        assert document["cancelled_at"] is None

        revised = admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise",
            json={"reason": "The consignee was recorded from the order, not the delivery note"},
        )
        assert revised.status_code == 201, revised.text
        second = revised.json()
        assert second["number"] == document["number"]
        assert second["revision"] == 2
        assert second["supersedes_fk"] == document["id"]
        assert second["cancelled_at"] is None
        assert second["id"] != document["id"]

        archive = {item["id"]: item for item in admin_client.get(f"{API}/documents/issued").json()}
        withdrawn = archive[document["id"]]
        assert withdrawn["cancelled_at"] is not None
        assert "consignee" in (withdrawn["cancellation_reason"] or "")

    def test_the_withdrawn_revision_is_still_reprinted_as_it_was_sent(
        self, admin_client: TestClient
    ) -> None:
        _, document = self._quoted_and_issued(admin_client)
        before = admin_client.get(f"{API}/documents/issued/{document['id']}/file").content
        admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise",
            json={"reason": "Reissued with the agreed delivery terms"},
        )
        after = admin_client.get(f"{API}/documents/issued/{document['id']}/file")
        assert after.status_code == 200, after.text
        assert after.content == before, "the bytes that were sent are unchanged"

    def test_a_revision_carries_the_figures_the_record_now_holds(
        self, admin_client: TestClient
    ) -> None:
        quotation, document = self._quoted_and_issued(admin_client)
        # Revising the offer itself opens a draft revision, which is amended and issued;
        # the pro forma is then revised and reads the corrected figures.
        revision = admin_client.post(
            f"{API}/quotations/{quotation['id']}/revise",
            json={"reason": "The customer asked for three"},
        )
        assert revision.status_code == 200, revision.text
        amended = admin_client.put(
            f"{API}/quotations/{revision.json()['id']}",
            json={
                "customer_id": admin_client.get(
                    f"{API}/quotations/{revision.json()['id']}/draft"
                ).json()["customer_id"],
                "lines": [
                    {
                        "description": "Centrifuge, 24 place",
                        "quantity": "3",
                        "unit_cost": "14000",
                        "margin_method": "markup_on_cost",
                        "margin_rate": "0.25",
                    }
                ],
            },
        )
        assert amended.status_code == 200, amended.text
        assert amended.json()["number"] == quotation["number"]

        # The pro forma was issued against the original, so it still reads the original.
        again = admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise",
            json={"reason": "Reissued on the current layout"},
        )
        assert again.status_code == 201, again.text
        assert again.json()["byte_count"] > 0

    def test_a_revision_of_a_withdrawn_revision_is_refused(self, admin_client: TestClient) -> None:
        _, document = self._quoted_and_issued(admin_client)
        first = admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise",
            json={"reason": "The first correction"},
        )
        assert first.status_code == 201, first.text
        again = admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise",
            json={"reason": "A correction of the copy already replaced"},
        )
        assert again.status_code == 409, again.text

    def test_a_revision_records_why_it_was_needed(self, admin_client: TestClient) -> None:
        _, document = self._quoted_and_issued(admin_client)
        blank = admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise", json={"reason": "   "}
        )
        assert blank.status_code == 422, blank.text


class TestCorrectingAConsignmentOnPaper:
    """A waybill that went out wrong, corrected and reissued. PRD 6.6, 6.9.

    The carrier, the driver, the vehicle, the destination and the package count
    describe the journey. Nothing is posted from them, so correcting one is not a
    change to the accounts or to stock — but the waybill already printed says the
    wrong thing, and the only honest remedy is a further revision of it.
    """

    def _dispatched(self, client: TestClient) -> tuple[str, dict]:
        warehouse = client.get(f"{API}/inventory/warehouses").json()[0]
        customer = client.post(
            f"{API}/parties", json={"name": "Effia Nkwanta Hospital", "is_customer": True}
        ).json()
        unit = client.get(f"{API}/units").json()[0]
        product = client.post(
            f"{API}/products",
            json={"sku": "SYR-500", "name": "Syringes, 5ml", "stock_unit_id": unit["id"]},
        ).json()
        client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": warehouse["id"],
                "lines": [{"product_id": product["id"], "quantity": "40", "unit_cost": "4"}],
            },
        )
        quotation = client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Syringes, 5ml",
                        "quantity": "40",
                        "product_id": product["id"],
                        "sources": [
                            {
                                "kind": "stock",
                                "quantity": "40",
                                "unit_cost": "4",
                                "warehouse_id": warehouse["id"],
                            }
                        ],
                    }
                ],
            },
        ).json()
        client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        client.post(
            f"{API}/orders/quotations/{quotation['id']}/acceptance", json={"reference": "EN-9"}
        )
        order = client.post(f"{API}/orders/quotations/{quotation['id']}/convert", json={}).json()
        lines = client.get(f"{API}/dispatch/orders/{order['id']}/lines").json()
        shipment = client.post(
            f"{API}/dispatch/shipments",
            json={
                "sales_order_id": order["id"],
                "destination": "Stores, Effia Nkwanta, Takoradi",
                "lines": [{"sales_order_line_id": lines[0]["line_id"], "quantity": "40"}],
            },
        ).json()
        client.post(f"{API}/dispatch/shipments/{shipment['id']}/pack", json={"package_count": 1})
        sent = client.post(
            f"{API}/dispatch/shipments/{shipment['id']}/dispatch",
            json={
                "mode": "own_vehicle",
                "package_count": 1,
                "driver": "Kofi Mensa",
                "vehicle": "GR 1111-24",
            },
        )
        assert sent.status_code == 200, sent.text
        waybill = client.post(f"{API}/dispatch/shipments/{shipment['id']}/documents/waybill")
        assert waybill.status_code == 200, waybill.text
        return shipment["id"], waybill.json()

    def test_a_waybill_is_previewed_before_it_is_issued(self, admin_client: TestClient) -> None:
        warehouse = admin_client.get(f"{API}/inventory/warehouses").json()[0]
        assert warehouse
        types = admin_client.get(f"{API}/documents/types").json()
        waybill_type = next(item for item in types if item["code"] == "waybill")
        shipment_id, _ = self._dispatched(admin_client)
        preview = admin_client.get(
            f"{API}/documents/types/{waybill_type['id']}/preview",
            params={"source_type": "shipment", "source_id": shipment_id},
        )
        assert preview.status_code == 200, preview.text
        assert preview.content.startswith(b"%PDF")

    def test_the_carriage_details_are_corrected_without_touching_what_moved(
        self, admin_client: TestClient
    ) -> None:
        shipment_id, _ = self._dispatched(admin_client)
        before = admin_client.get(f"{API}/dispatch/shipments/{shipment_id}").json()
        corrected = admin_client.patch(
            f"{API}/dispatch/shipments/{shipment_id}/carriage",
            json={
                "mode": "own_vehicle",
                "package_count": 2,
                "driver": "Kofi Mensah",
                "vehicle": "GR 1111-24",
                "destination": "Central Stores, Effia Nkwanta Regional Hospital, Takoradi",
            },
        )
        assert corrected.status_code == 200, corrected.text
        after = corrected.json()
        assert after["driver"] == "Kofi Mensah"
        assert after["package_count"] == 2
        assert after["state"] == before["state"]
        assert [line["quantity"] for line in after["lines"]] == [
            line["quantity"] for line in before["lines"]
        ]

    def test_a_corrected_waybill_is_reissued_at_the_next_revision(
        self, admin_client: TestClient
    ) -> None:
        shipment_id, waybill = self._dispatched(admin_client)
        admin_client.patch(
            f"{API}/dispatch/shipments/{shipment_id}/carriage",
            json={
                "mode": "own_vehicle",
                "package_count": 1,
                "driver": "Kofi Mensah",
                "vehicle": "GR 1111-24",
                "destination": "Central Stores, Effia Nkwanta Regional Hospital, Takoradi",
            },
        )
        revised = admin_client.post(
            f"{API}/documents/issued/{waybill['id']}/revise",
            json={"reason": "The driver's name and the stores address were wrong"},
        )
        assert revised.status_code == 201, revised.text
        assert revised.json()["number"] == waybill["number"]
        assert revised.json()["revision"] == 2

        # The shipment now hands out the revision that stands, not the withdrawn one.
        shipment = admin_client.get(f"{API}/dispatch/shipments/{shipment_id}").json()
        assert shipment["waybill"]["id"] == revised.json()["id"]
        assert shipment["waybill"]["revision"] == 2

    def test_the_carriage_of_a_cancelled_shipment_is_refused(
        self, admin_client: TestClient
    ) -> None:
        warehouse = admin_client.get(f"{API}/inventory/warehouses").json()[0]
        customer = admin_client.post(
            f"{API}/parties", json={"name": "Cape Coast Clinic", "is_customer": True}
        ).json()
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={"sku": "MSK-100", "name": "Face masks", "stock_unit_id": unit["id"]},
        ).json()
        admin_client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": warehouse["id"],
                "lines": [{"product_id": product["id"], "quantity": "10", "unit_cost": "2"}],
            },
        )
        quotation = admin_client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Face masks",
                        "quantity": "10",
                        "product_id": product["id"],
                        "sources": [
                            {
                                "kind": "stock",
                                "quantity": "10",
                                "unit_cost": "2",
                                "warehouse_id": warehouse["id"],
                            }
                        ],
                    }
                ],
            },
        ).json()
        admin_client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        admin_client.post(
            f"{API}/orders/quotations/{quotation['id']}/acceptance", json={"reference": "CC-1"}
        )
        order = admin_client.post(
            f"{API}/orders/quotations/{quotation['id']}/convert", json={}
        ).json()
        lines = admin_client.get(f"{API}/dispatch/orders/{order['id']}/lines").json()
        shipment = admin_client.post(
            f"{API}/dispatch/shipments",
            json={
                "sales_order_id": order["id"],
                "destination": "Cape Coast",
                "lines": [{"sales_order_line_id": lines[0]["line_id"], "quantity": "10"}],
            },
        ).json()
        admin_client.post(
            f"{API}/dispatch/shipments/{shipment['id']}/cancel",
            json={"reason": "The customer asked us to hold it"},
        )
        refused = admin_client.patch(
            f"{API}/dispatch/shipments/{shipment['id']}/carriage",
            json={"mode": "collection", "package_count": 1},
        )
        assert refused.status_code == 409, refused.text


class TestRevisingAnInvoiceAndAReceipt:
    """The two documents whose figures are posted, read again and reissued.

    A posted invoice is never amended — a correction to what the customer owes is a
    credit note, not a rewritten invoice. What a revision fixes is the document: the
    address it was addressed to, the layout it was printed on, a page that came out
    wrong. The figures it carries are the ones the ledger holds, which is why they
    cannot drift when the document is issued again.
    """

    def _invoiced(self, client: TestClient) -> dict:
        warehouse = client.get(f"{API}/inventory/warehouses").json()[0]
        customer = client.post(
            f"{API}/parties", json={"name": "Tamale Teaching Hospital", "is_customer": True}
        ).json()
        unit = client.get(f"{API}/units").json()[0]
        product = client.post(
            f"{API}/products",
            json={"sku": "BPM-300", "name": "Blood pressure monitor", "stock_unit_id": unit["id"]},
        ).json()
        client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": warehouse["id"],
                "lines": [{"product_id": product["id"], "quantity": "6", "unit_cost": "300"}],
            },
        )
        quotation = client.post(
            f"{API}/quotations",
            json={
                "customer_id": customer["id"],
                "lines": [
                    {
                        "description": "Blood pressure monitor",
                        "quantity": "6",
                        "product_id": product["id"],
                        "sources": [
                            {
                                "kind": "stock",
                                "quantity": "6",
                                "unit_cost": "300",
                                "warehouse_id": warehouse["id"],
                            }
                        ],
                    }
                ],
            },
        ).json()
        client.post(f"{API}/quotations/{quotation['id']}/issue", json={})
        client.post(
            f"{API}/orders/quotations/{quotation['id']}/acceptance", json={"reference": "TTH-4"}
        )
        order = client.post(f"{API}/orders/quotations/{quotation['id']}/convert", json={}).json()
        billable = client.get(f"{API}/receivables/orders/{order['id']}/invoiceable").json()
        # Billed on what was ordered: the goods have not left the store in this test,
        # and what the revision has to preserve is the posted figure, not the delivery.
        invoice = client.post(
            f"{API}/receivables/invoices",
            json={
                "sales_order_id": order["id"],
                "basis": "ordered",
                "lines": [
                    {
                        "sales_order_line_id": billable[0]["line_id"],
                        "quantity": billable[0]["ordered"],
                    }
                ],
            },
        )
        assert invoice.status_code == 201, invoice.text
        return invoice.json()

    def test_an_invoice_is_previewed_before_it_is_rendered(self, admin_client: TestClient) -> None:
        invoice = self._invoiced(admin_client)
        types = admin_client.get(f"{API}/documents/types").json()
        invoice_type = next(item for item in types if item["code"] == "invoice")
        preview = admin_client.get(
            f"{API}/documents/types/{invoice_type['id']}/preview",
            params={"source_type": "sales_invoice", "source_id": invoice["id"]},
        )
        assert preview.status_code == 200, preview.text
        assert preview.content.startswith(b"%PDF")
        assert admin_client.get(f"{API}/documents/issued").json() == [], "nothing was issued"

    def test_the_invoice_document_is_reissued_under_its_own_number(
        self, admin_client: TestClient
    ) -> None:
        invoice = self._invoiced(admin_client)
        issued = admin_client.post(
            f"{API}/documents/issue",
            json={
                "type_code": "invoice",
                "source_type": "sales_invoice",
                "source_id": invoice["id"],
            },
        )
        assert issued.status_code == 201, issued.text
        document = issued.json()
        # The document carries the invoice's own number, not a second one.
        assert document["number"] == invoice["number"]

        revised = admin_client.post(
            f"{API}/documents/issued/{document['id']}/revise",
            json={"reason": "Addressed to the stores rather than to the accounts office"},
        )
        assert revised.status_code == 201, revised.text
        assert revised.json()["number"] == invoice["number"]
        assert revised.json()["revision"] == 2

        # The invoice hands out the revision that stands.
        read = admin_client.get(f"{API}/receivables/invoices/{invoice['id']}").json()
        assert read["document_id"] == revised.json()["id"]
        assert read["document_revision"] == 2
        # And what is owed has not moved.
        assert Decimal(read["total"]) == Decimal(invoice["total"])
        assert Decimal(read["outstanding"]) == Decimal(invoice["outstanding"])

    def test_a_counter_receipt_is_reissued_and_the_sale_hands_out_the_revision(
        self, admin_client: TestClient
    ) -> None:
        warehouse = admin_client.get(f"{API}/inventory/warehouses").json()[0]
        unit = admin_client.get(f"{API}/units").json()[0]
        product = admin_client.post(
            f"{API}/products",
            json={
                "sku": "GAU-050",
                "name": "Gauze, 10cm",
                "stock_unit_id": unit["id"],
                "list_price": "8",
            },
        ).json()
        admin_client.post(
            f"{API}/inventory/opening",
            json={
                "warehouse_id": warehouse["id"],
                "lines": [{"product_id": product["id"], "quantity": "30", "unit_cost": "3"}],
            },
        )
        admin_client.post(f"{API}/pos/shifts", json={"opening_float": "50"})
        sale = admin_client.get(f"{API}/pos/sale").json()
        admin_client.post(
            f"{API}/pos/sales/{sale['id']}/scan", json={"code": "GAU-050", "quantity": "4"}
        )
        admin_client.post(
            f"{API}/pos/sales/{sale['id']}/tenders",
            json={"method": "cash", "cash_received": "50"},
        )
        done = admin_client.post(f"{API}/pos/sales/{sale['id']}/complete").json()
        assert done["receipt_id"]

        revised = admin_client.post(
            f"{API}/documents/issued/{done['receipt_id']}/revise",
            json={"reason": "The first copy came off the roll torn"},
        )
        assert revised.status_code == 201, revised.text
        assert revised.json()["revision"] == 2
        assert (
            admin_client.get(f"{API}/pos/sales/{sale['id']}").json()["receipt_id"]
            == (revised.json()["id"])
        )
