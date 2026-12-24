"""The diagnostics' measurements: the recording's level, the integration's ffmpeg processes, the
machine - numbers only."""

from __future__ import annotations

import array
from unittest.mock import patch

from homeassistant.core import HomeAssistant

from custom_components.wristtalk import measure
from custom_components.wristtalk.measure import FLOOR_DBFS, Level, machine, since


def _pcm(*samples: int) -> bytes:
    return array.array("h", samples).tobytes()


def test_full_scale_and_half() -> None:
    level = Level()
    level.feed(_pcm(32767, -32768) * 100)
    assert level.dbfs() == {"peak_dbfs": 0.0, "rms_dbfs": 0.0}
    half = Level()
    half.feed(_pcm(16384, -16384) * 100)
    assert half.dbfs() == {"peak_dbfs": -6.0, "rms_dbfs": -6.0}


def test_silence_is_the_floor_and_nothing_is_none() -> None:
    silent = Level()
    silent.feed(_pcm(0, 0, 0))
    assert silent.dbfs() == {"peak_dbfs": FLOOR_DBFS, "rms_dbfs": FLOOR_DBFS}
    assert Level().dbfs() == {"peak_dbfs": None, "rms_dbfs": None}
    assert Level().audio_ms() is None


def test_the_recording_s_length() -> None:
    level = Level()
    level.feed(_pcm(*[100] * 16000))  # 1 s at 16 kHz
    level.feed(_pcm(*[100] * 8000))
    assert level.audio_ms() == 1500


def test_a_sample_split_between_two_reads() -> None:
    """ffmpeg's output is read in pieces that need not end on a whole sample."""
    whole = Level()
    data = _pcm(1000, -2000, 3000)
    whole.feed(data)
    split = Level()
    split.feed(data[:3])
    split.feed(data[3:])
    assert split.dbfs() == whole.dbfs()


class _Process:
    def __init__(self, returncode: int | None) -> None:
        self.returncode = returncode


def test_only_running_ffmpeg_processes_count() -> None:
    measure._processes.clear()
    running = _Process(None)
    ended = _Process(0)
    measure.track(running)  # type: ignore[arg-type]
    measure.track(ended)  # type: ignore[arg-type]
    assert measure.live_ffmpeg() == 1
    running.returncode = -9
    assert measure.live_ffmpeg() == 0
    measure._processes.clear()


def test_the_machine_without_the_supervisor(hass: HomeAssistant) -> None:
    found = machine(hass)
    assert found["board"] is None
    assert found["cpu_cores"] >= 1
    assert found["ram_mb"] is None or found["ram_mb"] > 0


def test_since() -> None:
    assert since(10.0, None) is None
    assert since(10.0, 10.25) == 250


async def test_an_older_agent_is_named_by_its_integration_not_its_entry_id(
    hass: HomeAssistant,
) -> None:
    """Legacy agents use their config entry's id as the agent id: never in the diagnostics."""
    from pytest_homeassistant.common import MockConfigEntry  # noqa: PLC0415

    from custom_components.wristtalk.assist_satellite import WristTalkSatellite  # noqa: PLC0415

    agent = MockConfigEntry(domain="openai_conversation")
    agent.add_to_hass(hass)

    class _Pipeline:
        stt_engine = "stt.unknown_to_the_registry"
        tts_engine = None
        conversation_engine = agent.entry_id

    satellite = WristTalkSatellite.__new__(WristTalkSatellite)
    satellite.hass = hass
    satellite._resolve_pipeline = lambda: None  # type: ignore[method-assign]
    with patch(
        "custom_components.wristtalk.assist_satellite.async_get_pipeline",
        lambda hass, pipeline_id: _Pipeline(),
    ):
        engines = satellite.pipeline_engines()
    assert engines == {"stt": None, "tts": None, "agent": "openai_conversation"}
