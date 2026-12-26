"""Publication lists kept on disk between sessions. A "session" here is a new Catalog on the same folder."""
import json
import threading
from pathlib import Path

import pytest

from siemens_docs_mcp.catalog import _MAP_KEYS, Catalog, CatalogError, Resolved
from siemens_docs_mcp.client import FluidtopicsError
from siemens_docs_mcp.server import _cache_folder
from siemens_docs_mcp.store import MapStore, default_cache_dir
from tests.conftest import IOX_HOST, TIA_HOST, FakeClient, make_map

DAY = 86400


class Sessions:
    """Starts sessions that share a cache folder and a wall clock."""

    def __init__(self, folder: Path, client: FakeClient) -> None:
        self.folder, self.client, self.now = folder, client, 1_000_000.0

    def store(self) -> MapStore:
        return MapStore(self.folder, clock=lambda: self.now)

    def start(self) -> Catalog:
        return Catalog([TIA_HOST], lambda host: self.client, store=self.store())

    @property
    def file(self) -> Path:
        return self.folder / f"catalog-{TIA_HOST}.json"


@pytest.fixture
def sessions(tmp_path, fake_tia):
    return Sessions(tmp_path / "cache", fake_tia)


def wait_for_refresh(catalog):
    catalog._refreshing[TIA_HOST].join(5)


def test_second_session_does_not_download(sessions, fake_tia):
    first = sessions.start()
    sessions.now += DAY
    second = sessions.start()
    assert first.maps(TIA_HOST) == second.maps(TIA_HOST)
    assert second.version_labels(TIA_HOST, "v21") == first.version_labels(TIA_HOST, "v21")
    assert fake_tia.list_maps_calls == 1
    assert second._refreshing == {}


def test_only_used_metadata_is_saved(sessions, fake_tia):
    fake_tia.maps[0]["metadata"].append({"key": "Description", "label": "Description", "values": ["long text"]})
    sessions.start().maps(TIA_HOST)
    saved = json.loads(sessions.file.read_text(encoding="utf-8"))
    assert {m["key"] for raw in saved["maps"] for m in raw["metadata"]} <= set(_MAP_KEYS)
    assert [p.name for p in sessions.folder.iterdir()] == [sessions.file.name]  # no temporary file left


def test_older_list_answers_while_a_new_one_downloads(sessions, fake_tia, monkeypatch):
    sessions.start().maps(TIA_HOST)
    sessions.now += DAY + 1
    fake_tia.maps.append(make_map("new", "New manual"))
    release, download = threading.Event(), fake_tia.list_maps
    monkeypatch.setattr(fake_tia, "list_maps", lambda: release.wait(5) and download())

    current = sessions.start()
    assert "new" not in current.maps(TIA_HOST)  # returned although the download is still blocked
    release.set()
    wait_for_refresh(current)
    assert "new" not in current.maps(TIA_HOST)  # one session keeps one list
    assert "new" in sessions.start().maps(TIA_HOST)
    assert fake_tia.list_maps_calls == 2


def test_failed_background_download_keeps_the_old_list(sessions, fake_tia, monkeypatch):
    old = sessions.start().maps(TIA_HOST)
    sessions.now += DAY + 1

    def fail():
        raise FluidtopicsError(503, "down")

    monkeypatch.setattr(fake_tia, "list_maps", fail)
    current = sessions.start()
    assert current.maps(TIA_HOST) == old
    wait_for_refresh(current)
    assert sessions.start().maps(TIA_HOST) == old


def test_list_older_than_a_week_is_not_used(sessions, fake_tia):
    sessions.start().maps(TIA_HOST)
    sessions.now += 7 * DAY + 1
    fake_tia.maps.append(make_map("new", "New manual"))
    assert "new" in sessions.start().maps(TIA_HOST)


@pytest.mark.parametrize("lookup", [
    lambda c: c.resolve("tia:new/topic"),
    lambda c: c.resolve(f"https://{TIA_HOST}/r/new/topic"),
    lambda c: c.resolve(f"https://{TIA_HOST}/r/en-us/new"),
    lambda c: c.version_labels(TIA_HOST, "V99"),
    lambda c: c.product_labels(TIA_HOST, "New product"),
    lambda c: c.canonical_locale(TIA_HOST, "fr-FR"),
    lambda c: c.filter(TIA_HOST, product="New product", version="V99", locale="fr-FR")[0],
])
def test_missing_value_fetches_a_current_list(sessions, fake_tia, lookup):
    sessions.start().maps(TIA_HOST)
    fake_tia.maps.append(
        make_map("new", "New manual", product="New product", version="V99", locale="fr-FR", pretty="en-us/new")
    )
    assert lookup(sessions.start())
    assert fake_tia.list_maps_calls == 2


