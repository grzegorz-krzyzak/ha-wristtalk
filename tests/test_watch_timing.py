"""The watch's timing on a command's requests (optional headers): kept per command with when Home
Assistant got and answered each request, and fired as one event when the command's session closes."""

# ruff: noqa: F811 - the fixtures `watch` and `pipeline` come from test_command
from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import patch

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.wristtalk import session as session_module
from custom_components.wristtalk.const import EVENT_COMMAND_TIMING

from .test_command import (  # the fixtures too: a paired watch and the fake pipeline
    END,
    SPEECH,
    FakePipeline,
    _chunk,
    pipeline,  # noqa: F401
    watch,  # noqa: F401
)


def _at(ms: int, **more: str) -> dict[str, str]:
    """The timing headers of a request sent `ms` after START."""
    return {"X-WT-Ms": str(ms), "X-WT-Time": str(1_765_000_000_000 + ms), **more}


async def _close(hass: HomeAssistant, watch) -> None:
    """The next command closes the last one's session."""
    await _chunk(watch, "b2", 0, b"")
    await hass.async_block_till_done()


async def test_a_command_s_timing_comes_in_one_event(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    events = async_capture_events(hass, EVENT_COMMAND_TIMING)
    await _chunk(watch, "a1", 0, b"", **_at(3))
    await _chunk(watch, "a1", 0, SPEECH, **_at(1100, **{"X-WT-Rtt": "640"}))
    await _chunk(
        watch,
        "a1",
        len(SPEECH),
        END,
        **_at(2900, **{"X-WT-Final": "1", "X-WT-End-Ms": "1450", "X-WT-Rtt": "700"}),
    )
    reply = await watch["client"].post(
        "/api/wristtalk/v1/reply/a1", headers={**watch["headers"], **_at(3500)}
    )
    assert reply.status == 200
    audio = await watch["client"].get(
        "/api/wristtalk/v1/audio/a1", headers={**watch["headers"], **_at(4200)}
    )
    assert audio.status == 200
    assert events == []  # the command's session is still open
    await _close(hass, watch)

    (event,) = events
    assert event.data["session_id"] == "a1"
    assert event.data["entity_id"].startswith("assist_satellite.")
    requests = event.data["requests"]
    assert [(r["request"], r.get("offset"), r.get("size")) for r in requests] == [
        ("start", 0, 0),
        ("chunk", 0, len(SPEECH)),
        ("final", len(SPEECH), len(END)),
        ("reply", None, None),
        ("audio", None, None),
    ]
    assert [r["watch_ms"] for r in requests] == [3, 1100, 2900, 3500, 4200]
    assert requests[0]["watch_time"] == 1_765_000_000_003
    assert [r.get("rtt") for r in requests] == [None, 640, 700, None, None]
    assert requests[2]["end_ms"] == 1450
    for r in requests:
        assert r["ha_time"] <= r["ha_done"]
    assert requests[0]["ha_time"] <= requests[-1]["ha_time"]


async def test_no_timing_from_the_watch_no_event(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    events = async_capture_events(hass, EVENT_COMMAND_TIMING)
    await _chunk(watch, "a1", 0, SPEECH + END)
    await _close(hass, watch)
    assert events == []


async def test_bad_timing_values_are_left_out(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    events = async_capture_events(hass, EVENT_COMMAND_TIMING)
    await _chunk(watch, "a1", 0, b"", **{"X-WT-Ms": "abc", "X-WT-Time": "-5"})
    await _chunk(watch, "a1", 0, SPEECH, **{"X-WT-Ms": "12", "X-WT-Time": str(10**14)})
    await _close(hass, watch)
    (event,) = events
    (only,) = event.data["requests"]  # the first had no valid value: nothing kept
    assert only["watch_ms"] == 12
    assert "watch_time" not in only


async def test_back_s_cancel_is_in_the_timing(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    events = async_capture_events(hass, EVENT_COMMAND_TIMING)
    await _chunk(watch, "a1", 0, b"", **_at(2))
    response = await watch["client"].post(
        "/api/wristtalk/v1/cancel/a1", headers={**watch["headers"], **_at(800)}
    )
    assert (await response.json())["state"] == "cancelled"
    await hass.async_block_till_done()
    (event,) = events  # the cancel closed the session
    assert [(r["request"], r["watch_ms"]) for r in event.data["requests"]] == [
        ("start", 2),
        ("cancel", 800),
    ]


async def test_the_timing_of_one_command_is_capped(
    hass: HomeAssistant, watch, pipeline: FakePipeline
) -> None:
    events = async_capture_events(hass, EVENT_COMMAND_TIMING)
    with patch("custom_components.wristtalk.session.TIMING_ENTRIES", 3):
        for i in range(5):
            await _chunk(watch, "a1", i, b"x", **_at(i))
        await _close(hass, watch)
    (event,) = events
    assert [r["watch_ms"] for r in event.data["requests"]] == [0, 1, 2]


async def test_two_closes_at_once_report_the_command_once(
    hass: HomeAssistant, entry, watch, pipeline: FakePipeline
) -> None:
    """A command the watch left closes in the background; the next command or BACK closes it again
    meanwhile: one event, one line in the watch's diagnostics."""
    events = async_capture_events(hass, EVENT_COMMAND_TIMING)
    await _chunk(watch, "a1", 0, SPEECH, **_at(1100))
    sessions = entry.runtime_data.sessions
    (session,) = sessions._sessions.values()
    watch_id = next(iter(sessions._sessions))
    await asyncio.gather(session.close(), session.close())
    await hass.async_block_till_done()
    assert len(events) == 1
    assert [c["session"] for c in sessions.last_commands(watch_id)] == ["a1"]


async def test_a_hung_pipeline_does_not_hold_the_watch_for_good(
    hass: HomeAssistant,
    entry,
    watch,
    pipeline: FakePipeline,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Closing a command waits for its pipeline to unwind - within a limit: a pipeline that ignores
    the cancel must not hold the watch's lock (and its next command) for good. A warning says so."""
    await _chunk(watch, "a1", 0, SPEECH, **_at(1100))
    sessions = entry.runtime_data.sessions
    (session,) = sessions._sessions.values()

    released = asyncio.Event()

    async def hung() -> None:
        # Ignores every cancel until the test lets it go (so nothing lingers after the test)
        while not released.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await released.wait()

    task = session._spawn(hung())
    try:
        with patch("custom_components.wristtalk.session.CLOSE_SECONDS", 0.1):
            async with asyncio.timeout(5):
                await session.close()
        assert "did not end" in caplog.text
    finally:
        released.set()  # a failing test must not leave its hung task to stall the next tests
        await task


async def test_the_next_command_fails_at_once_while_a_hung_pipeline_lingers(
    hass: HomeAssistant,
    entry,
    watch,
    pipeline: FakePipeline,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant's pipeline ignores the cancel. The watch's next command closes the old one
    within its first chunk: the close gives up after its limit and that chunk answers at once with
    503 - Home Assistant would make it wait for the old pipeline without a limit. When the old
    pipeline ends at last, its late answer makes no voice; commands work again."""
    deaf = pipeline.deaf_to_cancel = asyncio.Event()
    try:
        await _chunk(watch, "a1", 0, SPEECH, **_at(1100))
        (satellite,) = entry.runtime_data.satellites.values()
        hung = satellite._run_task
        assert hung is not None
        (old,) = entry.runtime_data.sessions._sessions.values()
        loop = asyncio.get_running_loop()
        with patch("custom_components.wristtalk.session.CLOSE_SECONDS", 0.1):
            started = loop.time()
            async with asyncio.timeout(5):
                status, body = await _chunk(watch, "a2", 0, END)
            took = loop.time() - started
        assert (status, body["error"]) == (503, "pipeline_failed")
        assert took < 1.0  # the close's limit, not a wait for the old pipeline
        assert "still running" in caplog.text
        assert "did not end" in caplog.text
        assert "reached the agent after it was given up" not in caplog.text
        tasks_before = len(old._tasks)
        pipeline.deaf_to_cancel.set()
        await hung  # its late INTENT_START / INTENT_END reached the old session by now
        # The late answer started no voice: neither ffmpeg's start nor the synthesis
        assert old._prepare_task is None
        assert len(old._tasks) == tasks_before
        await hass.async_block_till_done()
        assert pipeline.encoders == []
        # The agent did run it, though the command was given up: the log says so
        assert "reached the agent after it was given up" in caplog.text
        pipeline.deaf_to_cancel = None
        status, body = await _chunk(watch, "a3", 0, END)
        assert status == 200
        assert body["state"] == "heard"
    finally:
        deaf.set()  # a failing test must not leave the hung pipeline to stall the next tests


def test_the_close_limit_leaves_room_within_4_s() -> None:
    """Only the constant (the request itself is measured with the limit patched, above): the close's wait
    plus the next command's ffmpeg start (about 0.45 s) stays within the protocol's 4 s."""
    assert session_module.CLOSE_SECONDS + 0.5 <= 4.0


async def test_a_command_given_up_makes_no_voice_while_it_closes(
    hass: HomeAssistant,
    entry,
    watch,
    pipeline: FakePipeline,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The agent's start and answer arriving while the command closes (before the close gives up on
    the pipeline): no voice made for nobody, and the log says the agent got it."""
    await _chunk(watch, "a1", 0, SPEECH, **_at(1100))
    (session,) = entry.runtime_data.sessions._sessions.values()
    session._fail("closed")  # what close() does first
    tasks_before = len(session._tasks)
    session.on_event(PipelineEvent(PipelineEventType.INTENT_START, {}))
    session.on_event(
        PipelineEvent(
            PipelineEventType.INTENT_END,
            {"intent_output": {"response": {"speech": {"plain": {"speech": "x"}}}}},
        )
    )
    assert session._prepare_task is None
    assert len(session._tasks) == tasks_before
    assert "reached the agent after it was given up" in caplog.text
    await session.close()


async def test_a_dropped_pipelines_late_stt_failure_does_not_count(
    hass: HomeAssistant,
    entry,
    watch,
    pipeline: FakePipeline,
) -> None:
    """A pipeline dropped by close() reporting a speech-to-text failure late: not counted against the
    watch - its next real command must not hear "speech is not working" one failure early."""
    await _chunk(watch, "a1", 0, SPEECH, **_at(1100))
    sessions = entry.runtime_data.sessions
    (session,) = sessions._sessions.values()
    watch_id = next(iter(sessions._sessions))
    failures = sessions._stt_failures.get(watch_id, 0)
    session._fail("closed")
    session._dropped = True  # as close() marks it when it gives up on the pipeline
    session.on_event(
        PipelineEvent(PipelineEventType.ERROR, {"code": "stt-stream-failed"})
    )
    assert sessions._stt_failures.get(watch_id, 0) == failures
    await session.close()
