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
from tests.e2e.conftest import API, LOCAL_TOKEN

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
