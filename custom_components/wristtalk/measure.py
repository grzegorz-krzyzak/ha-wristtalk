"""What the diagnostics measure to tell a slow Home Assistant from a quiet microphone or a slow link
(design.md, "Diagnostics - only what answers a question"): numbers only, never audio or text."""

from __future__ import annotations

import array
import asyncio
import math
import os
import sys
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.hassio import is_hassio

# Below this a level is silence - and a number, not minus infinity, in the JSON file
FLOOR_DBFS = -120.0
FULL_SCALE = 32768.0
# The decoder's PCM (decoder.py): 16 kHz mono
SAMPLE_RATE = 16000

# The integration's ffmpeg processes (decoding a recording, encoding a reply): one left running after
# its command has ended is a leak - counted at each command's start
_processes: set[asyncio.subprocess.Process] = set()


def track(process: asyncio.subprocess.Process) -> None:
    live_ffmpeg()  # ended ones go now, not only at the next count
    _processes.add(process)


def live_ffmpeg() -> int:
    for ended in [p for p in _processes if p.returncode is not None]:
        _processes.discard(ended)
    return len(_processes)


def load_1min() -> float | None:
    """The machine's load over the last minute; none where the system does not give it."""
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def machine(hass: HomeAssistant) -> dict[str, Any]:
    """The board, cores and memory - Home Assistant's own diagnostics give the architecture and the
    system, not these. Nothing that tells whose machine it is."""
    board = None
    if is_hassio(hass):
        try:
            from homeassistant.components.hassio import get_os_info  # noqa: PLC0415

            board = get_os_info(hass).get("board")
        except Exception:  # noqa: BLE001 - the Supervisor not ready: no board, the rest still useful
            board = None
    try:
        ram_mb = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**20)
    except (AttributeError, OSError, ValueError):
        ram_mb = None
    return {"board": board, "cpu_cores": os.cpu_count(), "ram_mb": ram_mb}


def since(start: float, at: float | None) -> int | None:
    """ms from `start` to `at` (both monotonic), none when it did not happen."""
    return None if at is None else round((at - start) * 1000)


class Level:
    """The recording's level after decoding (16-bit PCM): peak and RMS in dBFS, counted as it goes."""

    def __init__(self) -> None:
        self._carry = b""
        self._peak = 0
        self._squares = 0.0
        self._samples = 0

    def feed(self, pcm: bytes) -> None:
        data = self._carry + pcm
        whole = len(data) - len(data) % 2
        self._carry = data[whole:]
        if not whole:
            return
        samples = array.array("h", data[:whole])
        if sys.byteorder != "little":
            samples.byteswap()
        loudest = max(max(samples), -min(samples))  # noqa: PLW3301 - C speed, not one argument each
        self._peak = max(self._peak, loudest)
        self._squares += math.sumprod(samples, samples)
        self._samples += len(samples)

    def audio_ms(self) -> int | None:
        """How long the decoded recording is; none when nothing was decoded."""
        return round(self._samples * 1000 / SAMPLE_RATE) if self._samples else None

    def dbfs(self) -> dict[str, float | None]:
        if not self._samples:
            return {"peak_dbfs": None, "rms_dbfs": None}
        rms = math.sqrt(self._squares / self._samples)
        return {"peak_dbfs": _dbfs(self._peak), "rms_dbfs": _dbfs(rms)}


def _dbfs(value: float) -> float:
    if value <= 0:
        return FLOOR_DBFS
    return round(max(FLOOR_DBFS, 20 * math.log10(value / FULL_SCALE)), 1)
