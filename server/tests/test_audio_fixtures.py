"""English phrases rendered offline with eSpeak NG. The mock scripts the text."""

import asyncio
import wave
from pathlib import Path

import pytest
from test_gateway_session import START, STOP, board

from grokboard.gateway.opus import Decoder, Encoder

FIXTURES = Path(__file__).parent / "fixtures" / "audio"
PHRASES = {
    "hello.wav": "Hello, how are you?",
    "weather.wav": "What's the weather in Berlin?",
    "stop.wav": "Stop",
    "remember.wav": "Remember that I like coffee",
}


@pytest.mark.parametrize("name,text", PHRASES.items())
async def test_fixture_roundtrip(name, text, mock_xai):
    mock_xai.transcript, mock_xai.frames = text, 2
    async with board(mock_url=mock_xai.url) as b:
        with wave.open(str(FIXTURES / name), "rb") as wav, Encoder(16000) as enc:
            assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (
                16000,
                1,
                2,
            )
            b.send(START)
            while chunk := wav.readframes(960):
                b.send(enc.encode(chunk))
            b.send(STOP)
            reply = await b.until("tts", "stop")
            assert mock_xai.audio_bytes == wav.getnframes() * 2
        assert b.hooks.users == [text]
        assert b.hooks.assistants == [mock_xai.reply_text]
        packets = [packet for packet in reply if isinstance(packet, bytes)]
        assert len(packets) == 2
        with Decoder(24000) as dec:
            assert all(
                max(memoryview(dec.decode(packet)).cast("h")) > 500
                for packet in packets
            )
    await asyncio.wait_for(mock_xai.all_closed.wait(), 1)
    assert mock_xai.connected == 0
