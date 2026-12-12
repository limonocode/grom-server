"""Finite local soak. Always uses an isolated server, loopback xAI simulator and synthetic users."""

import argparse
import asyncio
import json
import resource
import socket
import sys
import time
from pathlib import Path

import uvicorn
from vboard import Board

from grokboard.app import create_app
from grokboard.config import Config

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from mock_xai import MockRealtimeServer


async def run(seconds, interval, report):
    with socket.socket() as sock, report.open("x", buffering=1) as log:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        provider = await MockRealtimeServer(binary=True, frames=20).start()
        app = create_app(Config(public_url=url, demo=True, mock_url=provider.url))
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="error", ws="websockets-sansio")
        )
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        start = time.monotonic()
        turns = 0

        def emit(status, **kwargs):
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            print(
                json.dumps(
                    dict(
                        status=status,
                        elapsed_s=round(time.monotonic() - start, 3),
                        time_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        turns=turns,
                        active=len(getattr(app.state, "online", {})),
                        upstream=provider.connected,
                        tasks=len(asyncio.all_tasks()),
                        peak_rss_kib=round(peak / 1024 if sys.platform == "darwin" else peak),
                        **kwargs,
                    )
                ),
                file=log,
            )

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if worker.done():
                        raise RuntimeError("Server exited")
                    await asyncio.sleep(0.01)
            async with Board(url) as device:
                await device.pair()
                start = time.monotonic()
                emit("running", planned_seconds=seconds, interval_s=interval)
                while time.monotonic() - start < seconds:
                    begin = time.monotonic()
                    async with device.talk():
                        await device.speak("hello")
                        result = await device.listen(interrupt=turns % 5 == 4)
                        if not result["nonzero"]:
                            raise RuntimeError("Unexpected silence")
                    async with asyncio.timeout(5):
                        while app.state.online or provider.connected:
                            await asyncio.sleep(0.01)
                    provider.received.clear()
                    provider.paths.clear()
                    turns += 1
                    emit("sample", **result)
                    await asyncio.sleep(
                        max(0, min(start + seconds, begin + interval) - time.monotonic())
                    )
            emit("completed")
        except BaseException as exc:
            emit("failed", exception=type(exc).__name__)
            raise
        finally:
            server.should_exit = True
            await asyncio.wait_for(worker, 8)
            await provider.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--seconds", type=int, default=86400)
    p.add_argument("--interval", type=int, default=60)
    args = p.parse_args()
    if args.seconds <= 0 or args.interval < 1:
        p.error("Expected positive seconds and interval")
    asyncio.run(run(**vars(args)))
