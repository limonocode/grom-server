"""Record observations. Scripted answers are never evidence about model quality."""

import asyncio
import re
import time
import wave
from contextlib import ExitStack
from pathlib import Path

from grokboard.gateway.opus import Decoder, duration_ms

HELLO = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "audio" / "hello.wav"
)


class Refused(ValueError):
    """Provider returned an error for an individual capability."""


async def tail(rt):
    for _ in range(15):
        await rt.send_audio(bytes(1920))
        await asyncio.sleep(0.06)


def observe(event, row):
    """Count received event and output types. Never retain raw events or queries."""
    kind = event["type"]
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", kind):
        return
    counts = row.setdefault("event_types", {})
    counts[kind] = counts.get(kind, 0) + 1
    evidence = []
    if "web_search" in kind:
        evidence.append(kind)
    response = event.get("response") or {}
    items = [event.get("item"), *(response.get("output") or [])]
    for item in items:
        if not isinstance(item, dict):
            continue
        category = item.get("type")
        if not isinstance(category, str) or not re.fullmatch(
            r"[a-zA-Z0-9._-]{1,100}", category
        ):
            continue
        types = row.setdefault("item_types", {})
        types[category] = types.get(category, 0) + 1
        if "web_search" in category or item.get("name") == "web_search":
            evidence.append(f"{kind}/{category}")
    if evidence:
        row["search_event"] = True
        row["search_evidence"] = sorted(set(row.get("search_evidence", []) + evidence))


async def observed(rt, row):
    async for event in rt.events():
        observe(event, row)
        yield event


async def text(rt, prompt):
    await rt.send(
        {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": prompt}],
            },
        }
    )
    await rt.send({"type": "response.create"})


async def capture(events, row, wav, *, abort=None):
    started = time.monotonic()
    lengths, transcript = set(), ""
    with Decoder() as decoder:
        async for event in events:
            kind = event["type"]
            if kind == "error":
                raise Refused("Provider rejected a probe")
            if kind == "audio":
                packet = event["packet"]
                row.setdefault("first", "audio")
                row.setdefault(
                    "first_audio_ms", round((time.monotonic() - started) * 1000, 1)
                )
                lengths.add(duration_ms(packet))
                pcm = decoder.decode(packet)
                if wav:
                    wav.writeframesraw(pcm)
                if abort:
                    await abort()
                    abort = None
            if kind.endswith("audio_transcript.delta"):
                row.setdefault("first", "transcript")
                transcript = (transcript + event["delta"])[:512]
            if kind.endswith("audio_transcript.done") and event.get("transcript"):
                transcript = event["transcript"][:512]
            if kind == "response.done":
                row["status"] = event.get("response", {}).get("status")
                if not lengths and row["status"] != "cancelled":
                    raise Refused("Missing audio in voice response")
                row["opus_ms"] = sorted(lengths)
                row["transcript"] = transcript
                row["cancelled"] = (
                    event.get("response", {}).get("status") == "cancelled"
                )
                return
    raise ConnectionError("Missing response.done")


async def update(rt, events, **fields):
    await rt.send({"type": "session.update", "session": fields})
    async for event in events:
        if event["type"] == "error":
            raise Refused("Provider rejected session.update")
        if event["type"] == "session.updated":
            return event.get("session", {})
    raise ConnectionError("Missing session.updated")


async def silence(events, live):
    try:
        async with asyncio.timeout(90 if live else 0.09):
            async for event in events:
                if event["type"] in ("error", "audio", "response.created"):
                    raise Refused("Unexpected provider activity during silence")
            raise ConnectionError("Early close during silence")
    except TimeoutError:
        return


async def probe(rt, case, row, *, live):
    events = observed(rt, row)
    async for ev in events:
        if ev["type"] == "session.updated":
            break
        if ev["type"] == "error":
            raise ValueError("Provider rejected the initial session")
    else:
        raise ConnectionError("Missing initial session.updated")
    if case == "V9":
        await silence(events, live)
        return
    sending = None
    with ExitStack() as stack:
        wav = None
        if row.get("wav"):
            target = stack.enter_context(
                await asyncio.to_thread(Path(row["wav"]).open, "xb")
            )
            wav = stack.enter_context(wave.open(target, "wb"))
            wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        if case in ("V5", "V6"):
            with wave.open(str(HELLO), "rb") as spoken:
                if (
                    spoken.getframerate(),
                    spoken.getnchannels(),
                    spoken.getsampwidth(),
                ) != (16000, 1, 2):
                    raise ValueError("Expected mono PCM16 at 16 kHz")
                row["pcm_bytes"] = 0
                while chunk := spoken.readframes(960):
                    await rt.send_audio(chunk)
                    row["pcm_bytes"] += len(chunk)
                    if live:
                        await asyncio.sleep(0.06)
                if live:
                    # In server VAD mode keep feeding silence to signal the end of speech.
                    sending = asyncio.create_task(tail(rt))
                else:
                    await rt.commit()
        elif case == "V1":
            await update(rt, events, instructions="Answer only with cobalt.")
            await text(rt, "Give the codeword.")
        elif case == "V2":
            await text(rt, "Acknowledge my background job.")
        elif case == "V3":
            await text(rt, "Count from one to twenty.")
        elif case == "V4":
            await text(rt, "Start with a smiling emoji and say good morning.")
        elif case == "V7":
            await text(rt, "Say Good morning.")
        elif case == "V8":
            row["search_event"] = False
            await text(
                rt,
                "Use web_search exactly once to find the newest news release at nasa.gov today. "
                "Reply with only its date, a short title, and one direct nasa.gov source URL. "
                "If you cannot search, say unavailable. Do not rely on memory.",
            )
        try:
            await capture(events, row, wav, abort=rt.cancel if case == "V3" else None)
        finally:
            if sending:
                sending.cancel()
                await asyncio.gather(sending, return_exceptions=True)
        if case not in ("V1", "V2", "V3", "V7"):
            return
        if case == "V1":
            await update(rt, events, instructions="Answer only with amber.")
            await text(rt, "Give the codeword.")
        elif case == "V7":
            ack = await update(rt, events, voice="eve")
            row["acknowledged_voice"] = ack.get("voice")
            await text(rt, "Say Good morning.")
        else:
            if case == "V2":
                await asyncio.sleep(0.25)
            await rt.force_message(
                "Your report is ready." if case == "V2" else "Stopped."
            )
        row["follow_up"] = {}
        await capture(events, row["follow_up"], wav)
