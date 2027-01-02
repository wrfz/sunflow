"""E3/DC over Modbus TCP without an integration, against a dummy device."""

import time
from typing import Any

from dummy_inverter import DummyInverter
import pytest
from sunflow.config.models import Connection, DeviceConfig, SunflowConfig
from sunflow.devices.discovery import Snapshot
from sunflow.devices.profiles import ProfileLibrary
from sunflow.devices.resolver import preview
from sunflow.devices.site import derive_parameter
from sunflow.direct.codec import encode
from sunflow.direct.hub import DirectDevice, DirectHub, direct_device_id
from sunflow.direct.modbus import ModbusTcpClient

PROFILE_ID = "modbus/e3dc"
MAGIC = {40000: 0xE3DC}
# Exporting 2 kW with 4.2 kW of sun while the battery charges with 1.5 kW at 62 %
MAIN = {
    **{40067 + i: r for i, r in enumerate(encode(4200, "int32", word_order="little"))},
    **{40069 + i: r for i, r in enumerate(encode(1500, "int32", word_order="little"))},
    **{40073 + i: r for i, r in enumerate(encode(-2000, "int32", word_order="little"))},
    **{40075 + i: 0 for i in range(2)},
    40082: 62, 40101: 2500, 40102: 1700, 40103: 0,
}
# A second inverter with 800 W (negative at the device), a third string, firmware 2026_04
MORE = {
    **{40075 + i: r for i, r in enumerate(encode(-800, "int32", word_order="little"))},
    40103: 300,
    **{40207 + i: r for i, r in enumerate(encode(13800, "int32", word_order="little"))},
}


def values_of(library: ProfileLibrary, device: DirectDevice, snapshot: Snapshot) -> dict[str, Any]:
    """The roles with a value."""
    roles = preview(library.profiles[PROFILE_ID], snapshot, device.ha_device_id, {})
    return {r.role: r.value for r in roles if r.value is not None}


async def connected(library: ProfileLibrary, port: int) -> DirectHub:
    """Hub with the E3/DC, read once."""
    config = DeviceConfig(
        id="e3dc1", ha_device_id=direct_device_id("e3dc1"), profile=PROFILE_ID, profile_version=1, name="E3/DC",
        connection=Connection(host="127.0.0.1", port=port),
    )
    hub = DirectHub()
    await hub.sync(SunflowConfig(devices=[config]), library)
    await hub.poll()
    return hub


EMPTY = Snapshot(entries=[], devices=[], entities=[], states={}, energy_prefs=None)


@pytest.mark.parametrize(
    ("registers", "extra", "capacity"),
    [
        pytest.param({}, {}, None, id="older-firmware"),
        pytest.param({40207: 0, 40208: 0}, {}, None, id="capacity-only-zeros"),
        pytest.param(MORE, {"pv3_power": 300, "pv_ext_power": 800}, 13800, id="further-inverter-and-third-string"),
    ],
)
async def test_e3dc_is_read(
    library: ProfileLibrary, registers: dict[int, int], extra: dict[str, float], capacity: float | None
) -> None:
    """Signs fit; what a model or firmware lacks is neither an error nor an entity."""
    async with DummyInverter({**MAGIC, **MAIN, **registers}) as dummy:
        hub = await connected(library, dummy.port)
        device = hub.devices["e3dc1"]
        snapshot = hub.contribute(EMPTY)
        await hub.stop()

    assert device.error is None
    assert values_of(library, device, snapshot) == {
        "pv_power": 4200, "battery_power": 1500, "grid_power": -2000, "battery_soc": 62, "pv1_power": 2500, "pv2_power": 1700,
    } | extra
    assert {e["entity_id"] for e in snapshot.entities} == set(snapshot.states)
    assert derive_parameter(library.profiles[PROFILE_ID]["parameters"]["capacity_wh"], snapshot, device.ha_device_id) == capacity
    assert dummy.writes == []


@pytest.mark.parametrize(
    "registers",
    [pytest.param({}, id="refuses"), pytest.param({40000: 0x5375}, id="sunspec")],
)
async def test_other_protocol_gives_no_values(library: ProfileLibrary, registers: dict[int, int]) -> None:
    """Set to SunSpec, the values would be nonsense: none is taken, the error says what to change."""
    async with DummyInverter({**MAIN, **registers}) as dummy:
        hub = await connected(library, dummy.port)
        device = hub.devices["e3dc1"]
        wrong = (device.error, values_of(library, device, hub.contribute(EMPTY)))
        dummy.holding.update(MAGIC)
        await hub.poll()
        right = (device.error, values_of(library, device, hub.contribute(EMPTY))["pv_power"])
        await hub.stop()

    assert wrong == (library.profiles[PROFILE_ID]["connection"]["identify"]["hint"], {})
    assert right == (None, 4200)


async def test_refused_point_is_asked_again_after_a_restart(library: ProfileLibrary) -> None:
    """A firmware update brings the capacity: found once the device was away."""
    async with DummyInverter({**MAGIC, **MAIN}) as dummy:
        hub = await connected(library, dummy.port)
        device = hub.devices["e3dc1"]
        dummy.holding.update(MORE)
        await hub.poll()
        before = device.values["full_charge_energy"]
        port, device.transport.client.port = dummy.port, 1
        await device.transport.close()
        await hub.poll()
        silent = device.silent
        device.transport.client.port = port
        await hub.poll()
        await hub.stop()

    assert (before, silent, device.values["full_charge_energy"]) == (None, True, 13800)


async def test_further_inverter_stays_known_at_night(library: ProfileLibrary) -> None:
    """Once it produced, 0 W is a value like any other."""
    async with DummyInverter({**MAGIC, **MAIN, **MORE}) as dummy:
        hub = await connected(library, dummy.port)
        dummy.holding.update({40075: 0, 40076: 0})
        await hub.poll()
        values = values_of(library, hub.devices["e3dc1"], hub.contribute(EMPTY))
        await hub.stop()

    assert values["pv_ext_power"] == 0


async def test_requests_keep_their_distance() -> None:
    """A device that answers only so many requests a second is not asked faster."""
    async with DummyInverter({1: 5}) as dummy:
        client = ModbusTcpClient("127.0.0.1", dummy.port, 1, gap=0.05)
        start = time.monotonic()
        for _ in range(4):
            await client.read(1, 1)
        elapsed = time.monotonic() - start
        await client.close()

    assert elapsed >= 0.15
