# End-to-end tests

From the repository root, install the [server development dependencies](../README.md) and run the loopback scenarios.

```sh
cd server
.venv/bin/python -m pytest -c pyproject.toml -q ../e2e
```

The suite starts temporary local servers on free ports. It checks an early audio packet before generation finishes, interruption followed by a new turn, inactivity despite pings, reconnection with an existing token and saved settings, and acknowledgement or rejection of wake settings. The volume tests send the same automatic listening request as the firmware after a spoken introduction. They check levels 0, 35 and 100 and a speaker error through the simulated provider.

The tests use synthetic users and prerecorded English phrases. No physical board or provider credentials are needed.
