"""A watch's diagnostics: what the integration knows of it and its last commands with their timing -
never the command's text, the reply, the watch's identifier or its key."""

# ruff: noqa: F811 - the fixtures `watch` and `pipeline` come from test_command
from __future__ import annotations

import json

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.components.diagnostics import (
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
    hass.config.components.add("cloud")  # the pipeline's speech-to-text provider

    data = await _diagnostics(hass, hass_client, entry)
    assert data["protocol"] == 7
    assert data["integration"]
    assert data["watch"]["model"] == WATCH["model"]
    assert data["watch"]["app_version"] == HEADERS["X-WT-App"]  # its requests' version
    assert data["watch"]["needs_pairing"] is False
    assert "paired_at" not in data["watch"]
    assert data["watch"]["pipeline"] is not None
    assert data["watch"]["reply_voice_quality"] == "balanced"
    assert data["watch"]["vad_sensitivity"] is not None
    # Cloud or local: the integrations only, never an entity id
    assert data["watch"]["engines"] == {
        "stt": "cloud",
        "tts": None,
        "agent": "homeassistant",
    }
    assert isinstance(data["machine"]["cpu_cores"], int)
    assert set(data["machine"]) == {"board", "cpu_cores", "ram_mb"}
    newest, older = data["last_commands"]
    assert (older["session"], older["outcome"], older["error"]) == ("a1", "done", None)
    assert older["recognition"] == "text"
    assert older["since_previous_s"] is None  # the watch's first command
    assert older["at_start"] == {
        "other_commands": 0,
        "ffmpeg": 0,
        "load_1min": older["at_start"]["load_1min"],
    }
    stages = older["stages_ms"]
    # When Home Assistant's VAD saw speech in the audio it processed - not ordered against the rest
    assert stages["speech_detected"] is not None
    order = ["recording_end", "stt_end", "agent_start", "agent_end"]
    assert all(stages[stage] is not None for stage in order)
    assert [stages[stage] for stage in order] == sorted(stages[s] for s in order)
    recording = older["recording"]
    assert recording["chunks"] == 1  # the empty start is not audio
    assert recording["first_ms"] is not None
    assert recording["peak_dbfs"] is not None
    assert recording["peak_dbfs"] >= recording["rms_dbfs"]
    # The fake decoder passes its input through as PCM: 16 kHz, whole samples of 2 bytes
    assert recording["audio_ms"] == round(len(SPEECH + END) // 2 * 1000 / 16000)
    assert older["watch_requests"]["count"] == {"start": 1, "chunk": 1, "reply": 1}
    assert older["voice"] == {"seconds": 2.0, "end": "ended"}
    assert stages["agent_end"] <= stages["voice_first"] <= stages["voice_end"]
    # The newest: the VAD heard no speech - not "STT made nothing of speech"
    assert (newest["session"], newest["outcome"]) == ("b2", "nothing")
    assert newest["recognition"] == "no_speech"
    assert newest["since_previous_s"] is not None
    assert newest["stages_ms"]["agent_start"] is None
    assert newest["watch_requests"]["rtt_ms_median"] is None  # an older app: no timing
    # Nothing private: no command or reply text, no watch identifier, no key
    text = json.dumps(data)
    for private in (pipeline.heard, pipeline.reply, WATCH["unique_id"], "key"):
        assert private not in text
    # No clock time - when someone spoke to the watch is not ours to keep
    for clock in ("ha_time", "ha_done", "watch_time", "paired_at"):
        assert clock not in text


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


@pytest.mark.usefixtures("diagnostics_on")
async def test_speech_to_text_failing_or_making_nothing(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    """The commands people report: how long speech-to-text took, and how it ended."""
    pipeline.errors = ["stt-no-text-recognized", "stt-stream-failed"]
    await _chunk(watch, "a1", 0, SPEECH + END)  # speech heard, nothing made of it
    await _chunk(watch, "b2", 0, SPEECH + END)  # speech-to-text failing
    data = await _diagnostics(hass, hass_client, entry)
    failed, empty = data["last_commands"]
    assert (empty["recognition"], failed["recognition"]) == ("empty", "failed")
    for command in (empty, failed):
        assert command["stages_ms"]["stt_end"] is not None
        assert command["stages_ms"]["agent_start"] is None
        assert command["voice"] is None


@pytest.mark.usefixtures("diagnostics_on")
async def test_a_resent_chunk_counts_once_and_the_round_trips(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    await _chunk(watch, "a1", 0, SPEECH, **{"X-WT-Ms": "900", "X-WT-Rtt": "700"})
    await _chunk(watch, "a1", 0, SPEECH, **{"X-WT-Ms": "1900", "X-WT-Rtt": "300"})
    await _chunk(
        watch, "a1", len(SPEECH), END, **{"X-WT-Ms": "2900", "X-WT-Rtt": "500"}
    )
    data = await _diagnostics(hass, hass_client, entry)
    ((command),) = data["last_commands"]
    assert command["recording"]["chunks"] == 2  # the resend is not new audio
    assert command["watch_requests"]["count"] == {"chunk": 3}
    assert command["watch_requests"]["rtt_ms_median"] == 500
    assert command["watch_requests"]["rtt_ms_max"] == 700


@pytest.mark.usefixtures("diagnostics_on")
async def test_a_text_only_command_has_no_voice(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    await _chunk(watch, "a1", 0, SPEECH + END, **{"X-WT-Text-Only": "1"})
    reply = await watch["client"].post(
        "/api/wristtalk/v1/reply/a1", headers=watch["headers"]
    )
    assert reply.status == 200
    data = await _diagnostics(hass, hass_client, entry)
    ((command),) = data["last_commands"]
    assert command["text_only"] is True
    assert command["voice"] is None
    assert command["stages_ms"]["agent_end"] is not None
    assert command["stages_ms"]["voice_first"] is None
    assert data["watch"]["pipeline"] == "preferred"


@pytest.mark.usefixtures("diagnostics_on")
async def test_another_watch_s_ended_command_is_not_running(
    hass: HomeAssistant,
    hass_client,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    """A command kept open until its watch's next request has ended: not counted as running; and
    no time comes before the command's start."""
    await _chunk(watch, "a1", 0, SPEECH + END)
    await _chunk(watch, "b2", 0, SPEECH + END)
    data = await _diagnostics(hass, hass_client, entry)
    for command in data["last_commands"]:
        assert command["at_start"]["other_commands"] == 0
        assert command["recording"]["first_ms"] >= 0
