"""One voice command of a watch: chunks in, the command, the reply and its audio out.

The watch posts Ogg/Opus chunks while the user speaks; they go through ffmpeg into the watch's
Assist satellite pipeline. Home Assistant's VAD ends the command; the chunk request that sees it
waits for speech-to-text and returns the command ("heard"). The reply text and the audio follow
on separate requests; the audio in pieces while it is being made (protocol 6), or whole.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable, Coroutine
import contextlib
from dataclasses import dataclass, field
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.core import HomeAssistant

from .const import EVENT_COMMAND_TIMING
from .decoder import Decoder
from .measure import Level, live_ffmpeg, load_1min, since
from .speech import SpeechError, SpeechStream

if TYPE_CHECKING:
    from .assist_satellite import WristTalkSatellite

_LOGGER = logging.getLogger(__name__)

MAX_CHUNK_BYTES = 16 * 1024
# The whole recording of a command, with the chunks still waiting for a missing one: 20 s of the
# watch's microphone is about 68 kB (3.4 kB/s), so this only stops a broken or hostile
# client from filling the memory within the command's 20 s
MAX_RECORDING_BYTES = 256 * 1024
# Chunks waiting for a missing one: the watch sends two at a time
MAX_PENDING_CHUNKS = 6
MAX_COMMAND_SECONDS = 20.0
# After the cap a session without "final" waits this long for it (layer 2): the watch ends listening at
# its own 20 s with "final" - only a working watch sends it - so none by then means the watch is gone (BACK
# without a connection, the menu, the background, an exit, a crash) and the command is cancelled, never
# run. Measured: "final" came 1.7-2.7 s before the cap (the watch counts from the start of listening, the
# integration from the first chunk); 2 s more for a path slower than measured
FINAL_WAIT_SECONDS = 2.0
# Closing a command waits this long at most for its pipeline to unwind after the cancel: a pipeline that hangs
# must not hold the watch's lock - and its next command - for good (rule 4). The close runs inside the
# watch's next request (its first chunk, BACK): the wait for the pipeline takes at most this long; with a
# pipeline that hangs, that request then answers after the next command's ffmpeg start (about 0.45 s), when
# the satellite refuses it (PipelineStillRunning) - within the protocol's 4 s
CLOSE_SECONDS = 3.0


class PipelineStillRunning(Exception):
    """The satellite's previous pipeline has not ended (it ignored the cancel past CLOSE_SECONDS)."""


# What a cancel found (protocol 7): stopped before the agent, or the agent has the command
CANCELLED = "cancelled"
TOO_LATE = "too_late"
COMMANDS_PER_MINUTE = 30
# The last commands of a watch that have ended: a chunk of one of them arriving late (through the
# phone a chunk can take 3.5 s) must not end the current command and start the old one again
ENDED_REMEMBERED = 8
# A request held longer than about 5 s does not come back through the phone (held 10, 15 or 25 s
# it failed after about 30 s on a fēnix 8 through an iPhone): every wait
# answers within 4 s, and the watch asks again
HEARD_WAIT_SECONDS = 4.0
# The pipeline's VAD sees a chunk a moment after it is written: a short grace lets the very chunk
# on which the command ended come back with the command, instead of the next one a second later
END_GRACE_SECONDS = 0.2
LONG_POLL_SECONDS = 4.0
# A command's requests with the watch's timing kept for its event: a long command with its reply
# voice in pieces makes about 40; the rest is dropped
TIMING_ENTRIES = 100
# The last commands of each watch in its diagnostics (memory only, gone at a restart)
COMMANDS_IN_DIAGNOSTICS = 10
STT_FAILED_ERROR = "stt-stream-failed"
NOTHING_ERRORS = ("stt-no-text-recognized",)
# STT failing is "nothing heard" twice in a row on a watch - a short noise before speech ends the
# command in the VAD; from the third time an error the watch tells by its status. Not retried: a
# retry gets the same recording and the VAD the same short sound - it rescued none of 20 commands.
# 424 "failed dependency": no proxy on the way (Home Assistant Cloud) sends it.
STT_FAILURES_FOR_ERROR = 3
STT_FAILED = "stt_failed"
STT_FAILED_STATUS = 424


