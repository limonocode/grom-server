"""Small mono PCM16/Opus binding. One websocket binary message = one packet."""

from __future__ import annotations

import ctypes as c
import ctypes.util
import sys
import weakref
from contextlib import AbstractContextManager
from pathlib import Path


def _load():
    if sys.byteorder != "little":
        raise RuntimeError("The voice gateway needs little-endian PCM16")
    name = ctypes.util.find_library("opus")
    if not name and sys.platform == "darwin":
        for path in ("/opt/homebrew/lib/libopus.dylib", "/usr/local/lib/libopus.dylib"):
            if Path(path).exists():
                name = path
                break
    if not name:
        raise RuntimeError("Install libopus0 (Debian) or opus (Homebrew)")
    return c.CDLL(name)


_lib = _load()
_ptr, _int, _buf = c.c_void_p, c.c_int, c.c_char_p
_MAX_BYTES = 4000


def _bind(name, result, *args):
    fn = getattr(_lib, "opus_" + name)
    fn.argtypes = args
    fn.restype = result
    return fn


_encoder = _bind("encoder_create", _ptr, _int, _int, _int, c.POINTER(_int))
_decoder = _bind("decoder_create", _ptr, _int, _int, c.POINTER(_int))
_encode = _bind("encode", _int, _ptr, _buf, _int, _ptr, _int)
_decode = _bind("decode", _int, _ptr, _buf, _int, _ptr, _int, _int)
_destroy_encoder = _bind("encoder_destroy", None, _ptr)
_destroy_decoder = _bind("decoder_destroy", None, _ptr)
_samples = _bind("packet_get_nb_samples", _int, _buf, _int, _int)


def duration_ms(packet: bytes) -> float:
    if not 0 < len(packet) <= _MAX_BYTES:
        raise ValueError("Invalid Opus packet length")
    samples = _samples(packet, len(packet), 48000)
    if samples <= 0 or samples > 5760:
        raise ValueError("Invalid Opus duration")
    return samples / 48


class _Codec(AbstractContextManager):
    def __init__(self, rate: int, encode: bool):
        if rate not in (8000, 12000, 16000, 24000, 48000):
            raise ValueError("Invalid Opus rate")
        self.rate = rate
        error = _int()
        handle = (
            _encoder(rate, 1, 2048, c.byref(error))
            if encode
            else _decoder(rate, 1, c.byref(error))
        )
        if not handle or error.value:
            raise ValueError(f"Cannot create Opus codec ({error.value})")
        self._handle = handle
        self.close = weakref.finalize(
            self, _destroy_encoder if encode else _destroy_decoder, handle
        )

    def __exit__(self, *args):
        self.close()

    @property
    def handle(self):
        if not self.close.alive:
            raise ValueError("Closed Opus codec")
        return self._handle


class Encoder(_Codec):
    def __init__(self, rate: int = 16000):
        super().__init__(rate, True)
        self._packet = c.create_string_buffer(_MAX_BYTES)

    def encode(self, pcm16: bytes) -> bytes:
        if len(pcm16) * 500 / self.rate not in (2.5, 5, 10, 20, 40, 60):
            raise ValueError("Expected one complete mono PCM16 frame")
        n = _encode(self.handle, pcm16, len(pcm16) // 2, self._packet, _MAX_BYTES)
        if n <= 0:
            raise ValueError(f"Opus encode error ({n})")
        return self._packet[:n]


class Decoder(_Codec):
    def __init__(self, rate: int = 24000):
        super().__init__(rate, False)
        self._capacity = rate * 120 // 1000
        self._pcm = c.create_string_buffer(self._capacity * 2)

    def decode(self, packet: bytes) -> bytes:
        duration_ms(packet)
        n = _decode(self.handle, packet, len(packet), self._pcm, self._capacity, 0)
        if n <= 0:
            raise ValueError(f"Opus decode error ({n})")
        return self._pcm[: n * 2]


class BoardAudio(AbstractContextManager):
    """Pass matching packets through. Reframe the rest of a mismatched reply."""

    def __init__(self, frame_ms: int = 60):
        if frame_ms not in (20, 40, 60):
            raise ValueError("Unsupported board frame length")
        self.frame_ms = frame_ms
        self.size = frame_ms * 48  # 24 kHz mono PCM16
        self._pending = bytearray()
        self._decoder = self._encoder = None

    def push(self, packet: bytes):
        if self._decoder is None:
            if duration_ms(packet) == self.frame_ms:
                yield packet
                return
            self._decoder = Decoder(24000)
            self._encoder = Encoder(24000)
        self._pending.extend(self._decoder.decode(packet))
        while len(self._pending) >= self.size:
            yield self._encoder.encode(bytes(self._pending[: self.size]))
            del self._pending[: self.size]

    def finish(self):
        if self._pending:
            pcm = bytes(self._pending).ljust(self.size, b"\0")
            self._pending.clear()
            yield self._encoder.encode(pcm)

    def __exit__(self, *args):
        if self._decoder:
            self._decoder.close()
            self._encoder.close()
