"""Energy-based VAD + end-of-utterance endpointing on 20 ms PCM16 frames.

Deliberately simple: RMS energy with an onset requirement and a trailing
silence window. It is what drives `vad_end_of_speech` and barge-in detection
in the streaming pipeline. Tuning against real telephony audio is NOT TESTED.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass


@dataclass
class VadConfig:
    frame_ms: int = 20
    energy_threshold: int = 500      # RMS on int16 samples
    start_frames: int = 2            # consecutive voiced frames to open speech
    end_silence_ms: int = 500        # trailing silence -> end of utterance


def frame_rms(frame: bytes) -> float:
    n = len(frame) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", frame[: n * 2])
    return math.sqrt(sum(s * s for s in samples) / n)


class EnergyVad:
    def __init__(self, cfg: VadConfig | None = None):
        self.cfg = cfg or VadConfig()
        self.in_speech = False
        self._voiced_run = 0
        self._silence_run = 0
        self.speech_frames_seen = 0
        self.utterance_frames: list[bytes] = []
        self.last_utterance: bytes = b""

    def push(self, frame: bytes) -> list[str]:
        """Feed one 20 ms frame; returns events: 'speech_start' / 'speech_end'."""
        events: list[str] = []
        rms = frame_rms(frame)
        voiced = rms >= self.cfg.energy_threshold
        if not self.in_speech:
            if voiced:
                self._voiced_run += 1
                if self._voiced_run >= self.cfg.start_frames:
                    self.in_speech = True
                    self._voiced_run = 0
                    self._silence_run = 0
                    self.speech_frames_seen = 0
                    self.utterance_frames = []
                    events.append("speech_start")
            else:
                self._voiced_run = 0
        if self.in_speech:
            self.utterance_frames.append(frame)
            self.speech_frames_seen += 1
            if voiced:
                self._silence_run = 0
            else:
                self._silence_run += 1
                if self._silence_run * self.cfg.frame_ms >= self.cfg.end_silence_ms:
                    self.in_speech = False
                    self._silence_run = 0
                    self.last_utterance = b"".join(self.utterance_frames)
                    self.utterance_frames = []
                    events.append("speech_end")
        return events
