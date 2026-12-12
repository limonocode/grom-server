# Runtime architecture

The server accepts XiaoZhi-style activation and WebSocket clients. The companion `grom-firmware` project handles the ESP32-S3 hardware. The included virtual client runs on a local computer.

## From boot to speech

1. A board checks the configured HTTPS activation path. The owner signs into the dashboard and enters a short-lived code. A subsequent check issues a one-time credential for that device. A paired board keeps its own credential.
2. On the authenticated WebSocket the peers exchange hello, audio capabilities and settings. The firmware draws a local skin and acknowledges supported wake options. A stock client can keep the smaller protocol surface.
3. The board sends 16 kHz mono Opus frames. The gateway decodes them for the voice service, then repacks returned Opus into 60 ms frames at 24 kHz. Playback starts before the end of generation. Cancellation invalidates queued output. Network loss and inactivity close the affected conversation.
4. The server attaches owner-specific context, optional tools and safety rules. Voice, tone, memory and skin preferences belong to the board. Stored facts and conversations belong to its account. Device identity cannot identify which household member is speaking.
5. The host can run simulated responses with no external API. Live speech requires explicit configuration. The dashboard records provider connection seconds separately from total device connection time. Cost figures are estimates and exclude other services.

## Storage and operations

A single ASGI process owns the session registry, scheduler and SQLite connection. Provision a separate key vault and master key. Schema migrations protect owner data and keep search identifiers keyed. Metadata such as login names, activity timestamps and device identifiers still requires access control. Deleting a key only prevents recovery if all independent copies of that key are also retired.

Read [Deployment](DEPLOYMENT.md) for recovery, [Tools](TOOLS.md) for the background job and integration boundaries and the [acceptance matrix](TEST-MATRIX.md) for outstanding work.
