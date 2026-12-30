"""Constants of the WristTalk integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Final

DOMAIN: Final = "wristtalk"

CONF_PIPELINE: Final = "pipeline"
CONF_CODE: Final = "code"
CONF_URL: Final = "url"

SUBENTRY_WATCH: Final = "watch"
# Home Assistant's own agent (conversation.HOME_ASSISTANT_AGENT, not an entity) - named here, not imported:
# the conversation integration is not one of ours
HOME_ASSISTANT_AGENT: Final = "conversation.home_assistant"

# Subentry data of a paired watch
WATCH_KEY_HASH: Final = "key_hash"
WATCH_MODEL: Final = "model"
WATCH_APP: Final = "app_version"
# The watch asked to be paired again ("Pair again" in its menu): its key is revoked until then
WATCH_NEEDS_PAIRING: Final = "needs_pairing"

# Repair issue of a watch that needs pairing again (one per watch, "<key>_<subentry id>")
ISSUE_NEEDS_PAIRING: Final = "needs_pairing"

# Protocol watch <-> integration: raised on every change one side sends or expects from the other.
# 2: every wait within 4 s, audio 202 while it is being made. 3: `POST repair` - the watch's "Pair
# again"; an app on protocol 2 does not send it and keeps working. 4: `final` sent at once, the
# input closed only with the whole recording. 5: the chunk answer "recognizing". 6: `GET
# audio/<session>/<offset>` - the voice in pieces while it is being made; apps on 2-5 get it whole
# as before. 7: `POST cancel/<session>` - BACK stops a command before the agent, with a confirmation;
# older apps do not send it (an abandoned command is still cancelled after the cap). Protocol 1 is not taken: an app that old hears "update the app" instead of working worse
PROTOCOL: Final = 7
# From this protocol on the watch knows the chunk answer "recognizing" (the command has ended)
RECOGNIZING_PROTOCOL: Final = 5
MIN_PROTOCOL: Final = 2
API_BASE: Final = "/api/wristtalk/v1"
HEADER_PROTOCOL: Final = "X-WT-Protocol"
HEADER_APP: Final = "X-WT-App"
# Not "Authorization" - Home Assistant's own authentication would try to read it
HEADER_KEY: Final = "X-WT-Key"
HEADER_TEXT_ONLY: Final = (
    "X-WT-Text-Only"  # first chunk: "1" = the pipeline ends at the agent
)
HEADER_FINAL: Final = "X-WT-Final"  # "1" = the user ended the command (START)
# The watch's timing on a command's requests (optional, any protocol): ms since the command's START,
# the watch's clock time in ms since 1970, the round trip of its previous request of the command,
# and on "final" the ms since START of the press that ended listening
HEADER_WATCH_MS: Final = "X-WT-Ms"
HEADER_WATCH_TIME: Final = "X-WT-Time"
HEADER_WATCH_RTT: Final = "X-WT-Rtt"
HEADER_WATCH_END_MS: Final = "X-WT-End-Ms"

# Fired when a pipeline run of a watch command starts: the command's session (as the watch names it)
# and the run's start, so a log of pipeline runs can count them per command
EVENT_COMMAND_RUN: Final = "wristtalk_command_run"
# Fired when a command's session closes, if the watch sent its timing: each request of the command
# with the watch's numbers and when Home Assistant got it and answered it (ms since 1970) - for
# measuring the way through the phone
EVENT_COMMAND_TIMING: Final = "wristtalk_command_timing"


@dataclass(frozen=True)
class SpeechEncoding:
    """How the reply's voice is encoded for one "Reply voice quality": Opus at this bitrate, from this
    sample rate, in this Opus mode, the band cut at this frequency."""

    bitrate: str
    sample_rate: int
    application: str
    cutoff: int


# The reply's voice, per watch - smaller arrives sooner through the phone (about 13 kB/s on a
# fēnix 8), larger sounds better. Chosen by ear: above 10 kbit/s Opus's `audio` mode at 24 kHz (the
# band up to 12 kHz) sounds clearly better than `voip` at 16 kHz, which sounded metallic on a fēnix 9
# Pro; at 10 kbit/s `voip` at 16 kHz is the best - `audio` crackles there. 16 and 24 kbit/s sounded
# the same. "balanced" is the default: about 8 % more than the 16 kHz `voip` it replaces, about
# 0.07 s more to the first sound
SPEECH_QUALITY_ENCODINGS: Final = {
    "fast": SpeechEncoding("10k", 16000, "voip", 8000),
    "balanced": SpeechEncoding("16k", 24000, "audio", 12000),
    "best": SpeechEncoding("24k", 24000, "audio", 12000),
}
SPEECH_QUALITY_DEFAULT: Final = "balanced"

# Pairing
# 3 minutes: enough to go to Home Assistant and type the code (with the code typed a stranger gets
# no key anyway)
PAIRING_WINDOW: Final = timedelta(minutes=3)
PAIR_CALLS_PER_WINDOW: Final = 10
CODE_DIGITS: Final = 6
# Wrong codes typed in one window before it closes
CODE_TRIES: Final = 3
KEY_BYTES: Final = 32
