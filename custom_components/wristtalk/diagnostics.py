"""Diagnostics for a bug report: of one watch (its device), or of the integration with every watch.
What the integration knows of a watch and its last commands with their timing - never the command's
or the reply's text, the watch's identifier, its name or its key."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.loader import async_get_integration

from . import WristTalkConfigEntry
from .const import (
    DOMAIN,
    PROTOCOL,
    SUBENTRY_WATCH,
    WATCH_APP,
    WATCH_MODEL,
    WATCH_NEEDS_PAIRING,
    WATCH_PAIRED_AT,
)


async def _integration(hass: HomeAssistant) -> dict[str, Any]:
    return {
        "integration": str((await async_get_integration(hass, DOMAIN)).version),
        "protocol": PROTOCOL,
    }


def _watch(
    hass: HomeAssistant, entry: WristTalkConfigEntry, subentry: ConfigSubentry
) -> dict[str, Any]:
    satellite = entry.runtime_data.satellites.get(subentry.subentry_id)

    def state(entity_id: str | None) -> str | None:
        found = hass.states.get(entity_id) if entity_id else None
        return found.state if found is not None else None

    return {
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


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WristTalkConfigEntry
) -> dict[str, Any]:
    """The integration with each of its watches, in the order they were added."""
    return {
        **await _integration(hass),
        "watches": [
            _watch(hass, entry, subentry)
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_WATCH
        ],
    }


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
    return {**await _integration(hass), **_watch(hass, entry, subentry)}
