"""A user's own designation and signature, and the business's preferences, over HTTP."""

from __future__ import annotations

import base64

from fastapi.testclient import TestClient

API = "/api/v1"
SIGNATURE = b"\x89PNG\r\n\x1a\n-- strokes of a signature --"


class TestProfile:
    def test_designation_and_signature_round_trip(self, admin_client: TestClient) -> None:
        cleared = admin_client.delete(f"{API}/session/profile/signature")
        assert cleared.json()["signature"] is None
        assert admin_client.get(f"{API}/session/profile").json()["signature"] is None

        saved = admin_client.put(
            f"{API}/session/profile", json={"designation": "Managing Director"}
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["designation"] == "Managing Director"

        uploaded = admin_client.put(
            f"{API}/session/profile/signature",
            json={
                "media_type": "image/png",
                "content_base64": base64.b64encode(SIGNATURE).decode(),
            },
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["signature"].startswith("data:image/png;base64,")
        assert admin_client.get(f"{API}/session/profile").json()["signature"]

        removed = admin_client.delete(f"{API}/session/profile/signature")
        assert removed.json()["signature"] is None

    def test_a_file_that_is_not_base64_is_refused(self, admin_client: TestClient) -> None:
        response = admin_client.put(
            f"{API}/session/profile/signature",
            json={"media_type": "image/png", "content_base64": "not base64!"},
        )
        assert response.status_code == 422


class TestPreferences:
    def test_read_and_changed(self, admin_client: TestClient) -> None:
        assert admin_client.get(f"{API}/business/preferences").json() == {
            "show_prepared_by": False,
            "autosave": True,
            "require_signature": True,
        }
        changed = admin_client.put(f"{API}/business/preferences", json={"show_prepared_by": True})
        assert changed.status_code == 200, changed.text
        assert changed.json() == {
            "show_prepared_by": True,
            "autosave": True,
            "require_signature": True,
        }
