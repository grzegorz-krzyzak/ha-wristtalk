"""A watch's diagnostics: what the integration knows of it and its last commands with their timing -
never the command's text, the reply, the watch's identifier or its key."""

# ruff: noqa: F811 - the fixtures `watch` and `pipeline` come from test_command
from __future__ import annotations

import json

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)

from .test_command import (  # the fixtures too: a paired watch and the fake pipeline
    END,
    SPEECH,
    FakePipeline,
    _chunk,
    pipeline,  # noqa: F401
    watch,  # noqa: F401
)
from .test_pairing import HEADERS, WATCH


@pytest.fixture
async def diagnostics_on(hass: HomeAssistant, entry) -> None:
    """Before the watch's client: Home Assistant's routes are fixed once a client exists."""
    assert await async_setup_component(hass, "diagnostics", {})


async def _diagnostics(hass: HomeAssistant, hass_client, entry) -> dict:
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return await get_diagnostics_for_device(hass, hass_client, entry, device)


@pytest.mark.usefixtures("diagnostics_on")
async def test_the_watch_and_its_last_commands(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    await _chunk(watch, "a1", 0, b"", **{"X-WT-Ms": "3"})
    await _chunk(watch, "a1", 0, SPEECH + END, **{"X-WT-Ms": "1100"})
    reply = await watch["client"].post(
        "/api/wristtalk/v1/reply/a1", headers=watch["headers"]
    )
    assert reply.status == 200
    pipeline.errors = ["stt-no-text-recognized"]
    await _chunk(watch, "b2", 0, END)  # an older app: no timing

    data = await _diagnostics(hass, hass_client, entry)
    assert data["protocol"] == 7
    assert data["integration"]
    assert data["watch"]["model"] == WATCH["model"]
    assert data["watch"]["app_version"] == HEADERS["X-WT-App"]  # its requests' version
    assert data["watch"]["needs_pairing"] is False
    assert data["watch"]["paired_at"]
    assert data["watch"]["pipeline"] is not None
    assert data["watch"]["reply_voice_quality"] == "balanced"
    newest, older = data["last_commands"]
    assert (newest["session"], newest["outcome"], newest["requests"]) == (
        "b2",
        "nothing",
        [],
    )
    assert (older["session"], older["outcome"], older["error"]) == ("a1", "done", None)
    assert [r["request"] for r in older["requests"]] == ["start", "chunk"]
    # Nothing private: no command or reply text, no watch identifier, no key
    text = json.dumps(data)
    for private in (pipeline.heard, pipeline.reply, WATCH["unique_id"], "key"):
        assert private not in text


@pytest.mark.usefixtures("diagnostics_on")
async def test_at_most_ten_commands_newest_first(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    for i in range(12):
        await _chunk(watch, f"c{i:x}", 0, SPEECH + END)
    data = await _diagnostics(hass, hass_client, entry)
    assert [c["session"] for c in data["last_commands"]] == [
        f"c{i:x}" for i in range(11, 1, -1)
    ]


@pytest.mark.usefixtures("diagnostics_on")
async def test_a_cancelled_command(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    await _chunk(watch, "a1", 0, SPEECH)
    await watch["client"].post("/api/wristtalk/v1/cancel/a1", headers=watch["headers"])
    await hass.async_block_till_done()
    data = await _diagnostics(hass, hass_client, entry)
    ((command),) = data["last_commands"]
    assert command["outcome"] == "cancelled"


@pytest.mark.usefixtures("diagnostics_on")
async def test_the_integration_s_diagnostics_hold_every_watch(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    """The integration's own "Download diagnostics" (its menu): not an empty file."""
    await _chunk(watch, "a1", 0, SPEECH + END, **{"X-WT-Ms": "1100"})
    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert data["protocol"] == 7
    assert data["integration"]
    ((one),) = data["watches"]
    device = await _diagnostics(hass, hass_client, entry)
    assert (one["watch"], one["last_commands"]) == (
        device["watch"],
        device["last_commands"],
    )
    assert one["watch"]["model"] == WATCH["model"]
    assert [c["session"] for c in one["last_commands"]] == ["a1"]
    text = json.dumps(data)
    for private in (pipeline.heard, pipeline.reply, WATCH["unique_id"], "key"):
        assert private not in text
