# Conversation and tools

The account owns private data. A paired board selects its voice, language, persona, UTC offset in minutes, memory policy, observer and optional tools. The gateway creates one `Hooks` instance per conversation. Function schemas and runtime validation use the same allowlist. Unknown tools, extra keys, invalid types, blank strings and out-of-range controls fail closed.

## Local setup

Start in `server/` with the development dependencies installed. No provider, device, outbound message or API key is required to exercise the local policies.

```sh
python -m pytest -q tests/test_{agent,layers,tools,emotions,router,background,extras,gateway_session}.py
```

1. Pair a test account with one board. Set `persona` to `default`, `coach` or `companion`. Use `change_persona` to persist a different role for the next conversation. The built-in clock uses `timezone_offset` in minutes, with a default of 180. A fixed offset does not adjust for daylight saving.
2. To install private personas, set `GB_PERSONA_DIR` to a trusted directory of small YAML files with `id` and `system_prompt`. Set `GB_LOCALE_DIR` to a trusted directory of language JSON files. Keep them outside version control, mount read-only in a container and restart after changes. Locales can supply emotion words, patterns for `facts`, `telegram_request`, `safety` and the observer's `offer`. Use only administrator-reviewed patterns.
3. Set `memory` to false for a board that should omit saved context and skip writing conversation turns. This disables the memory tools and saving new artifacts. Existing account records, reminders and the independent policies of other boards remain in effect. Use account deletion for erasure.
4. With memory enabled, try `remember`, `recall`, `forget`, `add_note` and `set_reminder`. A reminder takes `text` and `delay_seconds` from 1 through 31,536,000. Without an enabled, linked Telegram provider, new reminders arrive silently in the owner's inbox.

Use the account settings for `mode` (one of `default`, `adhd`, `learn`, `game`, `calm`) and `pity` (a support level from -10 for direct to +10 for reassuring). These settings have no voice action. Anyone speaking near a paired board may be using the same account.

The server builds instructions from the selected role, local time, up to ten facts, recent topics and a tone hint. On a new session the last two brief exchanges from the past week can restore a topic across the same owner's devices. The history used here is a separate, bounded encrypted record of up to twelve timestamped excerpts. The rolling summary uses short excerpts every five user turns. New prompts exclude summaries older than seven days and tone hints older than one hour. These time windows govern retrieval. They do not automatically delete files or chat history. Every six user turns local rules can fill missing name, city and preference fields. Explicit changes invalidate cached excerpts and the summary. Historical conversations are separate records and remain available to the owner. With `observer` enabled the model may ask one relevant follow-up about a goal or one of the next two pending reminders in the coming day. It should skip personal follow-ups for simple commands and avoid assuming outcomes. Tone is a local text heuristic. The optional `observer` first checks at turn eight and then every fourth user turn for an opportunity to offer help with saved notes. It waits at least five turns between offers. These operations are local heuristics.

An early transcript prefix selects a face from emoji or local vocabulary. Text rules redirect some explicit crisis and personal advice requests while excluding common idioms. They can miss indirect statements and depend on transcript timing. Real sound, transcripts, interruptions and the first visible face still need synchronized testing on hardware.

### Preparing older facts

Use a separate test database and fictitious owners first. Map the source account to the verified local account manually. Pass only a parsed object with allowed keys and plain text values up to 256 characters. The helper returns field names and preserves existing values.

```python
from grokboard.layers.memory import import_facts

sample = {"city": "Example City", "likes": "hiking"}
approved = import_facts(store, user_id, sample)  # dry run
# After owner review, on the same account
import_facts(store, user_id, {k: sample[k] for k in approved}, apply=True)
```

Allowed keys are `name`, `city`, `job`, `interests`, `goal`, `likes`, `family`, `pet` and `other`. This helper does not migrate devices, links, passwords, usage, reminders or history. Keep reminders on one active scheduler during a migration.

## Voice tools in this release

The board sends audio and captions through one authenticated connection. The Realtime model receives function declarations for its active session. Ask “Which tools can you use?” to trigger `list_capabilities`. It reports names and pending work without exposing configuration, keys or library identifiers. These are configuration checks. Upstream entitlement, availability and billing still depend on the account.

For an existing live installation start with this paid tool selection in the private environment and reconnect the device after updating the process.

```dotenv
GB_ENABLE_TOOLS=web_search,x_search,think_deep,calculate
```

