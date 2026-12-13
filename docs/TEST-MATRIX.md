# Server test coverage

Run the [verification commands](../README.md) from a source checkout. The default suite uses synthetic accounts and a local voice simulator. Optional live experiments have a separate entry point and explicit cost controls.

| Area | Evidence | Requires a separate check |
|---|---|---|
| Pairing and access | [Protocol](../server/tests/test_device_protocol.py), [accounts](../server/tests/test_accounts.py) | HTTPS, WSS, real device credential persistence and reset |
| Audio and interruption | [Gateway](../server/tests/test_gateway_session.py), [fixtures](../server/tests/test_audio_fixtures.py), [codec](../server/tests/test_audio_codec.py) | Acoustic latency, echo, microphone and speaker performance |
| User and assistant captions | [Gateway](../server/tests/test_gateway_session.py) | Legibility on a physical display and word timing |
| Memory and actions | [Conversation](../server/tests/test_layers.py), [background jobs](../server/tests/test_background.py), [extras](../server/tests/test_extras.py) | Live delivery, data retention and provider costs |
| Storage and recovery | [Storage](../server/tests/test_storage.py), [restore drill](../server/tests/test_backup.py) | Off-host snapshots, full key inventory and recovery on the target host |
| English interface and skins | [Locales](../server/tests/test_locale.py), [poster assets](../server/tests/test_skin_assets.py) | Manual review of desktop, mobile and device layouts |
| Socket lifecycle | [End-to-end scenarios](../e2e/README.md), [short soak](../server/tests/test_soak.py) | Long-running use under realistic network conditions |
| Provider behavior | [Bridge](../server/tests/test_realtime_bridge.py), [voice runner](../server/tests/test_voice_bench.py) | [Live experiments](VOICE-BENCH.md) and billing reconciliation |

## Known limits

- Audio can begin before the final user transcript arrives. A late policy redirect may follow a few already transmitted frames.
- Duplicate tool calls are tracked within one conversation. Replaying a request in a new connection can create another reminder.
- Deleting a fact clears the current fact and cached summary. A newly generated weekly review can still quote the original conversation until history is cleared. Voice tools accept a fixed list of keys. Use the dashboard to remove other keys.
- The demo client only supports loopback HTTP and WebSocket. Validate a deployed HTTPS and WSS endpoint separately with an invited test account and a compatible client.
- The usage view estimates the voice connection cost. It does not reconcile charges for optional integrations.

## Dual-board voice tools

Use `tests/test_agent.py` for HTTP contracts, scoped references, opt-out, cancellation, delayed work and follow-up checks. `tests/test_gateway_session.py` drives real Opus packets and a loopback Realtime peer through the function-call and delayed-answer sequence. `tests/test_device_protocol.py` checks both hardware hints, settings and dashboard controls. The paired firmware suite also runs the C wire adapter against this gateway. Provider-specific media formats, spoken tone, background noise and physical controls need live acceptance before a stable release.
