"""The reply's voice stream on its own: Ogg pages as they come out of ffmpeg."""

from __future__ import annotations

import asyncio
import shutil
from unittest.mock import patch

from homeassistant.core import HomeAssistant
import pytest

from custom_components.wristtalk.const import SPEECH_QUALITY_ENCODINGS
from custom_components.wristtalk.speech import (
    FfmpegEncoder,
    SpeechError,
    SpeechStream,
    create_encoder,
)

from .test_command import HEADER_PAGES, SECOND, ogg_page


class ScriptedEncoder:
    """ffmpeg's output as the test hands it out, whatever goes in."""

    def __init__(self) -> None:
        self.out: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.ok = True

    async def start(self) -> None:
        pass

    async def feed(self, data: bytes) -> None:
        pass

    async def close_input(self) -> None:
        pass

    async def output(self):
        while (chunk := await self.out.get()) is not None:
            yield chunk

    async def succeeded(self) -> bool:
        return self.ok

    async def stop(self) -> None:
        self.ok = False
        await self.out.put(None)


async def _nothing(text: str):
    return
    yield


async def _stream(hass: HomeAssistant) -> tuple[SpeechStream, ScriptedEncoder]:
    encoder = ScriptedEncoder()
    speech = SpeechStream(
        encoder,
        _nothing,
        lambda coro: hass.async_create_background_task(coro, "test voice"),
        "t",
    )
    await speech.start()
    return speech, encoder


def _soon() -> float:
    return asyncio.get_running_loop().time() + 0.05


async def test_pages_cut_anywhere_across_reads(hass: HomeAssistant) -> None:
    speech, encoder = await _stream(hass)
    page = ogg_page(3 * SECOND, b"\x01" * 300)  # two lacing values
    data = HEADER_PAGES + page
    # Cut in the header, in the segment table, in the body
    cuts = [len(HEADER_PAGES) + 5, len(HEADER_PAGES) + 28, len(HEADER_PAGES) + 100]
    start = 0
    for cut in cuts:
        await encoder.out.put(data[start:cut])
        start = cut
        await asyncio.sleep(0)
        assert speech.size == len(HEADER_PAGES)
    await encoder.out.put(data[start:])
    assert await speech.piece(0, _soon()) == data
    await speech.close()


async def test_a_page_without_a_packet_end_keeps_the_speech_so_far(
    hass: HomeAssistant,
) -> None:
    speech, encoder = await _stream(hass)
    await encoder.out.put(
        HEADER_PAGES + ogg_page(2 * SECOND) + ogg_page(-1) + ogg_page(3 * SECOND)
    )
    await asyncio.sleep(0)
    # 3 s from the start: answered at once
    piece = await speech.piece(0, asyncio.get_running_loop().time() + 4)
    assert piece.endswith(ogg_page(3 * SECOND))
    await speech.close()


async def test_not_ogg_from_ffmpeg_cuts_the_voice(hass: HomeAssistant) -> None:
    speech, encoder = await _stream(hass)
    await encoder.out.put(HEADER_PAGES + b"garbage" * 10)
    await asyncio.sleep(0)
    assert speech.cut
    assert await speech.piece(0, _soon()) == HEADER_PAGES
    with pytest.raises(SpeechError) as err:
        await speech.piece(len(HEADER_PAGES), _soon())
    assert (err.value.code, err.value.status) == ("audio_cut", 410)
    await speech.close()


async def test_ffmpeg_failing_without_a_page_is_no_voice(hass: HomeAssistant) -> None:
    speech, encoder = await _stream(hass)
    encoder.ok = False
    await encoder.out.put(None)
    with pytest.raises(SpeechError) as err:
        await speech.piece(0, _soon())
    assert (err.value.code, err.value.status) == ("no_audio", 404)


async def test_a_page_larger_than_a_piece_is_sent_whole(hass: HomeAssistant) -> None:
    speech, encoder = await _stream(hass)
    big = ogg_page(SECOND, b"\x00" * 600)
    await encoder.out.put(big + ogg_page(2 * SECOND, eos=True))
    await encoder.out.put(None)
    with patch("custom_components.wristtalk.speech.MAX_PIECE_BYTES", 100):
        assert await speech.piece(0, _soon()) == big


async def test_the_first_piece_is_at_most_8_s_of_speech(hass: HomeAssistant) -> None:
    """A long reply: the first answer stops at 8 s of speech, the rest comes after it."""
    speech, encoder = await _stream(hass)
    pages = [ogg_page(n * SECOND) for n in range(1, 21)]
    await encoder.out.put(
        HEADER_PAGES + b"".join(pages[:-1]) + ogg_page(20 * SECOND, eos=True)
    )
    await encoder.out.put(None)
    first = await speech.piece(0, _soon())
    assert first == HEADER_PAGES + b"".join(pages[:8])
    rest = await speech.piece(len(first), _soon())
    assert rest.startswith(pages[8])


async def test_the_first_piece_while_the_voice_is_made(hass: HomeAssistant) -> None:
    """Not ended yet, 12 s made: the first answer still gives 8 s."""
    speech, encoder = await _stream(hass)
    pages = [ogg_page(n * SECOND) for n in range(1, 13)]
    await encoder.out.put(HEADER_PAGES + b"".join(pages))
    assert await speech.piece(0, _soon()) == HEADER_PAGES + b"".join(pages[:8])
    await speech.close()


