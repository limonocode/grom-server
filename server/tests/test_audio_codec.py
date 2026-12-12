"""The board sends one raw mono Opus packet in each websocket frame."""

import math
import struct

import pytest

from grokboard.gateway.opus import BoardAudio, Decoder, Encoder, duration_ms


def tone(rate, ms):
    samples = (
        int(9000 * math.sin(i * 2 * math.pi * 440 / rate))
        for i in range(rate * ms // 1000)
    )
    return struct.pack(f"<{rate * ms // 1000}h", *samples)


@pytest.mark.parametrize("rate", [16000, 24000])
@pytest.mark.parametrize("ms", [20, 40, 60])
def test_one_complete_frame(rate, ms):
    with Encoder(rate) as encoder, Decoder(rate) as decoder:
        packet = encoder.encode(tone(rate, ms))
        assert duration_ms(packet) == ms
        pcm = decoder.decode(packet)
        assert len(pcm) == rate * ms // 500
        assert max(memoryview(pcm).cast("h")) > 1000
    with pytest.raises(ValueError):
        decoder.decode(packet)
    with pytest.raises(ValueError):
        encoder.encode(tone(rate, ms))


def test_reject_invalid_frames():
    with Encoder() as encoder, Decoder() as decoder:
        for missing in (b"", b"\x00", b"xx" * 7):
            with pytest.raises(ValueError):
                encoder.encode(missing)
        for packet in (b"", b"\x03", b"1234" * 5000):
            with pytest.raises(ValueError):
                decoder.decode(packet)
            with pytest.raises(ValueError):
                duration_ms(packet)


def test_native_60ms_passthrough_and_20ms_repacking():
    with Encoder(24000) as enc, BoardAudio() as adapter:
        native = enc.encode(tone(24000, 60))
        assert list(adapter.push(native)) == [native]
        short = enc.encode(tone(24000, 20))
        assert not list(adapter.push(short))
        assert not list(adapter.push(short))
        [packet] = list(adapter.push(short))
        assert duration_ms(packet) == 60
        assert list(adapter.finish()) == []


def test_padded_last_syllable_is_not_dropped():
    with Encoder(24000) as enc, BoardAudio() as adapter:
        short = enc.encode(tone(24000, 20))
        assert list(adapter.push(short)) == []
        [packet] = list(adapter.finish())
        assert duration_ms(packet) == 60
        assert list(adapter.finish()) == []