class SessionError(Exception):
    """A command request is refused; `code` is the error the watch receives."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass
class CommandSession:
    """A command from the first chunk to the delivered reply."""

    hass: HomeAssistant
    satellite: WristTalkSatellite
    session_id: str
    decoder: Decoder
    text_only: bool
    on_closed: Callable[[CommandSession], None] | None = None
    # STT failed (True, returns the failures in a row) or recognised a command (False)
    on_stt: Callable[[bool], int] | None = None
    started: float = field(default_factory=time.monotonic)
    heard: str | None = None
    reached_agent: bool = False  # the agent started: what it does may happen
    cancelled: bool = False  # the watch's BACK stopped it
    gone_at: float | None = (
        None  # layer 2 cancelled it: no "final" after the cap (monotonic)
    )
    speech: bool = False  # the pipeline's VAD heard speech start (the watch's "nothing said" timer)
    nothing: bool = False
    reply: str | None = None
    error: str | None = None
    error_status: int = 503
    finished: bool = False
    # The reply's voice: ffmpeg started when the agent starts (`_prepared`), speaking once the
    # text is known (`voice`); `_voice_ready` once it is known whether there is a voice
    voice: SpeechStream | None = None
    _prepared: SpeechStream | None = None
    _prepare_task: asyncio.Task[SpeechStream | None] | None = None
    _expected_offset: int = 0
    _pending: dict[int, bytes] = field(default_factory=dict)
    _input_closed: bool = False
    # Where the recording ends, once "final" came: the input closes when everything before it is in
    _final_end: int | None = None
    # Chunk requests waiting for the command's text: with protocol 5 only one waits, the others
    # answer "recognizing" at once
    _heard_waiters: int = 0
    _queue: asyncio.Queue[bytes | None] = field(default_factory=asyncio.Queue)
    _heard_event: asyncio.Event = field(default_factory=asyncio.Event)
    _reply_event: asyncio.Event = field(default_factory=asyncio.Event)
    _voice_ready: asyncio.Event = field(default_factory=asyncio.Event)
    _ended_event: asyncio.Event = field(default_factory=asyncio.Event)
    _started: asyncio.Event = field(default_factory=asyncio.Event)
    _tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    _cap_handle: asyncio.TimerHandle | None = None
    _final_wait: asyncio.TimerHandle | None = None
    # The watch's timing of the command's requests (EVENT_COMMAND_TIMING), at most TIMING_ENTRIES
    timing: list[dict[str, Any]] = field(default_factory=list)
    # For the diagnostics (design.md, "Diagnostics - only what answers a question"), on Home
    # Assistant's own clock (monotonic, relative to `started`): set by the manager at the start
    since_previous: float | None = None  # s since the watch's previous command started
    at_start: dict[str, Any] = field(default_factory=dict)
    _marks: dict[str, float] = field(
        default_factory=dict
    )  # when each stage was reached
    _level: Level = field(default_factory=Level)
    _chunks: int = 0  # chunk requests with audio
    _first_chunk: float | None = None
    _last_chunk: float | None = None
    _longest_gap: float = 0.0
    _requests: dict[str, int] = field(
        default_factory=dict
    )  # the watch's requests by kind
    _rtts: list[int] = field(
        default_factory=list
    )  # the watch's round trips it reported
    _recognition: str | None = None  # how speech-to-text ended
    _vad_seen: bool = False  # Home Assistant's VAD reported (speech start or end)
    # The close reported (its event, the watch's history) - once: a close may start while another
    # one runs (a command the watch left closing in the background, then the next command or BACK)
    _reported: bool = False
    # close() gave up waiting for the pipeline: what it still reports is ignored
    _dropped: bool = False

    def note_request(self, kind: str, entry: dict[str, Any] | None) -> None:
        """A request of the watch: counted for the diagnostics; its timing (if it sent any) kept for
        the event."""
        self._requests[kind] = self._requests.get(kind, 0) + 1
        if entry is None:
            return
        if (rtt := entry.get("rtt")) is not None and len(self._rtts) < TIMING_ENTRIES:
            self._rtts.append(rtt)
        if len(self.timing) < TIMING_ENTRIES:
            self.timing.append(entry)

    def _mark(self, stage: str) -> None:
        self._marks.setdefault(stage, time.monotonic())

    async def start(self) -> None:
        try:
            await self.decoder.start()
            self._spawn(self._read_pcm())
            self._spawn(self._run(self._live_stream()))
            # End of command without silence (radio, wind): the watch's "final" closes it
            self._cap_handle = self.hass.loop.call_later(
                MAX_COMMAND_SECONDS, self._on_cap
            )
        finally:
            self._started.set()

    @property
    def outcome(self) -> str:
        """How a cancel ends for it: the state after the fact - the agent had the text or not."""
        return TOO_LATE if self.heard or self.reached_agent else CANCELLED

    def _past_return(self) -> bool:
        """Speech-to-text has ended (the agent has it or nothing was heard): not cut any more."""
        return self._heard_event.is_set() or self.reached_agent or self.finished

    def _on_cap(self) -> None:
        if self._final_end is not None or self._past_return():
            # "final" is in (a missing chunk on its way), or the command is past speech-to-text
            self._spawn(self.close_input())
            return
        self._final_wait = self.hass.loop.call_later(
            FINAL_WAIT_SECONDS, self._on_final_wait
        )

    def _on_final_wait(self) -> None:
        if self._final_end is not None or self._past_return():
            if not self._input_closed:
                self._spawn(self.close_input())
            return
        # No "final": the watch is gone - what it left never runs. Not one of the session's own
        # tasks: closing waits for those
        self.gone_at = time.monotonic()
        self.hass.async_create_background_task(
            self.close(), f"wristtalk {self.session_id} gone"
        )

    async def cancel(self) -> str:
        """The watch's cancel (BACK): stops the command unless the agent has it."""
        if self.heard or self.reached_agent:
            return TOO_LATE
        self.cancelled = True
        await self.close()
        return self.outcome

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = self.hass.async_create_background_task(
            coro, f"wristtalk {self.session_id}"
        )
        self._tasks.append(task)
        return task

    async def _read_pcm(self) -> None:
        async for chunk in self.decoder.pcm():
            self._level.feed(chunk)
            await self._queue.put(chunk)
        await self._queue.put(None)

    async def _live_stream(self) -> AsyncIterator[bytes]:
        while (chunk := await self._queue.get()) is not None:
            yield chunk

    async def _run(self, stream: AsyncIterator[bytes]) -> None:
        try:
            await self.satellite.async_run_command(self, stream)
        except PipelineStillRunning:
            _LOGGER.warning(
                "WristTalk command %s refused: the watch's previous pipeline is still running in Home "
                "Assistant (it ignored the cancel) - commands work again once it ends",
                self.session_id,
            )
            self._fail("pipeline_failed")
        except Exception:
            _LOGGER.exception("WristTalk command %s failed", self.session_id)
            self._fail("pipeline_failed")
        self._finish()

    # --- audio in ---------------------------------------------------------------------------

    async def feed(
        self, offset: int, data: bytes, *, final: bool, arrived: float | None = None
    ) -> None:
        """A chunk at its byte offset; chunks may come out of order, duplicates are ignored."""
        if len(data) > MAX_CHUNK_BYTES:
            raise SessionError("chunk_too_large", 413)
        if (
            data
            and not self._input_closed
            and offset >= self._expected_offset
            and offset not in self._pending
        ):
            # A new piece of the recording (not a resend), timed at its request's arrival - not after
            # a wait for ffmpeg's start
            now = time.monotonic() if arrived is None else arrived
            # The first chunk's request starts the command: it arrived a moment before the session
            # was made, and the command's times count from it
            self.started = min(self.started, now)
            if self._last_chunk is not None:
                self._longest_gap = max(self._longest_gap, now - self._last_chunk)
            if self._first_chunk is None or now < self._first_chunk:
                self._first_chunk = now
            self._last_chunk = max(now, self._last_chunk or now)
            self._chunks += 1
        # Two chunks travel at once: a later one can arrive first and start the command, and the
        # first one then finds ffmpeg still starting
        await self._started.wait()
        if final:
            self._final_end = max(self._final_end or 0, offset + len(data))
        if not self._input_closed and offset >= self._expected_offset:
            waiting = sum(
                len(chunk) for o, chunk in self._pending.items() if o != offset
            )
            if offset + len(data) > MAX_RECORDING_BYTES or (
                self._expected_offset + waiting + len(data) > MAX_RECORDING_BYTES
            ):
                await self.close_input()
                raise SessionError("recording_too_large", 413)
            if offset not in self._pending and len(self._pending) >= MAX_PENDING_CHUNKS:
                await self.close_input()
                raise SessionError("too_many_chunks", 413)
            self._pending[offset] = data
            while self._expected_offset in self._pending:
                chunk = self._pending.pop(self._expected_offset)
                await self.decoder.feed(chunk)
                self._expected_offset += len(chunk)
        # "final" may come before an earlier chunk, or before a lost one sent again (protocol 4):
        # the input closes only once the whole recording up to its end is in; the command's cap
        # closes it if a chunk never comes
        if self._final_end is not None and self._expected_offset >= self._final_end:
            await self.close_input()

    async def close_input(self) -> None:
        if self._input_closed:
            return
        self._input_closed = True
        self._mark("recording_end")
        self._ended_event.set()
        if self._cap_handle is not None:
            self._cap_handle.cancel()
        await self.decoder.close_input()

    async def chunk_reply(
        self, *, early_signal: bool = False, since: float | None = None
    ) -> dict[str, Any]:
        """The answer to a chunk: listening, or - once the command has ended - the command.

        `early_signal` (protocol 5): while one request already waits for the text, another one
        answers "recognizing" at once - the watch stops listening a moment sooner, ended by the
        VAD; the one waiting still brings the text. Older apps do not know the state: all wait.
        `since` (the loop's time): when the request arrived - its waits count from then, so time
        spent before (the watch's lock while a command closes) is not added on top.
        """
        loop = asyncio.get_running_loop()
        start = loop.time() if since is None else since
        # After "final" a missing chunk is on its way: wait for it within the one 4 s wait, not
        # just the grace - an answer at once would have the watch repeat "final" for nothing
        grace = HEARD_WAIT_SECONDS if self._final_end is not None else END_GRACE_SECONDS
        deadline = (
            start + grace + (0 if self._final_end is not None else HEARD_WAIT_SECONDS)
        )
        if not self._heard_event.is_set() and not self._input_closed:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(0.0, start + grace - loop.time())):
                    await self._ended_event.wait()
        if not self._heard_event.is_set() and not self._input_closed:
            return {"state": "listening", "speech": self.speech}
        if early_signal and self._heard_waiters and not self._heard_event.is_set():
            return {"state": "recognizing"}
        self._heard_waiters += 1
        try:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(0.0, deadline - loop.time())):
                    await self._heard_event.wait()
        finally:
            self._heard_waiters -= 1
        if self.error is not None:
            raise SessionError(self.error, self.error_status)
        if self.heard:
            return {"state": "heard", "heard": self.heard}
        if self.nothing:
            return {"state": "nothing"}
        return {"state": "listening", "speech": self.speech}

    # --- pipeline events ----------------------------------------------------------------------

    def on_event(self, event: PipelineEvent) -> None:
        if event.type is PipelineEventType.INTENT_START and self.finished:
            # A pipeline that ignored the cancel or the close went on to the agent: the command may
            # have run though the watch was told otherwise ("cancelled", a failure) - worth knowing
            _LOGGER.warning(
                "WristTalk %s: the command reached the agent after it was given up - the agent may "
                "have run it",
                self.session_id,
            )
        if self._dropped:
            return  # what a pipeline dropped by close() still reports: no voice made for nobody
        data = event.data or {}
        if event.type is PipelineEventType.STT_VAD_START:
            self._vad_seen = True
            self._mark("speech_detected")
            self.speech = True
        elif event.type is PipelineEventType.STT_VAD_END:
            self._vad_seen = True
            # The pipeline has the command; stop taking audio
            self._spawn(self.close_input())
        elif event.type is PipelineEventType.STT_END:
            self._mark("stt_end")
            self.heard = str(data.get("stt_output", {}).get("text") or "")
            self._recognition = "text" if self.heard else self._nothing_heard()
            self.nothing = not self.heard
            if self.heard and self.on_stt is not None:
                self.on_stt(False)
            self._heard_event.set()
            self._ended_event.set()
        elif event.type is PipelineEventType.INTENT_START:
            self._mark("agent_start")
            self.reached_agent = True
            # No voice for a command already given up (close() marks it first): nobody would collect it
            if not self.text_only and self._prepare_task is None and not self.finished:
                # ffmpeg starts while the agent thinks: its start (about 0.45 s on a Home Assistant
                # Green) is not added to the voice's wait
                self._prepare_task = self._spawn(self._prepare_voice())
        elif event.type is PipelineEventType.INTENT_END:
            self._mark("agent_end")
            speech = data.get("intent_output", {}).get("response", {}).get("speech", {})
            self.reply = str(speech.get("plain", {}).get("speech") or "")
            self._reply_event.set()
            if self.text_only:
                self._voice_ready.set()
            elif not self.finished:
                # Synthesis starts the moment the text is known; the audio requests only collect it
                self._spawn(self._speak(self.reply))
        elif event.type is PipelineEventType.ERROR:
            code = str(data.get("code") or "error")
            if code == STT_FAILED_ERROR:
                self._mark("stt_end")
                self._recognition = "failed"
                # Measured with a short noise before speech (the VAD ends the command on it) and
                # with silence only - "say it again" helps, until it keeps failing
                failures = self.on_stt(True) if self.on_stt is not None else 1
                if failures >= STT_FAILURES_FOR_ERROR:
                    self.error_status = STT_FAILED_STATUS
                    self._fail(STT_FAILED)
                else:
                    self.nothing = True
                    self._finish()
            elif code in NOTHING_ERRORS:
                self._mark("stt_end")
                self._recognition = self._nothing_heard()
                self.nothing = True
                self._finish()
            else:
                self._fail(code)

    def _nothing_heard(self) -> str:
        """No text: the VAD never heard speech (a quiet microphone?), or it did and STT made nothing.
        Without Home Assistant's VAD (a provider with its own, or none) there is no telling which."""
        if self.speech:
            return "empty"
        return "no_speech" if self._vad_seen else "no_text"

    async def _prepare_voice(self) -> SpeechStream | None:
        try:
            self._prepared = await self.satellite.async_prepare_speech(self.session_id)
        except Exception:
            _LOGGER.exception(
                "WristTalk %s: the voice could not start", self.session_id
            )
            self._prepared = None
        if self._prepared is not None and self.finished and self.reply is None:
            # The command ended without a reply while ffmpeg was starting
            await self._prepared.close()
        return self._prepared

    async def _speak(self, text: str) -> None:
        if self._prepare_task is None:
            self._prepare_task = self._spawn(self._prepare_voice())
        speech = await self._prepare_task
        if speech is not None:
            if text:
                speech.speak(text)
                self.voice = speech
            else:
                await speech.close()
        self._voice_ready.set()

    def _fail(self, code: str) -> None:
        self.error = code
        self._finish()

    def _finish(self) -> None:
        self.finished = True
        for event in (self._heard_event, self._reply_event, self._ended_event):
            event.set()
        if self.reply is None or self.text_only:
            self._voice_ready.set()
            if self._prepared is not None:
                # No reply to speak: ffmpeg, started while the agent thought, is not needed
                self._spawn(self._prepared.close())

    # --- reply out ----------------------------------------------------------------------------

    async def reply_result(self) -> dict[str, Any]:
        """Long poll for the agent's reply text."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(LONG_POLL_SECONDS):
                await self._reply_event.wait()
        if self.reply is not None:
            # No voice of an empty reply (nothing to speak - `_speak` makes none), nor of a reply that
            # came while the command closed (`close()` failed it first: no synthesis starts) - a watch
            # told "audio" would wait for it and say it did not arrive
            return {
                "reply": self.reply,
                "audio": not self.text_only and bool(self.reply) and self.error is None,
            }
        if self.error is not None:
            raise SessionError(self.error, self.error_status)
        if self.nothing:
            return {"state": "nothing"}
        return {"state": "waiting"}

    async def _voice(self, deadline: float) -> SpeechStream:
        """The reply's voice once it is known there is one, within the wait."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(
                max(0.0, deadline - asyncio.get_running_loop().time())
            ):
                await self._voice_ready.wait()
        if not self._voice_ready.is_set():
            raise SessionError("audio_waiting", 202)
        if self.voice is None:
            if self.error is not None:
                raise SessionError(self.error, self.error_status)
            raise SessionError("no_audio", 404)
        return self.voice

    async def audio(self) -> bytes:
        """The whole reply audio (Ogg/Opus) once it is made; 202 while it is (apps on 2-5)."""
        deadline = asyncio.get_running_loop().time() + LONG_POLL_SECONDS
        voice = await self._voice(deadline)
        try:
            data = await voice.whole(deadline)
        except SpeechError as err:
            raise SessionError(err.code, err.status) from err
        self.satellite.tts_response_finished()
        return data

    async def audio_piece(self, offset: int) -> bytes:
        """The reply audio from `offset` while it is being made (protocol 6): whole Ogg pages.

        The first answer waits for a few seconds of speech or the end, later ones for anything
        new - up to 4 s, then 202. The end: the last page's end-of-stream flag; then 410.
        """
        deadline = asyncio.get_running_loop().time() + LONG_POLL_SECONDS
        voice = await self._voice(deadline)
        try:
            data = await voice.piece(offset, deadline)
        except SpeechError as err:
            raise SessionError(err.code, err.status) from err
        if voice.ended and offset + len(data) >= voice.size:
            self.satellite.tts_response_finished()
        return data

    def summary(self) -> dict[str, Any]:
        """The command for the watch's diagnostics: how it ended, where the time went, the
        recording's level - numbers only, no text of the command or the reply, no clock time."""
        if self.cancelled:
            end = "cancelled"
        elif self.gone_at is not None:
            end = "gone"  # no "final" after the cap: the watch left it
        elif self.error == "closed":
            end = "closed"  # a new command or the unload before its end
        elif self.error is not None:
            end = "error"
        elif self.nothing:
            end = "nothing"
        elif self.reply is not None:
            end = "done"
        else:
            end = "closed"
        voice = self.voice
        stages = {
            stage: since(self.started, self._marks.get(stage))
            for stage in (
                "speech_detected",
                "recording_end",
                "stt_end",
                "agent_start",
                "agent_end",
            )
        }
        stages["voice_first"] = since(
            self.started, voice.first_page_at if voice is not None else None
        )
        stages["voice_end"] = since(
            self.started, voice.done_at if voice is not None else None
        )
        rtts = sorted(self._rtts)
        return {
            "session": self.session_id,
            "outcome": end,
            "error": self.error if end == "error" else None,
            "text_only": self.text_only,
            "since_previous_s": None
            if self.since_previous is None
            else round(self.since_previous, 1),
            "at_start": dict(self.at_start),
            "recording": {
                "chunks": self._chunks,
                "first_ms": since(self.started, self._first_chunk),
                "last_ms": since(self.started, self._last_chunk),
                "longest_gap_ms": round(self._longest_gap * 1000),
                "audio_ms": self._level.audio_ms(),
                **self._level.dbfs(),
            },
            "recognition": self._recognition,
            "stages_ms": stages,
            "voice": None
            if voice is None
            else {
                "seconds": round(voice.seconds, 1),
                "end": "ended" if voice.ended else "cut" if voice.cut else None,
            },
            "watch_requests": {
                "count": dict(self._requests),
                "rtt_ms_median": rtts[len(rtts) // 2] if rtts else None,
                "rtt_ms_max": rtts[-1] if rtts else None,
            },
        }

    async def close(self) -> None:
        # Requests still waiting (a long poll, a chunk waiting for STT) answer now, not at their timeout
        if not self.finished:
            self._fail("closed")
        if self._cap_handle is not None:
            self._cap_handle.cancel()
        if self._final_wait is not None:
            self._final_wait.cancel()
        # The pipeline first: closing the input ends the audio the way a recording ends, and
        # speech-to-text would hand what came to the agent - a cancelled or abandoned command would run
        for task in self._tasks:
            if not task.done():
                task.cancel()
        await self.close_input()
        await self.decoder.stop()
        # Wait for the pipeline to unwind: what it still reports goes to the satellite's current
        # session, and the next command must not get it - within CLOSE_SECONDS
        if self._tasks:
            done, pending = await asyncio.wait(self._tasks, timeout=CLOSE_SECONDS)
            for task in done:
                if not task.cancelled():
                    task.exception()  # retrieved: an error of an ended task is not logged again
            # Two closes waiting at once (the "gone" close and the next command's) log it once
            if pending and not self._dropped:
                self._dropped = True
                _LOGGER.warning(
                    "WristTalk %s: the command's tasks did not end within %s s of the cancel - the "
                    "command is dropped anyway",
                    self.session_id,
                    CLOSE_SECONDS,
                )
        if self._prepared is not None:
            await self._prepared.close()
        if self._reported:
            return
        self._reported = True
        if self.timing:
            self.hass.bus.async_fire(
                EVENT_COMMAND_TIMING,
                {
                    "session_id": self.session_id,
                    "entity_id": self.satellite.entity_id,
                    "requests": [dict(entry) for entry in self.timing],
                },
            )
        if self.on_closed is not None:
            self.on_closed(self)


class SessionManager:
    """The current command of each watch, and its rate limit."""

    def __init__(
        self, hass: HomeAssistant, decoder_factory: Callable[[HomeAssistant], Decoder]
    ) -> None:
        self._hass = hass
        self._decoder_factory = decoder_factory
        self._sessions: dict[str, CommandSession] = {}
        self._starts: dict[str, deque[float]] = {}
        self._stt_failures: dict[str, int] = {}
        self._ended: dict[str, deque[str]] = {}
        # How each remembered ended session ended, for a repeated cancel and a late "final"
        self._outcomes: dict[str, dict[str, tuple[str, float | None, str]]] = {}
        # Each watch's last commands, newest first (its diagnostics)
        self._history: dict[str, deque[dict[str, Any]]] = {}
        # When each watch's last command started (monotonic): "since the previous" in the diagnostics
        self._last_start: dict[str, float] = {}
        # One start at a time per watch: the watch sends two chunks at once, and two first chunks
        # of a new command would otherwise both close the previous session and each start its own
        self._locks: dict[str, asyncio.Lock] = {}

    def last_commands(self, watch_id: str) -> list[dict[str, Any]]:
        """The watch's last commands, newest first - the one still running too."""
        current = self._sessions.get(watch_id)
        done = list(self._history.get(watch_id, ()))
        return ([current.summary()] if current is not None else []) + done[
            : COMMANDS_IN_DIAGNOSTICS - (current is not None)
        ]

    def get(self, watch_id: str, session_id: str) -> CommandSession:
        session = self._sessions.get(watch_id)
        if session is None or session.session_id != session_id:
            raise SessionError("unknown_session", 404)
        return session

    async def get_or_start(
        self,
        watch_id: str,
        session_id: str,
        satellite: WristTalkSatellite,
        *,
        text_only: bool,
        final: bool = False,
    ) -> CommandSession:
        current = self._sessions.get(watch_id)
        if current is not None and current.session_id == session_id:
            return current
        async with self._locks.setdefault(watch_id, asyncio.Lock()):
            return await self._get_or_start(
                watch_id, session_id, satellite, text_only=text_only, final=final
            )

    async def cancel(
        self, watch_id: str, session_id: str, timing: dict[str, Any] | None = None
    ) -> tuple[str, str]:
        """The watch's cancel: `cancelled` once nothing of the command can run, else `too_late` - with
        the text the agent has (the watch shows the command with its reply).

        Under the watch's lock, as a start: a first chunk and the cancel never both win. An unknown
        session (cancel before its first chunk) is remembered as ended - its late chunks start
        nothing. A repeated cancel gets the same answer.
        """
        async with self._locks.setdefault(watch_id, asyncio.Lock()):
            known = self._outcomes.get(watch_id, {}).get(session_id)
            if known is not None:
                return known[0], known[2]
            current = self._sessions.get(watch_id)
            if current is not None and current.session_id == session_id:
                current.note_request("cancel", timing)
                outcome = await current.cancel()
                return outcome, (current.heard or "") if outcome == TOO_LATE else ""
            self._remember(watch_id, session_id, CANCELLED, None, "")
            return CANCELLED, ""

    async def _get_or_start(
        self,
        watch_id: str,
        session_id: str,
        satellite: WristTalkSatellite,
        *,
        text_only: bool,
        final: bool = False,
    ) -> CommandSession:
        current = self._sessions.get(watch_id)
        if current is not None and current.session_id == session_id:
            return current
        ended = self._ended.setdefault(watch_id, deque(maxlen=ENDED_REMEMBERED))
        if session_id in ended:
            # A late or repeated chunk of a command that has ended: never a second pipeline run
            gone_at = self._outcomes.get(watch_id, {}).get(
                session_id, (None, None, "")
            )[1]
            if final and gone_at is not None:
                # Layer 2 gave the watch up too early: its wait after the cap is too short
                _LOGGER.warning(
                    "WristTalk: a command's final arrived %.1f s after the watch was considered "
                    "gone - the command was cancelled; the wait after the cap (%.0f s) is too short",
                    time.monotonic() - gone_at,
                    FINAL_WAIT_SECONDS,
                )
            raise SessionError("session_ended", 410)
        if current is not None:
            ended.append(current.session_id)
            # A watch runs one command at a time: a new session means it gave the last one up
            # (its own "nothing said" timer, BACK, a lost connection), finished or not
            await current.close()
        now = time.monotonic()
        starts = self._starts.setdefault(watch_id, deque())
        while starts and now - starts[0] > 60:
            starts.popleft()
        if len(starts) >= COMMANDS_PER_MINUTE:
            raise SessionError("too_many_commands", 429)
        starts.append(now)
        previous = self._last_start.get(watch_id)
        self._last_start[watch_id] = now
        # What else ran as the command started: commands of other watches (this one's last is
        # closed by now), the integration's ffmpeg processes still alive, the machine's load
        at_start = {
            # Still running, not just kept open until the watch's next request
            "other_commands": sum(not s.finished for s in self._sessions.values()),
            "ffmpeg": live_ffmpeg(),
            "load_1min": load_1min(),
        }
        session = CommandSession(
            hass=self._hass,
            satellite=satellite,
            session_id=session_id,
            decoder=self._decoder_factory(self._hass),
            text_only=text_only,
            on_closed=lambda closed: self._forget(watch_id, closed),
            on_stt=lambda failed: self._count_stt(watch_id, failed),
            since_previous=None if previous is None else now - previous,
            at_start=at_start,
        )
        self._sessions[watch_id] = session
        try:
            await session.start()
        except Exception as err:
            # ffmpeg missing or not starting: no half-started session stays to take the next chunks;
            # not remembered as ended - its next chunk tries again
            self._forget(watch_id, session, remember=False)
            _LOGGER.warning("WristTalk could not start ffmpeg for a command: %s", err)
            raise SessionError("decoder_failed", 503) from err
        return session

    def _forget(
        self, watch_id: str, session: CommandSession, *, remember: bool = True
    ) -> None:
        """Drops a closed (or never started) session, unless a newer one has replaced it."""
        if self._sessions.get(watch_id) is session:
            del self._sessions[watch_id]
        if remember:
            try:
                summary = session.summary()
            except Exception:
                _LOGGER.exception(
                    "WristTalk %s: no diagnostics summary", session.session_id
                )
                summary = {"session": session.session_id, "outcome": "unknown"}
            self._history.setdefault(
                watch_id, deque(maxlen=COMMANDS_IN_DIAGNOSTICS)
            ).appendleft(summary)
            outcome = session.outcome
            heard = (session.heard or "") if outcome == TOO_LATE else ""
            self._remember(
                watch_id, session.session_id, outcome, session.gone_at, heard
            )

    def _remember(
        self,
        watch_id: str,
        session_id: str,
        outcome: str,
        gone_at: float | None,
        heard: str,
    ) -> None:
        ended = self._ended.setdefault(watch_id, deque(maxlen=ENDED_REMEMBERED))
        if session_id not in ended:
            ended.append(session_id)
        outcomes = self._outcomes.setdefault(watch_id, {})
        outcomes[session_id] = (outcome, gone_at, heard)
        for old in [known for known in outcomes if known not in ended]:
            del outcomes[old]

    def _count_stt(self, watch_id: str, failed: bool) -> int:
        """STT failures in a row on this watch; a recognised command resets the count."""
        count = self._stt_failures.get(watch_id, 0) + 1 if failed else 0
        self._stt_failures[watch_id] = count
        return count

    def keep_watches(self, watch_ids: set[str]) -> None:
        """Drops what is kept for watches no longer set up (a removed watch): the manager outlives
        the reloads, so without this a removed watch's history, counts and lock stay until restart.
        A running session is not touched (the unload before the reload has closed it; one started
        in between ends by its cap and is forgotten then)."""
        for kept in (
            self._starts,
            self._stt_failures,
            self._ended,
            self._outcomes,
            self._history,
            self._last_start,
            self._locks,
        ):
            for watch_id in [known for known in kept if known not in watch_ids]:
                del kept[watch_id]

    async def async_close_all(self) -> None:
        for session in list(self._sessions.values()):
            await session.close()
