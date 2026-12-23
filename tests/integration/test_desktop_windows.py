"""The desktop host's windows, ADR-0011: the first window, and a window of its own for
another business, opened when the page asks the host through the window's bridge.

The window component is replaced by a stand-in that records the windows asked for; the
local service behind them is the real one.
"""

from __future__ import annotations

import base64
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from nickland.desktop import host
from nickland.desktop.host import WINDOW_TITLE, WindowBridge
from nickland.interface.dependencies import LOCAL_HEADER
from nickland.platform.businesses import BusinessRegistry
from nickland.platform.config import Environment, Settings


class _Event:
    def __init__(self) -> None:
        self.handlers: list[Callable[[], None]] = []

    def __iadd__(self, handler: Callable[[], None]) -> _Event:
        self.handlers.append(handler)
        return self


class _Window:
    def __init__(self, title: str, url: str, js_api: WindowBridge) -> None:
        self.title = title
        self.url = url
        self.js_api = js_api
        self.events = types.SimpleNamespace(loaded=_Event())
        self.scripts: list[str] = []

    def evaluate_js(self, script: str) -> None:
        self.scripts.append(script)

    @property
    def query(self) -> dict[str, list[str]]:
        return parse_qs(urlparse(self.url).query)


class _WindowComponent:
    """Stands in for pywebview: records each window and runs a scenario on start."""

    def __init__(self, scenario: Callable[[list[_Window]], None]) -> None:
        self.windows: list[_Window] = []
        self._scenario = scenario

    def module(self) -> types.ModuleType:
        module = types.ModuleType("webview")
        module.create_window = self._create_window  # type: ignore[attr-defined]
        module.start = lambda **_: self._scenario(self.windows)  # type: ignore[attr-defined]
        return module

    def _create_window(self, title: str, *, url: str, js_api: WindowBridge, **_: Any) -> _Window:
        window = _Window(title, url, js_api)
        self.windows.append(window)
        return window


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = Settings(environment=Environment.TEST, data_directory=tmp_path / "data")
    settings.ensure_directories()
    monkeypatch.setattr(host, "get_settings", lambda: settings)
    monkeypatch.setattr(host, "configure_logging", lambda **_: None)
    return settings


def _run(monkeypatch: pytest.MonkeyPatch, scenario: Callable[[list[_Window]], None]) -> None:
    component = _WindowComponent(scenario)
    monkeypatch.setitem(sys.modules, "webview", component.module())
    assert host.run() == 0


