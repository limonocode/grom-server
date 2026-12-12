# Voice experiments and timing

Run these commands from the **server** directory in a source checkout with the development dependencies and system libopus. The default exercise creates a temporary WebSocket simulator on 127.0.0.1. It ignores API keys and provider URLs in the environment. The simulator returns scripted transcripts and tones. Its only purpose is to test the protocol and measurement code. The optional output directory must be fresh. No WAV is written by default.

```sh
.venv/bin/python -m tools.voice_bench
.venv/bin/python -m tools.voice_bench V3 V4 V6
.venv/bin/python -m pytest -q tests/test_voice_bench.py tests/test_gateway_session.py
```

## Interpreting the report

| Case | What runs | Evidence to inspect |
|---|---|---|
| V1 | Change instructions between two identical text prompts on a single socket | Look for cobalt followed by amber in the two transcripts. |
| V2 | Inject a delayed result after a completed reply | Listen for exactly one follow-up sentence. The scripted pause is 250 ms. |
| V3 | Cancel a count after the first packet, then request a forced phrase | Check cancellation status and listen for a stale tail or a missing follow-up. Firmware echo rejection needs hardware. |
| V4 | Ask for a smile emoji and a spoken greeting | Compare the first audio and transcript events. Listen for a spoken emoji in the WAV. |
| V5 | Play the same English WAV into two connections with reasoning set to none and high | Compare first audio latency, correctness and transcript. A single pair does not establish a performance advantage. |
| V6 | Stream mono PCM16 at 16 kHz, inspect each returned Opus packet and decode at 24 kHz | Check the byte count, packet durations and rendered WAV. The gateway also tests repacking short frames. |
| V7 | Switch voice from Carina to Eve in one session | Compare the acknowledged voice with both audible replies. |
| V8 | Offer web search and request a recent NASA release with date and source URL | Check the date, URL, event and output item types. A missing search marker leaves actual invocation unverified. |
| V9 | Keep the socket quiet for 90 s, then close it | Inspect elapsed socket time and closure. Compare provider usage separately. Loopback accelerates the pause to 90 ms. |

