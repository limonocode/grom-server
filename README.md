# Grom Server

The default branch includes device reconnection and the Zhengchen profile. [Grom Desk](https://github.com/limonocode/grom-desk) adds a separate Mac route for an existing Grok Bot conversation and [MCP results](https://github.com/limonocode/grom-desk/blob/main/docs/MCP.md). Use [Grom Doctor](https://github.com/limonocode/grom-doctor) to check the board and candidate image locally. The standard gateway below starts Voice API sessions.

A self-hosted voice server for XiaoZhi-compatible boards. Pair a device, choose its voice and appearance, and control what the assistant remembers. The dashboard, device gateway and background reminders run in one Python process. The default demo uses test audio and works without an API key.

**Status** · Pre-release. The included virtual board exercises pairing, streaming audio, interruption and reconnection on loopback. Physical audio quality, device provisioning and deployment depend on your hardware and network.

## Version 0.2.0-alpha.1

The same gateway serves the round SpotPear 1.28 and square Zhengchen 1.54 profiles. Pairing, speech and captions use the shared [Grom firmware](https://github.com/limonocode/grom-firmware). The dashboard exposes the appropriate activation controls after the device reports its profile. The square board learns its wake phrase locally.

The [operator guide](docs/TOOLS.md) covers web and X search, provider-side calculations, scoped document lookup, image and video tools, speech files and per-owner results. Network tools require an explicit live deployment. The test suite uses synthetic inputs and a local Realtime peer.

## Run the offline demo

Install Python 3.11 or newer and the system Opus library. On Debian or Ubuntu the library package is `libopus0`. On macOS use `brew install opus`. FFmpeg enables MP3 playback tests. Start from the root of this checkout.

```sh
cd server
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
python -m grokboard --check
python -m grokboard --demo --port 8080
```

Open `http://127.0.0.1:8080/` and choose **Open demo**. The account is shared and temporary. Use sample information. Restarting clears the demo.

In a second terminal at the repository root, send a recorded test phrase through the gateway.

```sh
cd server
.venv/bin/python -m tools.virtual_board.vboard --turns 1 --pace
```

The client prints a JSON report. A successful mock turn contains 20 Opus frames. The timing covers the interval between the end of the input and the first packet. The mock replies with a tone and scripted captions.

## Choose a look

| Clouds | Internet 2000 | Internet 3010 |
|---|---|---|
| ![Clouds](server/grokboard/web/static/skins/sky.png) | ![Internet 2000](server/grokboard/web/static/skins/web2000.png) | ![Internet 3010](server/grokboard/web/static/skins/web3010.png) |

Open the [interactive preview](docs/skins/index.html) locally to compare listening, speaking and standby states. The dashboard shows the posters. On the round display the selected style changes the eyes. The words heard appear above them and the spoken reply below. The companion [grom-firmware](https://github.com/limonocode/grom-firmware) project provides the ESP32-S3 application. You can run all server tests without it.

## Connect a board

1. Follow [Deployment and recovery](docs/DEPLOYMENT.md) to create a persistent instance with a private master key, HTTPS and WSS. Register the owner by invitation.
2. Point a compatible client at the server's `/xiaozhi/ota/` endpoint. Enter the pairing code in the dashboard. The board must save the credential returned after pairing.
3. Select a skin and voice, then check whether the device acknowledged the settings. Test the offline backend first.
4. For live speech, supply a server-side `XAI_API_KEY` and explicitly select `GB_BACKEND=live`. Live operation sends data to the provider and can incur charges. Voice previews require a separate local cache. Read [Security and privacy](SECURITY.md) before using personal data.

## Verify the checkout

From the repository root after installing the development dependencies, run the server and end-to-end suites together.

```sh
cd server
.venv/bin/ruff check grokboard tests tools ../e2e
.venv/bin/python -m pytest -q tests ../e2e
```

- [Architecture and device protocol](docs/ARCHITECTURE.md)
- [Memory, reminders and optional integrations](docs/TOOLS.md)
- [Test coverage and known limits](docs/TEST-MATRIX.md)
- [Voice experiments and timing](docs/VOICE-BENCH.md)
- [End-to-end tests](e2e/README.md)

The Python module is named `grokboard`. This checkout includes the English interface, local artwork, synthetic audio fixtures and deployment templates. Hardware build tools are separate.

## Included media

The three illustrated posters were generated for this project. The display uses the firmware renderer for the eyes and text. The test suite uses offline synthetic English [voice fixtures](server/tests/fixtures/audio/README.md).

## License

[MIT](LICENSE). Third-party dependencies retain their respective licenses.
