"""Delete what Sunflow stored: its records, its settings or both.

The running App keeps much of it in memory and would write it back, so the files go after it has stopped;
a new process then starts in its place (__main__).
"""

from enum import StrEnum
import json
import logging
from pathlib import Path
import shutil
from typing import Any

from sunflow.i18n import N_
from sunflow.log_state import load_json, save_json

_LOGGER = logging.getLogger(__name__)


class Scope(StrEnum):
    """What is deleted."""

    RECORDS = "records"
    SETTINGS = "settings"
    ALL = "all"


# Typed by the user before anything is deleted
SENTENCES = {
    Scope.RECORDS: N_("Ich lösche alle Aufzeichnungen"),
    Scope.SETTINGS: N_("Ich lösche alle Einstellungen"),
    Scope.ALL: N_("Ich lösche alle Daten und Einstellungen"),
}

# Measured, learned and logged, with the copies made before updates
RECORDS = (
    "shadow.db", "shadow.db-wal", "shadow.db-shm", "shadow.db-journal", "shadow.v*.db", "shadow.v*.db.tmp",
    "string_energy.json", "vehicle_soc.json", "chargers.json", "energy_charts.json", "legionella.json", "control_log.jsonl",
)
# Entered or chosen, what belongs to it, and the state of the devices that go with it
SETTINGS = (
    "config.json", "config.json.bak", "config.tmp", "config.v*.json", "settings_log.jsonl", "one_time_loads.json",
    "site_history.json", "site_shading.json", "site_climate.json", "plan_pictures", "mcp_key.json", "mcp_token", "catalog_key.json",
    "control_active.json", "pv_limits.json", "phase_modes.json", "device_test_active.json", "heat_pump_state.json",
    "vehicle_commands.json", "vehicle_limits.json",
)
# Never deleted: the write counters protect the memory of the devices, the tokens connect Home Assistant and the EEBUS App
KEPT = ("eeprom_writes.json", "integration_token", "eebus_token")

PATTERNS = {Scope.RECORDS: RECORDS, Scope.SETTINGS: SETTINGS, Scope.ALL: RECORDS + SETTINGS}
# Learned parts of a heat pump's state; the rest says what Sunflow set on it and is needed to give it back
HEAT_PUMP_LEARNED = ("curve", "learned", "correction", "corrections", "learn_since")


def same_sentence(typed: str, expected: str) -> bool:
    """Capitals, spaces and a final period do not matter, the words do."""
    return " ".join(typed.split()).rstrip(" .").casefold() == expected.casefold()


def delete(data_dir: Path, scope: Scope) -> list[str]:
    """Delete the files of the scope; returns those that could not be deleted."""
    failed = []
    for path in sorted({p for pattern in PATTERNS[scope] for p in data_dir.glob(pattern)}):
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as err:
            _LOGGER.error("%s not deleted: %s", path.name, err)
            failed.append(path.name)
    if scope is Scope.RECORDS:
        _forget_learned(data_dir)
    _LOGGER.warning("Deleted on the user's request: %s", scope.value)
    return failed


def _forget_learned(data_dir: Path) -> None:
    """What was learned but is kept with the settings or the state of a device."""
    for name, sections, learned in (
        ("config.json", ("devices", "disabled_devices"), ("learned",)),
        ("heat_pump_state.json", ("devices",), HEAT_PUMP_LEARNED),
    ):
        path = data_dir / name
        if not path.exists():
            continue
        data: Any = load_json(path, None)
        if not isinstance(data, dict):
            continue
        before = json.dumps(data)
        for section in sections:
            entries = data.get(section) or []
            for entry in entries.values() if isinstance(entries, dict) else entries:
                if isinstance(entry, dict):
                    for key in learned:
                        entry.pop(key, None)
        if json.dumps(data) != before:
            save_json(path, data)
