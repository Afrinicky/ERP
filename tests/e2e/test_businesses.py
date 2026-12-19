"""Several businesses on one installation, each a separate entity. ADR-0011.

Each business has its own database, users, records, attachments and backups. A request
names its business in a header; nothing it carries reaches another business.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nickland.interface.application import create_application
from nickland.interface.dependencies import BUSINESS_HEADER, LOCAL_HEADER, SESSION_HEADER
from nickland.interface.runtime import Runtime
from nickland.persistence.engine import create_database_engine
from nickland.persistence.schema import ensure_current
from nickland.platform.businesses import (
    PRIMARY_KEY,
    BusinessRegistry,
    setup_code_digest,
)
from nickland.platform.config import DeploymentMode, Settings
from tests.e2e.conftest import API, LOCAL_TOKEN, SETUP_PAYLOAD

# Each added business is a SQLite file in its own folder, whatever the first one uses.
sqlite_installation = pytest.mark.parametrize("engine_name", ["sqlite"], indirect=True)

SECOND = {
    "business_name": "Harbour Hardware",
    "administrator_username": "harbour",
    "administrator_full_name": "H. Owner",
    "administrator_password": "Provision9Admin",
    "theme_preset": "harbour",
}


def add_business(client: TestClient) -> str:
    response = client.post(f"{API}/businesses")
    assert response.status_code == 201, response.text
    return str(response.json()["key"])


def sign_in(client: TestClient, business: str, username: str) -> dict[str, str]:
    response = client.post(
        f"{API}/session",
        json={"username": username, "password": "Provision9Admin"},
        headers={BUSINESS_HEADER: business},
    )
    assert response.status_code == 200, response.text
    return {BUSINESS_HEADER: business, SESSION_HEADER: str(response.json()["token"])}


@pytest.fixture
def two_businesses(provisioned_client: TestClient) -> tuple[TestClient, str]:
    """The first business, set up, and a second, set up by its own administrator."""
    key = add_business(provisioned_client)
    response = provisioned_client.post(f"{API}/setup", json=SECOND, headers={BUSINESS_HEADER: key})
    assert response.status_code == 201, response.text
    return provisioned_client, key


@sqlite_installation
class TestTheList:
    def test_a_new_installation_lists_one_business_waiting_to_be_set_up(
        self, client: TestClient
    ) -> None:
        body = client.get(f"{API}/businesses").json()
        assert body["can_add"] is True
        assert body["businesses"] == [
            {
                "key": PRIMARY_KEY,
                "name": None,
                "setup_required": True,
                "available": True,
                "accent": None,
                "text_on_accent": None,
            }
        ]

    def test_each_business_is_listed_under_its_own_name_and_colour(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, key = two_businesses
        listed = client.get(f"{API}/businesses").json()["businesses"]
        assert [(item["key"], item["name"]) for item in listed] == [
            (PRIMARY_KEY, "Nicholas Nickland Enterprise"),
            (key, "Harbour Hardware"),
        ]
        assert all(item["accent"] for item in listed)
        assert listed[0]["accent"] != listed[1]["accent"]

    def test_the_list_needs_the_desktop_token(self, client: TestClient) -> None:
        del client.headers[LOCAL_HEADER]
        assert client.get(f"{API}/businesses").status_code == 401


@sqlite_installation
class TestRouting:
    def test_with_one_business_a_request_need_not_name_it(
        self, provisioned_client: TestClient
    ) -> None:
        assert provisioned_client.get(f"{API}/setup").json()["setup_required"] is False

    def test_with_several_a_request_must_name_one(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, _ = two_businesses
        response = client.get(f"{API}/setup")
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "business_not_chosen"

    def test_an_unknown_business_is_not_found(self, provisioned_client: TestClient) -> None:
        for key in ("nothere1", "../main", "MAIN"):
            response = provisioned_client.get(f"{API}/setup", headers={BUSINESS_HEADER: key})
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "business_unknown"

    def test_a_new_business_is_set_up_like_a_new_installation(
        self, provisioned_client: TestClient
    ) -> None:
        key = add_business(provisioned_client)
        status = provisioned_client.get(f"{API}/setup", headers={BUSINESS_HEADER: key}).json()
        assert status["setup_required"] is True
        assert status["setup_code_required"] is False


@sqlite_installation
class TestSeparation:
    def test_users_belong_to_their_own_business(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, key = two_businesses
        refused = client.post(
            f"{API}/session",
            json={"username": "proprietor", "password": "Provision9Admin"},
            headers={BUSINESS_HEADER: key},
        )
        assert refused.status_code == 401
        refused = client.post(
            f"{API}/session",
            json={"username": "harbour", "password": "Provision9Admin"},
            headers={BUSINESS_HEADER: PRIMARY_KEY},
        )
        assert refused.status_code == 401

    def test_a_sign_in_opens_its_own_business_only(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        assert client.get(f"{API}/session/current", headers=second).status_code == 200
        crossed = {**second, BUSINESS_HEADER: PRIMARY_KEY}
        assert client.get(f"{API}/session/current", headers=crossed).status_code == 401

    def test_switching_away_leaves_the_first_business_signed_in(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, key = two_businesses
        first = sign_in(client, PRIMARY_KEY, "proprietor")
        second = sign_in(client, key, "harbour")
        assert client.get(f"{API}/session/current", headers=second).status_code == 200
        current = client.get(f"{API}/session/current", headers=first)
        assert current.status_code == 200
        assert current.json()["username"] == "proprietor"

    def test_records_stay_in_the_business_that_made_them(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, key = two_businesses
        first = sign_in(client, PRIMARY_KEY, "proprietor")
        second = sign_in(client, key, "harbour")
        made = client.post(
            f"{API}/parties", json={"name": "Banhart Hospital", "is_customer": True}, headers=first
        )
        assert made.status_code == 201, made.text
        theirs = client.get(f"{API}/parties", headers=second).json()
        assert "Banhart Hospital" not in str(theirs)
        reached = client.get(f"{API}/parties/{made.json()['id']}", headers=second)
        assert reached.status_code == 404
        assert client.get(f"{API}/business", headers=second).json()["name"] == "Harbour Hardware"

    def test_each_business_keeps_its_database_and_backups_in_its_own_folder(
        self, two_businesses: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, key = two_businesses
        folder = settings.data_directory / "businesses" / key
        assert (folder / "nickland.db").is_file()
        second = sign_in(client, key, "harbour")
        taken = client.post(f"{API}/backups", json={"include_attachments": True}, headers=second)
        assert taken.status_code == 201, taken.text
        assert list((folder / "backups").glob("nickland-*.zip"))
        assert not list(settings.backup_directory.glob("nickland-*.zip"))


@sqlite_installation
class TestRemoval:
    def test_a_business_added_and_never_set_up_can_be_taken_away(
        self, provisioned_client: TestClient, settings: Settings
    ) -> None:
        key = add_business(provisioned_client)
        folder = settings.data_directory / "businesses" / key
        assert folder.is_dir()
        assert provisioned_client.delete(f"{API}/businesses/{key}").status_code == 204
        assert not folder.exists()
        listed = provisioned_client.get(f"{API}/businesses").json()["businesses"]
        assert [item["key"] for item in listed] == [PRIMARY_KEY]

    def test_a_business_that_has_been_set_up_is_never_removed_from_here(
        self, two_businesses: tuple[TestClient, str]
    ) -> None:
        client, key = two_businesses
        assert client.delete(f"{API}/businesses/{key}").status_code == 409
        assert client.delete(f"{API}/businesses/{PRIMARY_KEY}").status_code == 409


class TestRegistry:
    def test_a_host_business_uses_its_own_database_on_the_same_server(self, tmp_path: Path) -> None:
        settings = Settings(
            data_directory=tmp_path,
            deployment_mode=DeploymentMode.LAN_HOST,
            database_url="postgresql+psycopg://service:secret@localhost:5432/nickland",
            migration_database_url="postgresql+psycopg://owner:secret@localhost:5432/nickland",
        )
        registry = BusinessRegistry(settings)
        entry = registry.add(database="nickland_harbour")
        own = registry.settings_for(entry)
        assert own.database_url == (
            "postgresql+psycopg://service:secret@localhost:5432/nickland_harbour"
        )
        assert own.migration_database_url == (
            "postgresql+psycopg://owner:secret@localhost:5432/nickland_harbour"
        )
        assert own.data_directory == tmp_path / "businesses" / entry.key
        assert registry.settings_for(registry.entries()[0]) is settings

    def test_a_database_holds_one_business_only(self, tmp_path: Path) -> None:
        registry = BusinessRegistry(Settings(data_directory=tmp_path))
        registry.add(database="nickland_one")
        with pytest.raises(ValueError):
            registry.add(database="nickland_one")
        with pytest.raises(ValueError):
            registry.add(database="Robert'); DROP TABLE")


@sqlite_installation
class TestTheNetworkHost:
    @pytest.fixture
    def host(self, runtime: Runtime, settings: Settings) -> tuple[TestClient, str]:
        """A host holding a second business added by its operator, with its code."""
        registry = BusinessRegistry(settings)
        entry = registry.add(setup_code_digest=setup_code_digest("ABCD-EFGH-JKLM"))
        own = registry.settings_for(entry)
        engine = create_database_engine(own)
        ensure_current(own, engine)
        engine.dispose()
        hosted = settings.model_copy(update={"deployment_mode": DeploymentMode.LAN_HOST})
        host_runtime = Runtime(
            settings=hosted,
            engine=runtime.engine,
            session_factory=runtime.session_factory,
            clock=runtime.clock,
            local_token=LOCAL_TOKEN,
        )
        client = TestClient(create_application(runtime=host_runtime))
        client.headers[LOCAL_HEADER] = LOCAL_TOKEN
        return client, entry.key

    def test_businesses_are_not_added_from_a_workstation(
        self, host: tuple[TestClient, str]
    ) -> None:
        client, _ = host
        with client:
            assert client.get(f"{API}/businesses").json()["can_add"] is False
            assert client.post(f"{API}/businesses").status_code == 403
            assert client.delete(f"{API}/businesses/{PRIMARY_KEY}").status_code == 403

    def test_businesses_are_deleted_and_restored_on_the_host_only(
        self, host: tuple[TestClient, str]
    ) -> None:
        client, _ = host
        with client:
            made = client.post(
                f"{API}/setup", json=SETUP_PAYLOAD, headers={BUSINESS_HEADER: PRIMARY_KEY}
            )
            assert made.status_code == 201, made.text
            first = sign_in(client, PRIMARY_KEY, "proprietor")
            response = client.post(f"{API}/business/deletion", json=FIRST_DELETION, headers=first)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "managed_on_host"
            assert client.get(f"{API}/businesses/deleted").json() == []
            restored = client.post(f"{API}/businesses/restore", json={"file": "any.zip"})
            assert restored.status_code == 403

    def test_a_business_added_on_the_host_is_set_up_with_its_own_code(
        self, host: tuple[TestClient, str]
    ) -> None:
        client, key = host
        headers = {BUSINESS_HEADER: key}
        with client:
            status = client.get(f"{API}/setup", headers=headers).json()
            assert status["setup_code_required"] is True
            wrong = client.post(
                f"{API}/setup", json={**SECOND, "setup_code": "AAAA-BBBB-CCCC"}, headers=headers
            )
            assert wrong.status_code == 401
            right = client.post(
                f"{API}/setup", json={**SECOND, "setup_code": "abcd efgh jklm"}, headers=headers
            )
            assert right.status_code == 201, right.text


HARBOUR_DELETION = {"password": "Provision9Admin", "confirm_name": "Harbour Hardware"}
FIRST_DELETION = {"password": "Provision9Admin", "confirm_name": "Nicholas Nickland Enterprise"}


def kept(settings: Settings) -> list[Path]:
    return sorted((settings.data_directory / "deleted-businesses").glob("*.zip"))


@sqlite_installation
class TestDeletion:
    def test_its_administrator_deletes_it_and_a_final_backup_is_kept(
        self, two_businesses: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        response = client.post(f"{API}/business/deletion", json=HARBOUR_DELETION, headers=second)
        assert response.status_code == 200, response.text
        (archive,) = kept(settings)
        assert response.json() == {"backup": archive.name}
        assert archive.name.startswith("harbour-hardware-")
        assert not (settings.data_directory / "businesses" / key).exists()
        listed = client.get(f"{API}/businesses").json()["businesses"]
        assert [item["key"] for item in listed] == [PRIMARY_KEY]
        gone = client.get(f"{API}/session/current", headers=second)
        assert gone.status_code == 404
        assert gone.json()["error"]["code"] == "business_unknown"
        (deleted,) = client.get(f"{API}/businesses/deleted").json()
        assert deleted["name"] == "Harbour Hardware"
        assert deleted["deleted_by"] == "H. Owner"
        assert deleted["file"] == archive.name

    def test_the_final_backup_records_its_own_deletion_and_ends_every_session(
        self, two_businesses: tuple[TestClient, str], settings: Settings, tmp_path: Path
    ) -> None:
        import sqlite3
        import zipfile

        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        client.post(f"{API}/business/deletion", json=HARBOUR_DELETION, headers=second)
        (archive,) = kept(settings)
        with zipfile.ZipFile(archive) as bundle:
            assert "deleted.json" in bundle.namelist()
            bundle.extract("database/nickland.db", tmp_path / "final")
        database = sqlite3.connect(tmp_path / "final" / "database" / "nickland.db")
        try:
            actions = {row[0] for row in database.execute("SELECT action FROM audit_events")}
            open_sessions = database.execute(
                "SELECT COUNT(*) FROM sessions WHERE revoked_at IS NULL"
            ).fetchone()[0]
        finally:
            database.close()
        assert "business_deleted" in actions
        assert open_sessions == 0

    def test_the_name_must_be_typed_and_the_password_given(
        self, two_businesses: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        for wrong, field in (
            ({**HARBOUR_DELETION, "confirm_name": "harbour hardware"}, "confirm_name"),
            ({**HARBOUR_DELETION, "password": "Not-The-Password-1"}, "password"),
        ):
            response = client.post(f"{API}/business/deletion", json=wrong, headers=second)
            assert response.status_code == 422, response.text
            assert response.json()["error"]["field"] == field
        assert client.get(f"{API}/session/current", headers=second).status_code == 200
        assert not kept(settings)

    def test_nothing_is_deleted_when_the_final_backup_fails(
        self,
        two_businesses: tuple[TestClient, str],
        settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nickland.application.services import retirement
        from nickland.domain.errors import ConflictError

        def refuse(*_: object, **__: object) -> Path:
            raise ConflictError("The final backup did not verify, so nothing was deleted.")

        monkeypatch.setattr(retirement, "take_final_backup", refuse)
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        response = client.post(f"{API}/business/deletion", json=HARBOUR_DELETION, headers=second)
        assert response.status_code == 409
        assert (settings.data_directory / "businesses" / key / "nickland.db").is_file()
        again = sign_in(client, key, "harbour")
        actions = [
            entry["action"] for entry in client.get(f"{API}/audit", headers=again).json()["items"]
        ]
        assert actions.index("business_deletion_failed") < actions.index("business_deleted")
        assert not kept(settings)

    def test_wrong_passwords_lock_the_account_as_at_sign_in(
        self, two_businesses: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        wrong = {**HARBOUR_DELETION, "password": "Not-The-Password-1"}
        for _ in range(settings.lockout_threshold):
            client.post(f"{API}/business/deletion", json=wrong, headers=second)
        refused = client.post(
            f"{API}/session",
            json={"username": "harbour", "password": "Provision9Admin"},
            headers={BUSINESS_HEADER: key},
        )
        assert refused.status_code == 423

    def test_only_an_administrator_may_delete_it(
        self, two_businesses: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        made = client.post(
            f"{API}/users",
            json={
                "username": "seller",
                "full_name": "A. Seller",
                "password": "Provision9Admin",
                "role_codes": ["sales_person"],
            },
            headers=second,
        )
        assert made.status_code == 201, made.text
        seller = sign_in(client, key, "seller")
        attempt = {**HARBOUR_DELETION}
        response = client.post(f"{API}/business/deletion", json=attempt, headers=seller)
        assert response.status_code == 403
        unsigned = client.post(
            f"{API}/business/deletion", json=attempt, headers={BUSINESS_HEADER: key}
        )
        assert unsigned.status_code == 401
        assert not kept(settings)

    def test_the_first_business_can_be_deleted_and_the_others_carry_on(
        self, two_businesses: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, key = two_businesses
        first = sign_in(client, PRIMARY_KEY, "proprietor")
        second = sign_in(client, key, "harbour")
        response = client.post(f"{API}/business/deletion", json=FIRST_DELETION, headers=first)
        assert response.status_code == 200, response.text
        listed = client.get(f"{API}/businesses").json()["businesses"]
        assert [(item["key"], item["name"]) for item in listed] == [(key, "Harbour Hardware")]
        assert not settings.attachment_directory.exists()
        assert client.get(f"{API}/session/current", headers=second).status_code == 200
        assert client.get(f"{API}/session/current", headers=first).status_code == 404
        # With one business left, a request need not name it.
        assert (
            client.get(f"{API}/business", headers={SESSION_HEADER: second[SESSION_HEADER]}).json()[
                "name"
            ]
            == "Harbour Hardware"
        )

    def test_deleting_the_last_business_leaves_a_new_one_to_set_up(
        self, provisioned_client: TestClient, settings: Settings
    ) -> None:
        first = sign_in(provisioned_client, PRIMARY_KEY, "proprietor")
        response = provisioned_client.post(
            f"{API}/business/deletion", json=FIRST_DELETION, headers=first
        )
        assert response.status_code == 200, response.text
        listed = provisioned_client.get(f"{API}/businesses").json()["businesses"]
        assert [(item["key"], item["setup_required"]) for item in listed] == [(PRIMARY_KEY, True)]
        assert provisioned_client.get(f"{API}/setup").json()["setup_required"] is True
        assert len(kept(settings)) == 1


@sqlite_installation
class TestRestoringADeletedBusiness:
    @pytest.fixture
    def deleted(self, two_businesses: tuple[TestClient, str]) -> tuple[TestClient, str]:
        client, key = two_businesses
        second = sign_in(client, key, "harbour")
        response = client.post(f"{API}/business/deletion", json=HARBOUR_DELETION, headers=second)
        assert response.status_code == 200, response.text
        return client, str(response.json()["backup"])

    def test_it_comes_back_with_its_own_users_and_records(
        self, deleted: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, file = deleted
        response = client.post(f"{API}/businesses/restore", json={"file": file})
        assert response.status_code == 201, response.text
        key = str(response.json()["key"])
        listed = client.get(f"{API}/businesses").json()["businesses"]
        assert (key, "Harbour Hardware") in [(item["key"], item["name"]) for item in listed]
        restored = sign_in(client, key, "harbour")
        assert client.get(f"{API}/business", headers=restored).json()["name"] == "Harbour Hardware"
        assert client.get(f"{API}/businesses/deleted").json() == []
        folder = settings.data_directory / "businesses" / key
        assert (folder / "backups" / file).is_file()
        trail = client.get(f"{API}/audit", headers=restored)
        assert trail.status_code == 200, trail.text
        assert {"business_deleted", "business_restored"} <= {
            entry["action"] for entry in trail.json()["items"]
        }

    def test_only_a_kept_final_backup_can_be_restored(
        self, deleted: tuple[TestClient, str], settings: Settings
    ) -> None:
        client, _ = deleted
        for file in ("missing.zip", "../businesses.json", "../../test.db"):
            response = client.post(f"{API}/businesses/restore", json={"file": file})
            assert response.status_code == 404, file
        listed = client.get(f"{API}/businesses").json()["businesses"]
        assert [item["key"] for item in listed] == [PRIMARY_KEY]

    def test_what_a_deletion_left_open_goes_at_the_next_start(
        self, runtime: Runtime, settings: Settings
    ) -> None:
        stray = settings.data_directory / "businesses" / "0badf00d"
        (stray / "attachments").mkdir(parents=True)
        (stray / "nickland.db").write_bytes(b"held open when deleted")
        with TestClient(create_application(runtime=runtime)):
            pass
        assert not stray.exists()
