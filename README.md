# WristTalk - voice assistant for Home Assistant on your Garmin watch

[![Tests](https://github.com/grzegorz-krzyzak/ha-wristtalk/actions/workflows/tests.yml/badge.svg)](https://github.com/grzegorz-krzyzak/ha-wristtalk/actions/workflows/tests.yml)

Open the WristTalk app on the watch, say a command, see it and the reply, hear the reply from the
watch speaker. This integration is the Home Assistant side:
it pairs the watches and runs their voice through an Assist pipeline you choose.

**Demo video** (1:13):

[![WristTalk - voice assistant for Home Assistant on your Garmin watch (fēnix 8 demo)](https://i.ytimg.com/vi/AdsfpHO5YB4/maxresdefault.jpg)](https://youtu.be/AdsfpHO5YB4)

**Status: tested in the Connect IQ simulator and on a fēnix 8 Solar 51 mm against a real Home Assistant.**
The version and what changed: [releases](https://github.com/grzegorz-krzyzak/ha-wristtalk/releases).
The watch app: [WristTalk in the Connect IQ store](https://apps.garmin.com/apps/515ad521-de52-4de0-b7f5-00ec036d4914), source in
[garmin-wristtalk](https://github.com/grzegorz-krzyzak/garmin-wristtalk).

**The watch app and the integration speak a numbered protocol.** The middle number of the version
is that protocol (the integration 1.7.x and the watch app 1.7.x speak protocol 7). A
newer integration still serves older watch apps (protocol 2 and up); a watch app newer than the
integration says "Update the integration in Home Assistant" - update the integration first.

**A personal, non-commercial hobby project by a private individual.** Not affiliated with or endorsed by
the Open Home Foundation, Home Assistant or Garmin.

## Requirements

- Home Assistant 2026.12 or newer with an Assist pipeline.
- An **HTTPS** address with a trusted certificate (for example Home Assistant Link). The watch
  reaches Home Assistant through the phone, and iOS refuses plain `http://` - also at home.
- A Garmin watch with Connect IQ API 6.0.3 (microphone and speaker for apps) - the store page of the
  [WristTalk watch app](https://apps.garmin.com/apps/515ad521-de52-4de0-b7f5-00ec036d4914) lists the ones it installs on.
  Not sure about your watch, or it is not on the list? Try [WristTalk Checker](https://apps.garmin.com/apps/6a4e1490-8c7e-463a-93f1-5cbbcb0770bc) - a free one-minute check whether your watch can run WristTalk.

## Installation

[![Open your Home Assistant instance and open the WristTalk repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=grzegorz-krzyzak&repository=ha-wristtalk&category=integration)

The button opens the WristTalk repository in the Marketplace (or HACS) of your Home Assistant: install
WristTalk - restart Home Assistant if it asks. Without it: Settings -> **Marketplace** (Home Assistant 2026.12
or newer; or the separate [HACS](https://hacs.xyz)), search for **WristTalk** and install it.

By hand: copy `custom_components/wristtalk` into your `config/custom_components/` and restart Home
Assistant.

## Setup

**Setup video** (0:59):

[![WristTalk setup in under a minute](https://i.ytimg.com/vi/lbPKpjWgoWs/maxresdefault.jpg)](https://youtu.be/lbPKpjWgoWs)

[![Open your Home Assistant instance and start setting up WristTalk.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=wristtalk)

The button works once WristTalk is installed (and Home Assistant restarted, if it asked).
Without it: Settings -> Devices & services -> **Add integration** -> WristTalk.

1. Add the integration: pick the default pipeline for new watches and the address for the watches.
2. In the integration card, **Add watch**. Pairing stays open for 3 minutes.
3. On the phone, in the Connect IQ app, set the Home Assistant address in the WristTalk app's settings, then open
   WristTalk on the watch.
4. Type the code the watch shows into **Add watch**. Only the watch whose code you type is added.

Each watch becomes its own device with its own key and a **Status** sensor (Paired / Needs pairing again). To pair a watch again, use **Pair again** (the ⚙ next to the watch on the integration page), or **Fix** in Repairs when the watch asked for it - the device and its settings stay. Deleting the watch in Home Assistant revokes its
key at once. It blocks the watch's further commands; it does not undo an action its current
command has already started.

**The watch can do everything you exposed to Assist** - also over the internet, through your phone.
Turn on the watch's passcode (the watch's settings, System, Passcode) so a lost watch is not an open
door, and delete a lost watch in Home Assistant.

## Removal

Settings -> Devices & services -> WristTalk -> the three dots -> **Delete**. The keys of all watches
are revoked at once, their devices and entities go, and so does the system user **WristTalk** the
integration creates: the watches' commands run as that user, so the logbook shows where a command
came from. Then remove the
integration's files (the Marketplace, HACS, or `config/custom_components/wristtalk` by hand) and
restart Home Assistant. The watch app on the watch only says it needs pairing.

The integration fires the event `wristtalk_command_run` when a watch's command starts a pipeline
run (the command's session, the watch's satellite entity and the run's start). When the command
ends, it fires `wristtalk_command_timing` with the timing the watch app sends with each request of
the command (from 1.7.2): the ms since START, the watch's clock time and the round trip of its
previous request, with when Home Assistant got and answered each one - for measuring the way through
the phone. The integration stores neither; Home Assistant's recorder keeps events like any other, by
its own settings (it can exclude them).

**Diagnostics.** Settings -> Devices & services -> WristTalk -> the watch -> **Download diagnostics**
(in its Device info), or the three dots next to WristTalk -> **Download diagnostics** for every watch
at once: what the integration knows of the watch (model,
app version, whether it must be paired again, its settings, which integrations its pipeline uses),
the machine (CPU cores, memory, and the board on Home Assistant OS) and the watch's last 10 commands,
from memory (a restart clears them) - for each: how it ended, when each step it reached ended
(recording, speech-to-text, the agent, the reply's voice), the recording's loudness as two numbers, and what else was running when it
started. Only what helps find a problem: no command or reply text, no recording, no clock time, no
watch identifier, no key - and nothing leaves Home Assistant unless you send the file.

## Replies on the watch

WristTalk adds nothing to what your agent is told - like Home Assistant Voice PE, which sends no
extra instruction with a normal command. The reply style is your agent's: if you want shorter
replies on the watch, put it in the agent's prompt or pick a separate pipeline for the watch.

Each watch's device card has its settings: the **Assistant** (pipeline), **Finished speaking
detection** and **Reply voice quality** - *Fast* (smaller, a little rougher), *Balanced* (the
default) or *Best* (the largest).

Home Assistant's `extra_system_prompt` mechanism could carry a watch-specific instruction (e.g.
"answer shorter"), but WristTalk does not use it - we do not know how it would work with your agent
or how it would affect it.

## Performance

WristTalk itself runs well on a Home Assistant Green with cloud speech-to-text and text-to-speech
(measured). Local speech services have not been measured with WristTalk. If replies are slow, the
watch's diagnostics show where the time goes.

## Troubleshooting

1. **Download the watch's diagnostics** right after the problem - the watch's page, **Download
   diagnostics** in its Device info. They show where each of the last commands spent its time (the way through the phone, speech-to-text, the agent, the reply's
   voice) and how loud the recording was.
2. **Report it** ([Contact & support](#contact--support)) with the diagnostics attached (they name the watch model and app version).

## Development

Tests run against the Home Assistant version they are pinned to:

```sh
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python pytest-homeassistant==2026.12.2  # its version = the Home Assistant it pins
uv pip install -p .venv/bin/python hassil home-assistant-intents gazetteer-matcher mutagen ha-ffmpeg \
    aiohasupervisor pytest-cov
.venv/bin/python -m pytest -q --cov=custom_components.wristtalk
uv pip install -p .venv/bin/python ruff  # lint and format, checked in CI as well
.venv/bin/ruff check custom_components tests && .venv/bin/ruff format --check custom_components tests
```

Assist's audio libraries (`pymicro-vad`, `pyspeex-noise`) have no wheels for Python 3.14 on macOS;
the tests stand in for them when they are missing. GitHub Actions runs the tests on Linux with the
real ones (`.github/workflows/tests.yml`).

## Contact & support

- **Something not working?** [Report it here](https://github.com/grzegorz-krzyzak/ha-wristtalk/issues) - one place for the integration and the watch app. Right after the problem, attach the watch's diagnostics (the watch's page -> **Download diagnostics**). Do not paste your Home Assistant address.
- **No GitHub account, a question or an idea?** Write to [wristtalk.app@gmail.com](mailto:wristtalk.app@gmail.com).
- **WristTalk is free.** If it is useful to you, you can support it on [GitHub Sponsors](https://github.com/sponsors/grzegorz-krzyzak).

## Licence

Apache-2.0 - see [LICENSE](LICENSE). The name "WristTalk" and the icon are not covered by the
licence.