The JSON report lists the requested cases. The event_types and item_types counts omit payloads. Binary frames are grouped as audio. Search evidence requires a provider event, a matching output item or a named function call. Mentioning a search in the transcript or advertising a tool cannot prove invocation. Only the provider can confirm billed actions. The [voice events reference](https://docs.grok.com/developers/rest-api-reference/inference/voice) describes generic response items and does not guarantee a dedicated web search event. Each row represents one connection. V5 has two rows. Audio files use the case and connection number. A second utterance on the same connection is appended to its WAV. An individual refusal or time limit sets an error. Transport failure stops further calls. A nonzero process exit may still include a partial report. Check every row before drawing conclusions. A successful process exit does not grade the spoken words, voice identity, reasoning quality or the provider bill.

## Paid operation

Live connections require an explicit selection of cases, the live switch, a finite cost estimate ceiling, sufficient time and an existing server-side `XAI_API_KEY`. Never put the key on the command line. V8 additionally requires the search switch. The live endpoint and model are fixed. Each probe runs once with no retries or redirects.

The following examples incur costs and should only be run with authorization for the selected cases.

```sh
.venv/bin/python -m tools.voice_bench V6 --live --max-seconds 15 --max-usd 0.03
.venv/bin/python -m tools.voice_bench V1 V2 V3 V4 V5 V6 V7 V8 V9 --live \
  --allow-search --max-seconds 240 --max-usd 0.50 --audio-dir /tmp/voice-bench-new
```

The runner reserves 15 seconds per connection and 94 seconds for V9, including a close margin. The full run reserves 229 seconds across ten connections. Local timers apply to each connection and the whole run. The USD preflight estimate uses USD 0.08 per minute, two text inputs at USD 0.004 each per connection and an extra USD 0.05 reserve for the optional search experiment. It rounds the voice component up to whole millidollars per socket. The total reservation is USD 0.436. The estimate cannot enforce a provider invoice cap. Tool fan-out, billing granularity and rate changes can affect charges. Recheck [provider pricing](https://docs.grok.com/developers/pricing) and the [voice session protocol](https://docs.grok.com/developers/model-capabilities/audio/speech-to-speech) before a paid run.

## Timing a physical turn

The gateway exposes an in-memory ring of the latest 128 rows on `hooks.timings`. The middle three timestamps use the server monotonic clock in milliseconds. A laboratory client opts in with `features.timing=true` in hello and receives a numeric `turn_id` on TTS start. An instrumented client can submit both outer timestamps from a single acoustic recording or synchronized device clock. A playback enqueue timestamp does not establish when the speaker produced sound.

```json
{"type":"timing","turn_id":1,"speech_end_ms":12230.3,"audible_start_ms":13520.6}
```

| Mark | Field | Measurement |
|---|---|---|
| T1 | speech_end_ms | End of human speech, external clock |
| T2 | last_voice_tx_ms | Last voice-bearing frame sent to the upstream socket |
| T3 | first_audio_rx_ms | First returned audio packet accepted for the reply |
| T4 | first_audio_tx_ms | First encoded audio packet sent to the board |
| T5 | audible_start_ms | First audible response, same external clock as T1 |

Use T5 minus T1 for perceived latency. Use T3 minus T2 and T4 minus T3 to diagnose the server path. Never subtract timestamps across the two clocks. Missing measurements stay null. The additional last_voice_rx_ms field is the server receipt time of the latest input crossing the amplitude threshold. It is only a proxy for the end of speech. For local echo or tone synthesis T2 is absent and T3 measures local availability. The first valid external pair per turn wins. The gateway makes no claim that the device clock is calibrated.

The accumulated `hooks.realtime_seconds` covers the lifetime of each established upstream socket through close. Local echo and built-in mock have no upstream socket. The loopback simulator's elapsed seconds are for measurement only. Disconnected board time, provider socket time and billed units are distinct.

Full acceptance still needs 30 comparable physical turns, matching acoustic endpoints, p50/p90/p95, quiet-room and noisy-room interruption tests, a 20 ms versus 60 ms comparison, and the long-duration stability run. Keep these records separate from loopback results.

## Two-line captions

A board can send `"features":{"captions":true}` in its hello. The server then requests `grok-transcribe` for [cumulative transcription updates](https://docs.grok.com/developers/rest-api-reference/inference/voice). A client that omits this capability keeps the original XiaoZhi messages and transcription configuration. Reports from the loopback mock contain scripted recognition and should only be used to check delivery.

Each message below replaces the entire indicated line. The first empty user line for a new turn clears **both** lines. A correction can change earlier words. A board should discard events from older turns and reset its turn counter when a new hello assigns a different session identifier.

```json
{"type":"caption","session_id":"example","turn_id":1,"role":"user","text":""}
{"type":"caption","session_id":"example","turn_id":1,"role":"user","text":"My blue car"}
{"type":"caption","session_id":"example","turn_id":1,"role":"user","text":"My blue cart"}
{"type":"caption","session_id":"example","turn_id":1,"role":"assistant","text":"I heard"}
{"type":"caption","session_id":"example","turn_id":1,"role":"assistant","text":"I heard you."}
```

The counter starts at one per socket. Senders retain at most 1024 UTF-8 bytes per role. Long lines roll forward at a word boundary when possible. A single overlong word is clipped on a character boundary. Control characters turn into spaces. Tool arguments and tool results are excluded. When captions are negotiated, use them exclusively for the two lines. The normal STT event still carries the final recognition, and TTS sentence_start has an empty text field.

The assistant line starts after the first outgoing audio frame. At roughly 120 ms intervals the gateway reveals a prefix using the duration of audio already sent. Before the final duration is known it estimates reading progress. Afterward it uses the fraction of total audio sent. The final correction arrives before TTS stop. An interrupted response never flushes its remaining text. This timing approximates speech because the provider supplies neither acoustic playback marks nor word timestamps. Test visible synchronization with a physical speaker and compare it with the electronic timestamps separately.
