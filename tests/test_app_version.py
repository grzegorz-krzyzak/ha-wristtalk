"""The watch app's version as its requests carry it (X-WT-App): an updated app shows on the watch's
device card and in its diagnostics, not the version it had when it was paired."""

# ruff: noqa: F811 - the fixtures `watch` and `pipeline` come from test_command
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.wristtalk.const import WATCH_APP

from .test_command import (  # the fixtures too: a paired watch and the fake pipeline
    END,
    SPEECH,
    FakePipeline,
    _chunk,
    pipeline,  # noqa: F401
    watch,  # noqa: F401
)


def _versions(hass: HomeAssistant, entry) -> tuple[str, str | None]:
    (subentry,) = entry.subentries.values()
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return subentry.data[WATCH_APP], device.sw_version


async def test_an_updated_app_shows_its_version(
    hass: HomeAssistant, entry, watch, pipeline: FakePipeline
) -> None:
    await _chunk(watch, "a1", 0, SPEECH + END, **{"X-WT-App": "1.7.2"})
    await hass.async_block_till_done()
    assert _versions(hass, entry) == ("1.7.2", "1.7.2")


async def test_no_reload_for_a_new_version(
    hass: HomeAssistant, entry, watch, pipeline: FakePipeline
) -> None:
    """A watch's data changed, not the set of watches: the integration keeps running."""
    runtime = entry.runtime_data
    await _chunk(watch, "a1", 0, SPEECH + END, **{"X-WT-App": "1.7.2"})
    await hass.async_block_till_done()
    assert entry.runtime_data is runtime


async def test_a_version_with_anything_else_is_cleaned(
    hass: HomeAssistant, entry, watch, pipeline: FakePipeline
) -> None:
    before = _versions(hass, entry)
    await _chunk(watch, "a1", 0, SPEECH + END, **{"X-WT-App": "<b>"})
    await hass.async_block_till_done()
    assert _versions(hass, entry) == before  # nothing left of it: kept as it was
    await _chunk(watch, "b2", 0, SPEECH + END, **{"X-WT-App": "1.8.0-beta"})
    await hass.async_block_till_done()
    assert _versions(hass, entry) == ("1.8.0", "1.8.0")
