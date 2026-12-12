"""Small, bounded voice experiments. No external traffic by default."""

import argparse
import asyncio
import math
import os
import time
from pathlib import Path

import websockets

from grokboard.realtime import RealtimeBridge

from .probes import Refused, probe

ENDPOINT = "wss://api.x.ai/v1/realtime?model=grok-voice-3.0"
CASES = tuple(f"V{i}" for i in range(1, 10))
# Millidollars. Reserve two typed prompts per connection, including forced text.
VOICE_PER_MINUTE = 80
TEXT_INPUT = 4
SEARCH_RESERVE = 50


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", help="Explicit selection, e.g. V3 V6")
    parser.add_argument(
        "--live", action="store_true", help="Allow the paid xAI endpoint"
    )
    parser.add_argument("--max-usd", type=float)
    parser.add_argument("--max-seconds", type=int)
    parser.add_argument(
        "--allow-search", action="store_true", help="Allow paid web search in V8"
    )
    parser.add_argument(
        "--audio-dir", type=Path, help="Save reply WAVs without overwriting"
    )
    return parser.parse_args(argv)


def reservation(args):
    chosen = args.cases or CASES
    if len(set(chosen)) != len(chosen) or not set(chosen) <= set(CASES):
        raise ValueError("Select each experiment once from V1 through V9")
    plan = [
        (case, level, 94 if case == "V9" else 15)
        for case in chosen
        for level in (("none", "high") if case == "V5" else ("none",))
    ]
    seconds = sum(limit for _, _, limit in plan)
    cost = sum(
        math.ceil(limit * VOICE_PER_MINUTE / 60) + 2 * TEXT_INPUT
        for _, _, limit in plan
    )
    if "V8" in chosen:
        cost += SEARCH_RESERVE
    if args.live:
        if not args.cases:
            raise ValueError("Live probes require explicit cases")
        if "V8" in chosen and not args.allow_search:
            raise ValueError("V8 additionally requires --allow-search")
        if not args.max_seconds or args.max_seconds < seconds:
            raise ValueError(f"Reserve {seconds} seconds or select fewer probes")
        if (
            not args.max_usd
            or not math.isfinite(args.max_usd)
            or args.max_usd < cost / 1000
        ):
            raise ValueError(
                f"Estimated reservation is USD {cost / 1000:.3f}. Reduce the selection or check the budget"
            )
    return plan, seconds, cost / 1000


async def run_one(args, case, level, limit, url, key, report):
    rows = report["cases"].setdefault(case, [])
    index = len(rows) + 1
    row = {"reasoning": level}
    rows.append(row)
    if args.audio_dir:
        row["wav"] = str(args.audio_dir / f"{case}-{index}.wav")
    rt = RealtimeBridge(
        url,
        key,
        binary=True,
        live=args.live,
        reasoning=level,
        instructions="Use one short English sentence unless asked to count.",
        voice="carina",
        language="en",
        tools=[{"type": "web_search"}] if case == "V8" else [],
    )
    started = time.monotonic()
    rt.elapsed = lambda elapsed: row.update(socket_seconds=round(elapsed, 3))
    try:
        # Keep a close-handshake margin inside the individual and global limits.
        async with asyncio.timeout(limit - 1), rt:
            await probe(rt, case, row, live=args.live)
    except Refused as exc:
        row["error"] = str(exc)
    except TimeoutError:
        row["error"] = "Time limit"
    finally:
        row["seconds"] = round(time.monotonic() - started, 3)
        row["closed"] = rt.ws is not None and rt.ws.close_code is not None


async def execute(args):
    plan, seconds, amount = reservation(args)
    report = {
        "mode": "live" if args.live else "loopback",
        "reserved_seconds": seconds,
        "estimated_usd": amount if args.live else 0,
        "live_reservation_usd": amount,
        "cases": {},
    }
    key, server = "", None
    if args.live:
        key = os.getenv("XAI_API_KEY", "").strip()
        if not key:
            raise ValueError("Missing XAI_API_KEY")
        url = ENDPOINT
    if args.audio_dir:
        args.audio_dir.mkdir(parents=True, exist_ok=True)
        for case, level, _ in plan:
            if (args.audio_dir / f"{case}-{2 if level == 'high' else 1}.wav").exists():
                raise ValueError("Choose a fresh audio directory")
    if not args.live:
        from tests.mock_xai import MockRealtimeServer

        server = await MockRealtimeServer(binary=True, frames=3).start()
        url = server.url
    try:
        async with asyncio.timeout(seconds):
            for case, level, limit in plan:
                if server and case == "V3":
                    server.allow_done.clear()
                await run_one(args, case, level, limit, url, key, report)
    except (ValueError, KeyError, OSError, websockets.WebSocketException) as exc:
        report["stopped"] = type(exc).__name__
        if isinstance(exc, websockets.InvalidStatus):
            report["http_status"] = exc.response.status_code
    finally:
        if server:
            await server.stop()
    return report
