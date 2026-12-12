# End-to-end tests

From the repository root, install the [server development dependencies](../README.md) and run the five loopback scenarios.

```sh
cd server
.venv/bin/python -m pytest -q ../e2e
```

The suite starts temporary local servers on free ports. It checks an early audio packet before generation finishes, interruption followed by a new turn, inactivity despite pings, reconnection with an existing token, and acknowledgement or rejection of wake settings. It uses synthetic users, prerecorded English phrases and a simulated provider. No physical board or provider credentials are needed.
