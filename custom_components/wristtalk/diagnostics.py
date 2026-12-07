"""A watch's diagnostics: what the integration knows of it and its last commands with their timing -
for a bug report. Never the command's or the reply's text, the watch's identifier or its key."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.loader import async_get_integration

from . import WristTalkConfigEntry
from .const import (
    DOMAIN,
    PROTOCOL,
    WATCH_APP,
    WATCH_MODEL,
    WATCH_NEEDS_PAIRING,
    WATCH_PAIRED_AT,
)


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: WristTalkConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    subentry = next(
        (
            watch
            for watch in entry.subentries.values()
            if (DOMAIN, watch.unique_id or watch.subentry_id) in device.identifiers
        ),
        None,
    )
    if subentry is None:
        return {}
    satellite = entry.runtime_data.satellites.get(subentry.subentry_id)

    def state(entity_id: str | None) -> str | None:
        found = hass.states.get(entity_id) if entity_id else None
        return found.state if found is not None else None

    return {
        "integration": str((await async_get_integration(hass, DOMAIN)).version),
        "protocol": PROTOCOL,
        "watch": {
            "model": subentry.data.get(WATCH_MODEL),
            "app_version": subentry.data.get(WATCH_APP),
            "paired_at": subentry.data.get(WATCH_PAIRED_AT),
            "needs_pairing": bool(subentry.data.get(WATCH_NEEDS_PAIRING)),
            "pipeline": state(satellite.pipeline_entity_id) if satellite else None,
            "reply_voice_quality": state(satellite.speech_quality_entity_id)
            if satellite
            else None,
        },
        "last_commands": entry.runtime_data.sessions.last_commands(
            subentry.subentry_id
        ),
    }