class TestTheFirstWindow:
    def test_it_opens_on_the_list_of_businesses_and_receives_its_token(
        self, installation: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        def scenario(windows: list[_Window]) -> None:
            (window,) = windows
            token = window.js_api.local_token()
            seen.update(title=window.title, query=window.query, url=window.url, token=token)
            for handler in window.events.loaded.handlers:
                handler()
            seen["scripts"] = window.scripts
            origin = window.url.split("/?")[0]
            seen["listed"] = httpx.get(
                f"{origin}/api/v1/businesses", headers={LOCAL_HEADER: token}
            ).status_code
            seen["refused"] = httpx.get(f"{origin}/api/v1/businesses").status_code

        _run(monkeypatch, scenario)
        assert seen["title"] == WINDOW_TITLE
        assert seen["query"] == {"shell": ["desktop"]}
        assert seen["token"] not in seen["url"]
        assert any(seen["token"] in script for script in seen["scripts"])
        assert seen["listed"] == 200
        assert seen["refused"] == 401


class TestAWindowForAnotherBusiness:
    def test_the_page_opens_a_business_in_a_window_of_its_own(
        self, installation: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        added = BusinessRegistry(installation).add()
        seen: dict[str, Any] = {}

        def scenario(windows: list[_Window]) -> None:
            first = windows[0]
            seen["opened"] = first.js_api.open_business(added.key, "Beta Stores")
            seen["count"] = len(windows)
            second = windows[-1]
            seen.update(
                title=second.title,
                query=second.query,
                same_token=second.js_api.local_token() == first.js_api.local_token(),
                loaded=len(second.events.loaded.handlers),
            )
            seen["from_second"] = second.js_api.open_business("main", "Alpha Traders")
            seen["third"] = windows[-1].query

        _run(monkeypatch, scenario)
        assert seen["opened"] is True
        assert seen["count"] == 2
        assert seen["title"] == f"Beta Stores - {WINDOW_TITLE}"
        assert seen["query"] == {"shell": ["desktop"], "business": [added.key]}
        assert seen["same_token"] is True
        assert seen["loaded"] == 1
        assert seen["from_second"] is True
        assert seen["third"] == {"shell": ["desktop"], "business": ["main"]}

    @pytest.mark.parametrize("key", ["", "../main", "Main", "a b", "x" * 33, None, 7])
    def test_a_key_that_names_no_business_opens_nothing(
        self, key: Any, installation: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        def scenario(windows: list[_Window]) -> None:
            seen["opened"] = windows[0].js_api.open_business(key, "Name")
            seen["count"] = len(windows)

        _run(monkeypatch, scenario)
        assert seen == {"opened": False, "count": 1}

    def test_a_long_name_is_cut_short_in_the_title(
        self, installation: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, str] = {}

        def scenario(windows: list[_Window]) -> None:
            windows[0].js_api.open_business("main", "N" * 500)
            seen["title"] = windows[-1].title

        _run(monkeypatch, scenario)
        assert seen["title"] == "N" * 120 + f" - {WINDOW_TITLE}"


def test_a_bridge_without_a_window_opener_opens_nothing() -> None:
    assert WindowBridge("token").open_business("main", "Alpha") is False


class TestDocuments:
    """A document the window produced is written to one folder and opened by the system."""

    def test_the_document_is_written_and_handed_over(self, tmp_path: Path) -> None:
        opened: list[Path] = []
        bridge = host.DocumentBridge(tmp_path / "documents", opened.append)
        path = bridge.open_document("QTN-2026-0004.pdf", base64.b64encode(b"%PDF-1.7").decode())
        assert opened == [Path(path)]
        assert Path(path).read_bytes() == b"%PDF-1.7"
        assert Path(path).parent == tmp_path / "documents"

    def test_the_name_cannot_lead_out_of_the_folder(self, tmp_path: Path) -> None:
        opened: list[Path] = []
        bridge = host.DocumentBridge(tmp_path / "documents", opened.append)
        path = Path(bridge.open_document("../../etc/pass:wd", base64.b64encode(b"x").decode()))
        assert path.parent == tmp_path / "documents"
        assert path.name == "pass wd.pdf"

    def test_an_export_keeps_its_kind_and_anything_else_becomes_a_pdf(self, tmp_path: Path) -> None:
        bridge = host.DocumentBridge(tmp_path / "documents", lambda path: None)
        content = base64.b64encode(b"a,b").decode()
        assert bridge.open_document("Sales 2026-12.csv", content).endswith("Sales 2026-12.csv")
        assert bridge.open_document("run.exe", content).endswith("run.exe.pdf")

    def test_a_name_held_open_by_a_viewer_is_written_beside_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Windows locks a PDF its viewer has open: the next preview gets a free name."""
        bridge = host.DocumentBridge(tmp_path / "documents", lambda path: None)
        content = base64.b64encode(b"%PDF-1.7").decode()
        first = Path(bridge.open_document("document.pdf", content))
        locked = {first}
        real = Path.write_bytes

        def write_bytes(path: Path, data: bytes) -> int:
            if path in locked:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, data)

        monkeypatch.setattr(Path, "write_bytes", write_bytes)
        second = Path(bridge.open_document("document.pdf", content))
        assert second.name == "document (2).pdf"
        assert second.read_bytes() == b"%PDF-1.7"

    def test_what_is_not_a_document_is_refused(self, tmp_path: Path) -> None:
        opened: list[Path] = []
        bridge = host.DocumentBridge(tmp_path / "documents", opened.append)
        with pytest.raises(ValueError):
            bridge.open_document("a.pdf", "not base64!")
        with pytest.raises(ValueError):
            bridge.open_document("a.pdf", "")
        assert opened == []

    def test_every_window_can_open_a_document(self) -> None:
        assert callable(WindowBridge("token").open_document)