async def test_a_reply_of_8_s_comes_whole_in_one_answer(hass: HomeAssistant) -> None:
    speech, encoder = await _stream(hass)
    voice = HEADER_PAGES + b"".join(ogg_page(n * SECOND) for n in range(1, 8))
    voice += ogg_page(8 * SECOND, eos=True)
    await encoder.out.put(voice)
    await encoder.out.put(None)
    assert await speech.piece(0, _soon()) == voice


async def test_an_offset_past_the_end(hass: HomeAssistant) -> None:
    speech, encoder = await _stream(hass)
    await encoder.out.put(HEADER_PAGES + ogg_page(SECOND, eos=True))
    await encoder.out.put(None)
    await speech.whole(asyncio.get_running_loop().time() + 1)
    with pytest.raises(SpeechError) as err:
        await speech.piece(speech.size + 1, _soon())
    assert err.value.status == 400


async def test_whole_waits_then_202(hass: HomeAssistant) -> None:
    speech, _ = await _stream(hass)
    with pytest.raises(SpeechError) as err:
        await speech.whole(_soon())
    assert err.value.status == 202
    await speech.close()


def test_ffmpeg_is_told_the_input_format() -> None:
    args = create_encoder("ffmpeg", "mp3", SPEECH_QUALITY_ENCODINGS["fast"]).args()
    assert args[args.index("-i") - 8 : args.index("-i")] == [
        "-f",
        "mp3",
        "-probesize",
        "32",
        "-analyzeduration",
        "0",
        "-fflags",
        "+nobuffer",
    ]
    # An unknown format: ffmpeg finds it itself
    args = FfmpegEncoder("ffmpeg", "xyz", SPEECH_QUALITY_ENCODINGS["fast"]).args()
    assert args[args.index("-i") - 1] == "error"
    assert args[args.index("-b:a") + 1] == "10k"


@pytest.mark.parametrize(
    ("quality", "expected"),
    [
        # At 10 kbit/s the speech mode at 16 kHz sounded best - `audio` crackles there
        ("fast", ("10k", "16000", "voip", "8000")),
        # Above it `audio` at 24 kHz (the band up to 12 kHz): `voip` sounded metallic
        ("balanced", ("16k", "24000", "audio", "12000")),
        ("best", ("24k", "24000", "audio", "12000")),
    ],
)
def test_each_quality_has_its_encoding(quality: str, expected: tuple[str, ...]) -> None:
    args = create_encoder("ffmpeg", "mp3", SPEECH_QUALITY_ENCODINGS[quality]).args()
    got = tuple(
        args[args.index(flag) + 1]
        for flag in ("-b:a", "-ar", "-application", "-cutoff")
    )
    assert got == expected


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg not installed (runs in CI)"
)
async def test_closing_stops_a_running_ffmpeg(hass: HomeAssistant) -> None:
    """A new command while ffmpeg waits for the text: the process is killed, not left behind."""
    encoder = FfmpegEncoder("ffmpeg", "mp3", SPEECH_QUALITY_ENCODINGS["fast"])
    speech = SpeechStream(
        encoder,
        _nothing,
        lambda coro: hass.async_create_background_task(coro, "test voice"),
        "t",
    )
    await speech.start()
    await speech.close()
    assert encoder._process is not None
    assert encoder._process.returncode is not None
    assert speech.cut


class _FailingEncoder(ScriptedEncoder):
    """ffmpeg gone: handing it audio fails."""

    async def feed(self, data: bytes) -> None:
        raise ConnectionResetError


async def test_the_tts_stream_is_closed_when_ffmpeg_goes(
    hass: HomeAssistant,
) -> None:
    """ffmpeg gone mid-reply: the TTS stream is closed at once (its cleanup in Home Assistant runs),
    not left open until Python collects it."""
    closed = asyncio.Event()

    async def say(text: str):
        try:
            yield b"one"
            yield b"two"
        finally:
            closed.set()

    speech = SpeechStream(
        _FailingEncoder(),
        say,
        lambda coro: hass.async_create_background_task(coro, "test voice"),
        "t",
    )
    await speech._feed("x")
    assert closed.is_set()


async def test_a_stalled_synthesis_is_a_warning_not_an_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A TTS that stops giving audio is a slow or unreachable service, not a bug: one warning, no
    trace; the voice ends cut, as before."""

    async def say(text: str):
        yield b"one"
        await asyncio.Event().wait()

    speech = SpeechStream(
        ScriptedEncoder(),
        say,
        lambda coro: hass.async_create_background_task(coro, "test voice"),
        "t",
    )
    with patch("custom_components.wristtalk.speech.SYNTHESIS_STALL_SECONDS", 0.05):
        await speech._feed("x")
    assert speech._source_failed
    records = [r for r in caplog.records if r.name.startswith("custom_components")]
    assert [r.levelname for r in records] == ["WARNING"]
    assert "gave no audio" in records[0].getMessage()
    assert records[0].exc_info is None


async def test_a_tts_providers_own_timeout_is_its_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A TTS provider timing out itself (its own limit, not our stall): an error with its trace, as
    any synthesis failure - not "gave no audio for 10 s"."""

    async def say(text: str):
        yield b"one"
        raise TimeoutError("the provider's own")

    speech = SpeechStream(
        ScriptedEncoder(),
        say,
        lambda coro: hass.async_create_background_task(coro, "test voice"),
        "t",
    )
    await speech._feed("x")
    assert speech._source_failed
    records = [r for r in caplog.records if r.name.startswith("custom_components")]
    assert [r.levelname for r in records] == ["ERROR"]
    assert records[0].exc_info is not None
