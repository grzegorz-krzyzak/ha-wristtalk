"""Home Assistant's private APIs WristTalk uses - named here, so a change in them fails loudly when the pinned
Home Assistant moves, instead of the voice quietly going missing for users.

- `AssistSatelliteEntity._resolve_pipeline()` - the watch's selected pipeline (assist_satellite.py)
- `assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)` and the pipeline's `tts_engine`,
  `tts_voice`, `tts_language` - the reply's voice (assist_satellite.py); `.id` of the preferred one
  (config_flow.py)
"""

# ruff: noqa: F811 - the fixtures `watch` and `pipeline` come from test_command
from __future__ import annotations

import inspect

from homeassistant.components.assist_pipeline import pipeline as assist_pipeline
from homeassistant.components.assist_satellite.entity import AssistSatelliteEntity
from homeassistant.core import HomeAssistant

from .test_command import (  # the fixtures too: a paired watch and the fake pipeline
    pipeline,  # noqa: F401
    watch,  # noqa: F401
)


def test_resolve_pipeline_takes_nothing_and_is_there() -> None:
    method = getattr(AssistSatelliteEntity, "_resolve_pipeline", None)
    assert callable(method), (
        "AssistSatelliteEntity._resolve_pipeline is gone - the reply's voice uses it"
    )
    assert list(inspect.signature(method).parameters) == ["self"]


def test_async_get_pipeline_takes_an_id() -> None:
    function = getattr(assist_pipeline, "async_get_pipeline", None)
    assert callable(function), (
        "assist_pipeline.pipeline.async_get_pipeline is gone - the voice and the setup use it"
    )
    assert list(inspect.signature(function).parameters)[:2] == ["hass", "pipeline_id"]


async def test_the_watch_resolves_a_pipeline_with_its_voice(
    hass: HomeAssistant, watch, entry
) -> None:
    """The real calls, not the fakes the other tests patch in: the watch's satellite resolves its pipeline,
    and the pipeline has what the voice reads."""
    (satellite,) = entry.runtime_data.satellites.values()
    pipeline_id = satellite._resolve_pipeline()
    found = assist_pipeline.async_get_pipeline(hass, pipeline_id)
    for name in ("id", "tts_engine", "tts_voice", "tts_language"):
        assert hasattr(found, name), f"the pipeline has no {name} - the voice reads it"
