"""Delete the records, the settings or both, after the user typed the sentence for it."""

from datetime import UTC, datetime
import logging
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from sunflow.config.changes import changed_by
from sunflow.control.marker import TakeoverMarker
from sunflow.i18n import t
from sunflow.reset import SENTENCES, Scope, same_sentence

_LOGGER = logging.getLogger(__name__)
router = APIRouter()

# Tells the UI that the new process answers
BOOT = uuid4().hex


class Reset(BaseModel):
    """What to delete, with the sentence typed by the user; force: also while a device could not be given back."""

    scope: Scope
    sentence: str
    force: bool = False


@router.get("/reset")
async def get_reset(request: Request) -> dict[str, Any]:
    """The sentence to type for each scope, and the running process."""
    return {
        "boot": BOOT,
        "available": getattr(request.app.state, "stop", None) is not None,
        "sentences": {scope.value: t(sentence) for scope, sentence in SENTENCES.items()},
    }


async def _not_given_back(request: Request) -> list[str]:
    """Switch the control off and give everything back; the names of what Sunflow still holds."""
    state = request.app.state
    config = state.store.load()
    config.control.enabled = False
    for device in [*config.devices, *config.disabled_devices]:
        device.flow_active = False
    state.store.save(config)

    now = datetime.now(UTC)
    for device in [*config.devices, *config.disabled_devices]:
        await state.controller.hand_back_device(device)
    flow = getattr(state.runner.heat_pump, "flow", None)
    if flow is not None:
        await flow.hand_back_all(now)

    names = {d.id: d.name for d in [*config.devices, *config.disabled_devices]} | {v.id: v.name for v in config.vehicles}
    data_dir = state.settings.data_dir
    held = {i for name in ("control_active.json", "pv_limits.json", "phase_modes.json") for i in TakeoverMarker(data_dir, name).get()}
    if state.controller.vehicles is not None:
        held |= set(state.controller.vehicles.limited())
    # Of a device removed earlier nothing can be given back any more
    left = [names[i] for i in sorted(held) if i in names]
    if flow is not None and flow.fallback_calls(now):
        left.append(t("Wärmepumpe"))
    if state.restore_marker.get() is not None:
        left.append(t("Gerätetest"))
    return left


@router.post("/reset")
async def reset(request: Request, body: Reset) -> dict[str, Any]:
    """Stop, delete and start again; without the settings gone the devices are given back first."""
    state = request.app.state
    if changed_by.get() != "user":
        raise HTTPException(status_code=403, detail="Only the user can delete")
    if not same_sentence(body.sentence, t(SENTENCES[body.scope])):
        raise HTTPException(status_code=422, detail=t("Der Satz stimmt nicht. Es wurde nichts gelöscht."))
    if (stop := getattr(state, "stop", None)) is None:
        raise HTTPException(status_code=501, detail="Not started as the App")
    if any(not task.done() for _, task in state.device_tests.values()):
        raise HTTPException(status_code=409, detail=t("Gerade läuft ein Gerätetest. Es wurde nichts gelöscht."))
    if body.scope is not Scope.RECORDS and (left := await _not_given_back(request)):
        _LOGGER.warning("Deleting the settings: not given back yet: %s", ", ".join(left))
        if not body.force:
            return {"deleting": False, "boot": BOOT, "not_given_back": left}
    state.reset = body.scope
    stop()
    return {"deleting": True, "boot": BOOT, "not_given_back": []}
