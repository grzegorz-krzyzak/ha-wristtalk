"""Each watch is an Assist satellite: the pipeline and VAD come from its selects, runs show in
the Assist debug under the device. Home Assistant cannot reach the watch, so announcements and
starting a conversation are not supported."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from typing import TYPE_CHECKING, Any

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
from homeassistant.components.assist_pipeline.pipeline import async_get_pipeline
from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
)
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WristTalkConfigEntry
from .const import (
    DOMAIN,
    EVENT_COMMAND_RUN,
    HOME_ASSISTANT_AGENT,
    SPEECH_QUALITY_DEFAULT,
    SPEECH_QUALITY_ENCODINGS,
    SpeechEncoding,
)
from .entity import WatchEntity, entity_prefix
from .session import PipelineStillRunning
from .speech import SpeechStream, create_encoder

# Nothing polls: the entities change on signals and the watch's requests, so no queue for their updates or actions
PARALLEL_UPDATES = 0

if TYPE_CHECKING:
    from .session import CommandSession


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WristTalkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    # Every subentry is a watch (the only subentry type)
    for subentry in entry.subentries.values():
        async_add_entities(
            [WristTalkSatellite(entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class WristTalkSatellite(WatchEntity, AssistSatelliteEntity):
    """A paired watch."""

    _attr_name = None
    _attr_supported_features = AssistSatelliteEntityFeature(0)

    def __init__(self, entry: WristTalkConfigEntry, subentry: ConfigSubentry) -> None:
        WatchEntity.__init__(self, subentry)
        self._entry = entry
        self._attr_unique_id = f"{entity_prefix(subentry)}-satellite"
        self._session: CommandSession | None = None
        # The command running Home Assistant's pipeline: one that ignored the cancel outlives its
        # session's close (CLOSE_SECONDS)
        self._run_task: asyncio.Task[Any] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Only a satellite Home Assistant runs takes commands: a disabled one is never added and
        # has no `hass` - registered here, not at setup
        self._entry.runtime_data.satellites[self.subentry.subentry_id] = self

    async def async_will_remove_from_hass(self) -> None:
        satellites = self._entry.runtime_data.satellites
        if satellites.get(self.subentry.subentry_id) is self:
            del satellites[self.subentry.subentry_id]
        await super().async_will_remove_from_hass()

    def _select_entity_id(self, key: str) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(
            "select", DOMAIN, f"{entity_prefix(self.subentry)}-{key}"
        )

    @property
    def pipeline_entity_id(self) -> str | None:
        return self._select_entity_id("pipeline")

    @property
    def speech_quality_entity_id(self) -> str | None:
        return self._select_entity_id("speech_quality")

    @property
    def vad_sensitivity_entity_id(self) -> str | None:
        return self._select_entity_id("vad_sensitivity")

    def pipeline_engines(self) -> dict[str, str | None]:
        """The integrations behind the watch's pipeline (cloud or local) for the diagnostics - their
        names only: an entity id is named by the user."""
        try:
            pipeline = async_get_pipeline(self.hass, self._resolve_pipeline())
        except Exception:  # noqa: BLE001 - no pipeline: nothing to tell
            return {}
        registry = er.async_get(self.hass)

        def integration(engine: str | None) -> str | None:
            if not engine:
                return None
            if engine == HOME_ASSISTANT_AGENT:
                return "homeassistant"
            if (found := registry.async_get(engine)) is not None:
                return found.platform
            if "." in engine:
                return None  # an entity Home Assistant does not know: no name of the user's
            # Not an entity: a provider named by its integration ("cloud"), or an older agent named by
            # its config entry id - never the id itself
            if (config := self.hass.config_entries.async_get_entry(engine)) is not None:
                return config.domain
            return engine if engine in self.hass.config.components else None

        return {
            "stt": integration(pipeline.stt_engine),
            "tts": integration(pipeline.tts_engine),
            "agent": integration(pipeline.conversation_engine),
        }

    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        """No wake words - the watch starts a command with a button."""
        return AssistSatelliteConfiguration(
            available_wake_words=[], active_wake_words=[], max_active_wake_words=0
        )

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        """Nothing to configure on the watch from Home Assistant."""

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        if self._session is None:
            return
        if event.type is PipelineEventType.RUN_START:
            # Which command this run is for - a log of pipeline runs counts them per command
            self.hass.bus.async_fire(
                EVENT_COMMAND_RUN,
                {
                    "session_id": self._session.session_id,
                    "entity_id": self.entity_id,
                    "run_start": event.timestamp,
                },
            )
        self._session.on_event(event)

    async def async_run_command(
        self, session: CommandSession, stream: AsyncIterator[bytes]
    ) -> None:
        """Run the pipeline up to the agent's reply (as the WristTalk system user).

        The pipeline's own streaming TTS stops at the agent's first words before a tool ("Checking
        ...", Home Assistant core#187933) while the reply text is complete - so the integration
        speaks the reply text itself (async_prepare_speech): the voice always matches the screen.

        While the previous command's pipeline still runs, the command fails at once: Home Assistant
        would make it wait for that pipeline without a limit, and what the old one still reports would
        go to this session.
        """
        if self._run_task is not None and not self._run_task.done():
            raise PipelineStillRunning
        self._run_task = asyncio.current_task()
        self._session = session
        try:
            await self.async_accept_pipeline_from_satellite(
                stream,
                end_stage=PipelineStage.INTENT,
                context=Context(user_id=self._entry.runtime_data.user_id),
            )
        finally:
            if self._session is session:
                self._session = None

    async def async_prepare_speech(self, session_id: str) -> SpeechStream | None:
        """The reply's voice, ready to speak: the TTS stream and ffmpeg started, waiting for the text.

        No format is asked of the TTS: Home Assistant then gives MP3 - the Home Assistant Cloud
        engine's own format, so nothing converts it before ffmpeg (asking for Opus cost a second
        lossy pass and about 0.25 s). ffmpeg makes the watch's Ogg/Opus at the
        watch's "Reply voice quality" - Home Assistant's own bitrate option is for MP3 only.
        """
        pipeline = async_get_pipeline(self.hass, self._resolve_pipeline())
        if not pipeline.tts_engine:
            return None
        options = {tts.ATTR_VOICE: pipeline.tts_voice} if pipeline.tts_voice else {}
        stream = tts.async_create_stream(
            self.hass, pipeline.tts_engine, pipeline.tts_language, options
        )

        def say(text: str) -> AsyncGenerator[bytes]:
            stream.async_set_message(text)
            return stream.async_stream_result()

        speech = SpeechStream(
            create_encoder(
                get_ffmpeg_manager(self.hass).binary,
                stream.extension,
                self._speech_encoding(),
            ),
            say,
            lambda coro: self.hass.async_create_background_task(
                coro, f"wristtalk voice {session_id}"
            ),
            session_id,
        )
        await speech.start()
        return speech

    def _speech_encoding(self) -> SpeechEncoding:
        """The watch's "Reply voice quality" select, the default when it is not there yet."""
        entity_id = self.speech_quality_entity_id
        state = self.hass.states.get(entity_id) if entity_id else None
        quality = state.state if state is not None else SPEECH_QUALITY_DEFAULT
        return SPEECH_QUALITY_ENCODINGS.get(
            quality, SPEECH_QUALITY_ENCODINGS[SPEECH_QUALITY_DEFAULT]
        )