def test_wrong_value_downloads_only_once_per_session(sessions, fake_tia):
    sessions.start().maps(TIA_HOST)
    current = sessions.start()
    for _ in range(3):
        with pytest.raises(CatalogError, match="Unknown version"):
            current.version_labels(TIA_HOST, "V99")
    assert fake_tia.list_maps_calls == 2


def test_missing_value_uses_the_background_download(sessions, fake_tia):
    sessions.start().maps(TIA_HOST)
    sessions.now += DAY + 1
    fake_tia.maps.append(make_map("new", "New manual"))
    assert sessions.start().resolve("tia:new") == Resolved(TIA_HOST, "new", None)
    assert fake_tia.list_maps_calls == 2


def test_removed_publication_leaves_the_list(sessions, fake_tia, monkeypatch):
    sessions.start().maps(TIA_HOST)
    fake_tia.maps = [m for m in fake_tia.maps if m["id"] != "tia2"]

    def gone(map_id):
        raise FluidtopicsError(404, "not found")

    monkeypatch.setattr(fake_tia, "get_pages", gone)
    current = sessions.start()
    assert "tia2" in current.maps(TIA_HOST)
    with pytest.raises(CatalogError, match="tia2 is no longer on.*list_publications"):
        current.toc(TIA_HOST, "tia2")
    assert "tia2" not in current.maps(TIA_HOST)


@pytest.mark.parametrize("content", [
    "", "{broken", "[]", "{}", '{"saved_at": "x", "keys": [], "maps": []}', '{"saved_at": 1, "keys": [], "maps": []}',
])
def test_unusable_file_is_replaced(sessions, fake_tia, content):
    sessions.start().maps(TIA_HOST)
    sessions.file.write_text(content, encoding="utf-8")
    assert "tia2" in sessions.start().maps(TIA_HOST)
    assert fake_tia.list_maps_calls == 2
    assert sessions.store().load(TIA_HOST, _MAP_KEYS) is not None


def test_file_from_the_future_is_ignored(sessions):
    sessions.start().maps(TIA_HOST)
    sessions.now -= 60
    assert sessions.store().load(TIA_HOST, _MAP_KEYS) is None


def test_unwritable_folder_does_not_break_the_tools(sessions, fake_tia):
    sessions.folder.write_text("a file where the folder should be")
    assert "tia2" in sessions.start().maps(TIA_HOST)


def test_failed_save_leaves_no_temporary_file(sessions, monkeypatch):
    def fail(*args):
        raise PermissionError("in use")

    monkeypatch.setattr("siemens_docs_mcp.store.os.replace", fail)
    assert "tia2" in sessions.start().maps(TIA_HOST)
    assert list(sessions.folder.iterdir()) == []


def test_empty_list_is_not_saved(sessions, fake_tia):
    fake_tia.maps = []
    sessions.start().maps(TIA_HOST)
    assert not sessions.file.exists()


def test_each_host_has_its_own_file(tmp_path):
    store = MapStore(tmp_path)
    for host in (TIA_HOST, IOX_HOST, "docs.example.com:8080"):
        store.save(host, _MAP_KEYS, [{"id": host}])
    assert store.load("docs.example.com:8080", _MAP_KEYS).maps == [{"id": "docs.example.com:8080"}]
    assert len(list(tmp_path.iterdir())) == 3
    assert not any(":" in p.name for p in tmp_path.iterdir())  # not allowed in Windows file names


def test_default_cache_dir(monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: Path("/home/me"))
    assert default_cache_dir({"LOCALAPPDATA": "/local"}, "win32") == Path("/local/siemens-docs-mcp")
    assert default_cache_dir({}, "win32") == Path("/home/me/AppData/Local/siemens-docs-mcp")
    assert default_cache_dir({}, "darwin") == Path("/home/me/Library/Caches/siemens-docs-mcp")
    assert default_cache_dir({"XDG_CACHE_HOME": "/xdg"}, "linux") == Path("/xdg/siemens-docs-mcp")
    assert default_cache_dir({}, "linux") == Path("/home/me/.cache/siemens-docs-mcp")


def test_cache_dir_setting(tmp_path):
    MapStore(_cache_folder({"SIEMENS_DOCS_CACHE_DIR": f" {tmp_path} "})).save(TIA_HOST, _MAP_KEYS, [{"id": "a"}])
    assert (tmp_path / f"catalog-{TIA_HOST}.json").exists()


def test_no_home_folder_means_no_saved_lists(monkeypatch):
    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", no_home)
    assert _cache_folder({}) is None
