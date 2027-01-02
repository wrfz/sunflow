"""Tests for deleting the records, the settings or both."""

import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest
from sunflow.api import create_app
from sunflow.config.models import ControlSettings, DeviceConfig, SunflowConfig
from sunflow.config.store import ConfigStore
from sunflow.control.marker import TakeoverMarker
from sunflow.devices.device_test import RestoreMarker
from sunflow.reset import KEPT, RECORDS, SETTINGS, Scope, delete

BACKEND = Path(__file__).parents[1] / "backend" / "sunflow"
# Parts of an export, never files in the data directory
EXPORT_ONLY = {"plan.json", "heat_pump_diagnosis.json"}
# What the Supervisor keeps in the same directory
FOREIGN = "options.json"
COPIES = {"shadow.v16.db": "records", "config.json.bak": "settings", "config.v3.json": "settings"}


def _files(patterns: tuple[str, ...]) -> set[str]:
    return {p for p in patterns if "*" not in p and p != "plan_pictures"}


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """A data directory with every file Sunflow writes."""
    for name in {*_files(RECORDS), *_files(SETTINGS), *KEPT, *COPIES, FOREIGN}:
        (tmp_path / name).write_text("{}")
    (tmp_path / "plan_pictures").mkdir()
    (tmp_path / "plan_pictures" / "a.picture").write_text("x")
    return tmp_path


def test_every_stored_file_is_listed() -> None:
    """A new file in the data directory must be deleted with the records or the settings, or be kept on purpose."""
    named = {n for path in BACKEND.rglob("*.py") for n in re.findall(r"\"([a-z_]+\.(?:jsonl|json|db))\"", path.read_text())}
    assert named - EXPORT_ONLY - {*RECORDS, *SETTINGS, *KEPT} == set()


@pytest.mark.parametrize(
    ("scope", "left"),
    [
        pytest.param(Scope.RECORDS, {*_files(SETTINGS), "plan_pictures", "config.json.bak", "config.v3.json"}, id="records"),
        pytest.param(Scope.SETTINGS, {*_files(RECORDS), "shadow.v16.db"}, id="settings"),
        pytest.param(Scope.ALL, set(), id="all"),
    ],
)
def test_delete(data: Path, scope: Scope, left: set[str]) -> None:
    """Only the scope goes, with its backup copies; the write counters, the tokens and foreign files always stay."""
    assert delete(data, scope) == []
    assert {p.name for p in data.iterdir()} == {*left, *KEPT, FOREIGN}


def test_records_include_what_was_learned(data: Path) -> None:
    """Learned values kept with the settings go too; what gives a heat pump back stays."""
    (data / "config.json").write_text(json.dumps({"devices": [{"id": "a", "parameters": {"min_soc": 10}, "learned": {"capacity_wh": 9000}}]}))
    (data / "heat_pump_state.json").write_text(json.dumps({"format": 1, "devices": {"hp": {"curve": {}, "correction": 1.0, "guard": {"off": True}}}}))

    delete(data, Scope.RECORDS)

    assert json.loads((data / "config.json").read_text()) == {"devices": [{"id": "a", "parameters": {"min_soc": 10}}]}
    assert json.loads((data / "heat_pump_state.json").read_text()) == {"format": 1, "devices": {"hp": {"guard": {"off": True}}}}


class Controller:
    """A controller whose battery takes the handing back or not."""

    vehicles = None

    def __init__(self, marker: TakeoverMarker, answers: bool) -> None:
        """answers: whether the device can be given back."""
        self.marker, self.answers = marker, answers

    async def hand_back_device(self, device: DeviceConfig) -> str | None:
        """Forget the device once it was given back."""
        {True: self.marker.clear, False: lambda _: None}[self.answers](device.id)
        return None


@pytest.fixture
def app_of(tmp_path: Path) -> object:
    """Build the App with a battery under control."""

    def build(answers: bool) -> tuple[TestClient, Mock, ConfigStore]:
        app = create_app()
        app.state.settings = SimpleNamespace(data_dir=tmp_path)
        app.state.store = ConfigStore(tmp_path)
        battery = DeviceConfig(id="bat", ha_device_id="h", profile="solax_modbus/sofar", profile_version=1, name="Speicher", flow_active=True)
        app.state.store.save(SunflowConfig(devices=[battery], control=ControlSettings(enabled=True)))
        marker = TakeoverMarker(tmp_path)
        marker.set("bat", "Self Use")
        app.state.controller = Controller(marker, answers)
        flow = SimpleNamespace(hand_back_all=AsyncMock(), fallback_calls=Mock(return_value=[]))
        app.state.runner = SimpleNamespace(heat_pump=SimpleNamespace(flow=flow))
        app.state.restore_marker = RestoreMarker(tmp_path)
        app.state.device_tests = {}
        app.state.stop = Mock()
        return TestClient(app), app.state.stop, app.state.store

    return build


@pytest.mark.parametrize(
    ("scope", "sentence", "status"),
    [
        pytest.param("all", "Ich lösche alle Daten und Einstellungen", 200, id="exact"),
        pytest.param("all", " ich  lösche alle daten und einstellungen. ", 200, id="capitals-and-spaces-do-not-matter"),
        pytest.param("all", "Ich lösche alle Einstellungen", 422, id="sentence-of-another-button"),
        pytest.param("all", "ja", 422, id="wrong"),
        pytest.param("records", "", 422, id="empty"),
    ],
)
def test_sentence(app_of: object, scope: str, sentence: str, status: int) -> None:
    """Without the right sentence nothing stops and nothing is switched off."""
    client, stop, store = app_of(True)

    assert client.post("/api/v1/reset", json={"scope": scope, "sentence": sentence}).status_code == status

    assert stop.called is (status == 200)
    assert store.load().control.enabled is (status != 200)


@pytest.mark.parametrize(
    ("scope", "answers", "force", "deleting", "controls"),
    [
        pytest.param("settings", True, False, True, False, id="given-back"),
        pytest.param("settings", False, False, False, False, id="not-given-back"),
        pytest.param("settings", False, True, True, False, id="not-given-back-but-wanted"),
        pytest.param("records", False, False, True, True, id="records-leave-the-control-alone"),
    ],
)
def test_devices_are_given_back_first(app_of: object, scope: str, answers: bool, force: bool, deleting: bool, controls: bool) -> None:
    """With the settings Sunflow would forget how to give a device back: it stays until that is done."""
    client, stop, store = app_of(answers)
    sentence = client.get("/api/v1/reset").json()["sentences"][scope]

    result = client.post("/api/v1/reset", json={"scope": scope, "sentence": sentence, "force": force}).json()

    assert (result["deleting"], stop.called) == (deleting, deleting)
    assert result["not_given_back"] == ([] if deleting else ["Speicher"])
    config = store.load()
    assert (config.control.enabled, config.devices[0].flow_active) == (controls, controls)
