"""Only compare times from the same clock. Never infer audibility from a send."""

import time
from collections import deque


def ms():
    return time.monotonic_ns() / 1_000_000


class Timings:
    def __init__(self):
        self.rows = deque(maxlen=128)
        self.current = None
        self.turn = 0

    def voiced(self):
        if self.current is None:
            self.turn += 1
            self.current = {
                "turn_id": self.turn,
                "speech_end_ms": None,
                "last_voice_tx_ms": None,
                "first_audio_rx_ms": None,
                "first_audio_tx_ms": None,
                "audible_start_ms": None,
            }
        self.current["last_voice_rx_ms"] = ms()
        return self.current

    def first_audio(self):
        row, self.current = self.current, None
        if row is not None:
            row["first_audio_rx_ms"] = ms()
        return row

    def sent(self, row):
        if row and row["first_audio_tx_ms"] is None:
            row["first_audio_tx_ms"] = ms()
            self.rows.append(row)

    def external_pair(self, message):
        # Both endpoints must come from the same external recorder or device.
        ident = message.get("turn_id")
        start = message.get("speech_end_ms")
        end = message.get("audible_start_ms")
        if type(ident) is not int or any(
            type(t) not in (int, float) for t in (start, end)
        ):
            return
        if not (0 <= start <= end < 2**53 and end - start <= 120000):
            return
        for row in reversed(self.rows):
            if row["turn_id"] == ident and row["speech_end_ms"] is None:
                row.update(speech_end_ms=start, audible_start_ms=end)
                return
