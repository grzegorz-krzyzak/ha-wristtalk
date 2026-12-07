"""An empty first chunk at START (a watch idea, not sent by any app yet): `command/<session>/0` with no
body starts the command - the pipeline, and Assist's ducking with it - before the microphone gives its
first audio (2.5-3.5 s after START on the fēnix 8). The integration as it is must take it: lost, late or
repeated, it changes nothing in what the pipeline hears."""

# ruff: noqa: F811 - the fixtures `watch` and `pipeline` come from test_command
from __future__ import annotations

import asyncio
import shutil
import subprocess

from homeassistant.core import HomeAssistant
import pytest

from custom_components.wristtalk.decoder import FfmpegDecoder

from .test_command import (  # the fixtures too: a paired watch and the fake pipeline
    END,
    FakePipeline,
    _chunk,
    pipeline,  # noqa: F401
    watch,  # noqa: F401
)


async def _cancel(watch, session: str) -> tuple[int, dict]:
    response = await watch["client"].post(
        f"/api/wristtalk/v1/cancel/{session}", headers=watch["headers"]
    )
    return response.status, await response.json()


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_an_empty_first_chunk_starts_the_pipeline(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    assert await _chunk(watch, "a1", 0, b"") == (
        200,
        {"state": "listening", "speech": False, "protocol": 7},
    )
    await _settle()
    # The pipeline runs before any audio came
    assert len(pipeline.runs) == 1
    assert pipeline.runs[0]["audio"] == b""
    # The first real chunk comes at offset 0 as today
    assert (await _chunk(watch, "a1", 0, b"abc"))[1]["state"] == "listening"
    status, body = await _chunk(watch, "a1", 3, b"def" + END)
    assert (status, body["state"], body["heard"]) == (200, "heard", pipeline.heard)
    (run,) = pipeline.runs
    assert run["audio"] == b"abcdef" + END


async def test_an_empty_chunk_after_the_first_audio_changes_nothing(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    # The empty one overtaken by the first real chunk on the way through the phone
    await _chunk(watch, "a1", 0, b"abc")
    assert (await _chunk(watch, "a1", 0, b""))[0] == 200
    status, body = await _chunk(watch, "a1", 3, b"def" + END)
    assert (status, body["state"]) == (200, "heard")
    (run,) = pipeline.runs
    assert run["audio"] == b"abcdef" + END


async def test_an_empty_chunk_sent_again_changes_nothing(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    await _chunk(watch, "a1", 0, b"")
    await _chunk(watch, "a1", 0, b"")
    await _chunk(watch, "a1", 0, b"abc")
    await _chunk(watch, "a1", 0, b"")
    await _chunk(watch, "a1", 3, END)
    (run,) = pipeline.runs
    assert run["audio"] == b"abc" + END


async def test_an_empty_chunk_after_the_command_ended_starts_nothing(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    await _chunk(watch, "a1", 0, b"abc" + END)
    await _chunk(watch, "a1", 0, b"")
    await _settle()
    assert len(pipeline.runs) == 1


async def test_back_after_an_empty_start_cancels_before_the_agent(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    # START, then BACK before the microphone gave anything
    await _chunk(watch, "a1", 0, b"")
    assert await _cancel(watch, "a1") == (200, {"state": "cancelled", "protocol": 7})
    await _settle()
    assert len(pipeline.runs) == 1
    assert not pipeline.runs[0].get("agent")
    # The audio still on the way starts nothing
    status, body = await _chunk(watch, "a1", 0, b"abc" + END)
    assert (status, body["error"]) == (410, "session_ended")
    assert len(pipeline.runs) == 1


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg not installed (runs in CI)"
)
async def test_real_ffmpeg_takes_an_empty_first_chunk() -> None:
    """The real decoder: an empty write before the Ogg/Opus, and one in the middle, lose nothing."""
    ogg = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "libopus",
            "-f",
            "ogg",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    ).stdout
    decoder = FfmpegDecoder("ffmpeg")
    await decoder.start()
    received = bytearray()

    async def read() -> None:
        async for chunk in decoder.pcm():
            received.extend(chunk)

    reader = asyncio.create_task(read())
    await decoder.feed(b"")
    await asyncio.sleep(0.2)  # the microphone's first audio comes later
    middle = len(ogg) // 2
    await decoder.feed(ogg[:middle])
    await decoder.feed(b"")
    await decoder.feed(ogg[middle:])
    await decoder.close_input()
    await reader
    await decoder.stop()
    assert abs(len(received) / 32000 - 2.0) < 0.1