- “Check the latest release online” uses web search. “Find a post on X” uses X search. Search results require a completed tool call and a usable HTTPS citation. X citations are restricted to X and Twitter hosts. This validates the operation and link syntax. It cannot establish the truth of a claim.
- “Calculate the sum of squares up to 50” uses xAI's [code execution service](https://docs.grok.com/developers/tools/code-execution). The user machine and the Grom host do not run the submitted code.
- A started job yields a short acknowledgment. The answer can be spoken once playback is free. The dashboard Inbox receives the result and up to five source links when memory is enabled. Ask “What was the last result?” to retrieve the latest owner result from the past 24 hours. People sharing the same account also share these results.
- The optional `GB_REALTIME_SEARCH=web_search,x_search` moves only already enabled searches into the [voice model's native tools](https://docs.grok.com/developers/model-capabilities/audio/speech-to-speech). Each search is declared once. In that mode the provider controls timing, results and citations. Direct searches bypass the server job queue, inbox, call limits and local citation checks. Leave it empty for server delivery.
- `GB_ENABLE_TOOLS=xai` selects the full built-in provider set including media. An operator must separately opt in to remote MCP. Generated files require the relevant board extension and memory. This preset can incur significant charges. Use an account with spending limits and restrict physical access to paired boards.
- `search_files` and `search_mcp` use a private `GB_REFERENCES` JSON map indexed by the exact `owner_id/device_id` pair. Each entry can contain a single `collection` identifier, an HTTPS `url` and a `read_tools` list. The [collections search](https://docs.grok.com/developers/tools/collections-search) adapter uses an existing collection. [Remote MCP](https://docs.grok.com/developers/tools/remote-mcp) requires a separately enabled `search_mcp`, a reviewed server and one to eight fixed tool names with read-only prefixes. Names cannot enforce actual permissions. Grant only read access on the service and never put credentials in the URL. No external service is preconfigured.
- Searches send the question to the selected provider. External reference servers can receive the query. Image inputs come only from the latest stored image in that account. The application never fetches a model-supplied media URL. Video output is a temporary provider link. File and account deletion do not revoke copies already delivered elsewhere. Use no personal data in a test deployment.

## Activation and outbound data

The default provider map is empty. Explicitly configured local recordings can play offline. External providers require `GB_BACKEND=live`, `XAI_API_KEY` for realtime and an explicit comma-separated `GB_ENABLE_TOOLS` list. Real requests can incur charges. Match models, access and budget with the operator before enabling them. Missing credentials or an inactive backend hide the corresponding tools.

| Server switch | Also required | Data and operation |
| --- | --- | --- |
| `weather` | No extra key | `get_weather` submits the city to [Open-Meteo geocoding](https://open-meteo.com/en/docs/geocoding-api) and uses the first match for [weather](https://open-meteo.com/en/docs). Check ambiguous place names. |
| `think_deep`, `web_search`, `x_search`, `calculate`, `search_files`, `search_mcp` | Optional `GB_REASONING_MODEL`, default `grok-4.3` | Send a question to [Grok Responses](https://docs.grok.com/developers/rest-api-reference/inference/responses) with the selected search capability when requested. |
| `telegram` | `TELEGRAM_BOT_TOKEN`, verified owner link and memory enabled for new actions | Send requested messages, documents or due reminders to the linked owner via the [Telegram Bot API](https://core.telegram.org/bots/api). |
| `make_image`, `edit_image` | Optional `GB_IMAGE_MODEL`, default `grok-imagine-image`, device extra | Send a prompt for [one image](https://docs.grok.com/developers/model-capabilities/images/generation), accept PNG or JPEG up to 8,000,000 base64 characters. |
| `ambient`, `radio` | Corresponding device extra, `GB_AUDIO_DIR` with recordings or a configured live MP3 stream for radio | Queue 16 kHz audio for the board. |
| `projector`, optional fallback for `ambient` and `radio` | `GB_MEDIA_KEY`, `GB_MEDIA_PORT`, corresponding device extra and separately installed adapter | Pass the authenticated board ID and a fixed preset to the local adapter. |

Use an administrator-controlled bot. Configure a random webhook secret of at least 16 characters in `TELEGRAM_WEBHOOK_SECRET` and direct private `/link <code>` updates to `/api/v1/integrations/telegram/confirm` over HTTPS. Request a fresh link code from the account. Keep bot tokens and codes out of logs.

Telegram requires an account record in the encrypted `links` collection under `telegram`, containing a verified `chat_id`. The model cannot select recipients. A direct request such as "Send this to Telegram" grants one `telegram_send` or `send_artifact` call for that user turn. The latter requires the ID of an artifact already stored under the same owner. The check is text based and cannot authenticate who is speaking near a board. Review the privacy implications before enabling this on a shared device.

### Device extras

Select individual names in the board's `extras` list. File-producing tools require memory. The owner can review stored artifacts in their account. Only an explicit separate send action forwards one to Telegram.

| Extra | Input and output |
| --- | --- |
| `make_table` | `rows` contains CSV with a header and matching data rows. Formula-like cells receive an apostrophe. |
| `make_diagram` | `steps` such as `Start -> Review -> Done` creates an escaped SVG flow diagram. |
| `review_week` | Up to twelve recent user excerpts in the last seven days, cleared from this view by explicit fact edits or history deletion. |
| `news` | `topic` runs an asynchronous digest via the enabled `web_search` provider. Review sources before relying on it. |
| `find_media` | `topic` collects recommendations and requests official links via the enabled `web_search` provider. |
| `edit_image`, `describe_image` | Edit or answer a question about the latest account image using `prompt`. |
| `make_video`, `animate_image` | Generate five seconds from text or the latest image with optional `GB_VIDEO_MODEL`, default `grok-imagine-video`. |
| `narrate` | Save the requested text as an MP3 using the board's voice and language. |
| `make_image` | `prompt` starts asynchronous generation. The result appears in the owner's artifacts as a data URL. |
| `ambient` | `rain`, `stream`, `stop` |
| `radio` | `groove`, `drone`, `stop` |
| `projector` | `mute`, `volume_up`, `volume_down`, `pause`, `play` |

### Playback and display

For offline playback place administrator-approved `rain.wav`, `stream.wav`, `groove.wav` and/or `drone.wav` in a private directory. Use mono signed 16-bit PCM at 16 kHz and at least 60 ms of audio. Set `GB_AUDIO_DIR` to that directory, list `ambient,radio` in `GB_ENABLE_TOOLS` and enable the desired extras on the board. Only installed presets are available. The file names are fixed and symbolic links are ignored.

For live radio, an operator may instead set `GB_RADIO_GROOVE_URL` or `GB_RADIO_DRONE_URL` to a trusted direct HTTPS MP3 stream on port 443. Local files take precedence. No credentials in the URL, redirects or playlist pages are supported. FFmpeg decodes the MP3 bytes from a pipe. The model never chooses a source URL. The gateway waits for an idle line before playback. The `queued` response acknowledges scheduling only. Voice activity, abort, stop, session timeout or a 15-minute source limit ends playback. No station recordings are distributed.

The current eyes-and-captions firmware keeps widgets off its conversation display. On other boards advertising the screen feature, weather can display the rounded temperature. `show_card` accepts up to 63 UTF-8 bytes and `set_wallpaper` accepts a slot from 0 to 6.

The external media adapter must share the application's loopback network namespace. It accepts a bearer token and JSON `{"device_id":"paired-id","preset":"rain"}` via POST to `http://127.0.0.1:<port>/v1/ambient`, `/v1/radio` or `/v1/projector`. It must independently authorize the device, map the preset to an approved operation and return `{"ok":true}` only after success. No external adapter, media recordings, station URLs or projector credentials ship in the default deployment. A missing or unreachable adapter leaves the action unavailable or reports failure.

Board MCP controls are separate. The gateway must discover and expose `self.audio_speaker.set_volume`, `self.screen.set_brightness` or `self.get_device_status` on this connection before the corresponding action is available. Levels are integers from 0 to 100. Arbitrary URLs, reboot, flashing and resource installation have no voice action.

## Delivery and failure handling

- Regular actions have a five-second timeout. The last 128 nonempty call IDs are deduplicated per conversation. A reconnect starts a new window.
- At most four slow tasks per owner and 32 per process. Time limits are 65 seconds for questions, 85 for image and speech tasks and 220 for video. With memory enabled a job can finish after the voice connection closes. Results are encrypted in the owner inbox. With memory off, pending work is cancelled at disconnect. Revocation or withdrawal of consent blocks late saves. Upstream charges may still occur. Jobs in flight do not survive a process restart. The speech queue holds up to 32 results and expires answers after ten user turns.
- A single application worker polls durable reminders every 30 seconds. Inbox delivery uses a stable record ID. Telegram reminders are claimed before network I/O. Inspect `delivering` and `unconfirmed` manually after an outage. The recipient may have received the message. There is no automatic replay of ambiguous sends. A disabled Telegram provider leaves pending Telegram reminders queued.
- Offline tests use local stores, fake callbacks and HTTP transports. Provider access, external bot linkage and delivery, hardware effects, paid latency and quality require separate live checks. Usage time alone cannot estimate all provider charges.
