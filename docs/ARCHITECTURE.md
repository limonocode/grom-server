# Runtime architecture

The server accepts XiaoZhi-style activation and WebSocket clients. The companion `grom-firmware` project handles the ESP32-S3 hardware. The included virtual client runs on a local computer.

## From boot to speech

1. A board checks the configured HTTPS activation path. The owner signs into the dashboard and enters a short-lived code. A subsequent check issues a one-time credential for that device. A paired board keeps its own credential.
2. On the authenticated WebSocket the peers exchange hello, audio capabilities and settings. The firmware draws a local skin and acknowledges supported wake options. A stock client can keep the smaller protocol surface.
3. The board sends 16 kHz mono Opus frames. The gateway decodes them for the voice service, then repacks returned Opus into 60 ms frames at 24 kHz. Playback starts before the end of generation. Cancellation invalidates queued output. Network loss and inactivity close the affected conversation.
4. The server attaches owner-specific context, optional tools and safety rules. Voice, tone, memory and skin preferences belong to the board. Stored facts and conversations belong to its account. Device identity cannot identify which household member is speaking.
5. The host can run simulated responses with no external API. Live speech requires explicit configuration. The dashboard records provider connection seconds separately from total device connection time. Cost figures are estimates and exclude other services.

## Reconnecting a board

The board can check a new network with an unauthenticated `GET /xiaozhi/ota/`. Both GET and HEAD leave activation codes and credentials untouched. A successful GET returns `{"ok":true,"protocol":"xiaozhi"}`.

The first activation POST after pairing returns a credential once. Later OTA checks with the same device and client identifiers return the WebSocket address without a token. The firmware should preserve its identifiers, server address and credential across updates and Wi-Fi changes. It can then open a fresh voice session with its stored credential. The server sends the saved preferences on the next settings handshake. Removing a board revokes the credential.

Speaker volume is controlled on the board through MCP. The server accepts integer levels from 0 to 100 and waits for the board to confirm the change. When the assistant speaks before calling a tool, the firmware can resume realtime listening at the first `tts.stop` while the tool result is still pending. An explicit `abort` still cancels the turn.

## Storage and operations

A single ASGI process owns the session registry, scheduler and SQLite connection. Provision a separate key vault and master key. Schema migrations protect owner data and keep search identifiers keyed. Metadata such as login names, activity timestamps and device identifiers still requires access control. Deleting a key only prevents recovery if all independent copies of that key are also retired.

Read [Deployment](DEPLOYMENT.md) for recovery, [Tools](TOOLS.md) for the background job and integration boundaries and the [acceptance matrix](TEST-MATRIX.md) for outstanding work.
