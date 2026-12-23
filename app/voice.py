"""Speaker voice analysis, used to choose the dubbing voice closest to the original speaker.

For every finished sentence we cut the matching PCM out of a rolling buffer and estimate the
fundamental frequency (F0, perceived pitch) with a normalised autocorrelation pitch tracker.
F0 gives a robust gender estimate (adult male ~85-155 Hz, female ~165-255 Hz) and a pitch
level; speaking rate is measured too. A tracker with hysteresis keeps the voice stable and only
switches when another speaker clearly takes over (e.g. anchor -> reporter).
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, replace

import numpy as np

SAMPLE_RATE = 16_000
BYTES_PER_SEC = SAMPLE_RATE * 2
F0_MIN, F0_MAX = 65.0, 400.0
MALE_MAX, FEMALE_MIN = 160.0, 175.0   # between the two: ambiguous, keep the current speaker


@dataclass(frozen=True)
class VoiceProfile:
    gender: str          # "male" | "female"
    f0: float            # median pitch in Hz
    level: str           # "low" | "mid" | "high" relative to the gender's typical range
    rate: float          # characters per second of the source sentence (0 if unknown)
    confidence: float    # 0..1
    persona: str | None = None  # a voice the viewer picked (config.VOICES), not measured

    def describe(self) -> str:
        if not self.f0:
            return self.gender
        return f"{self.gender}, {self.level} pitch (~{self.f0:.0f} Hz)"


def estimate_f0(pcm: bytes) -> tuple[float, float] | None:
    """Median F0 (Hz) and voiced ratio of 16 kHz mono s16le audio, or None if mostly unvoiced."""
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    frame, hop = 640, 320                      # 40 ms frames, 20 ms hop
    if len(x) < frame * 4:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(x, frame)[::hop]
    frames = frames - frames.mean(axis=1, keepdims=True)
    energy = np.sqrt((frames ** 2).mean(axis=1))
    loud = energy > max(0.01, 0.35 * np.percentile(energy, 90))
    frames = frames[loud]
    if len(frames) < 3:
        return None
    lag_min, lag_max = int(SAMPLE_RATE / F0_MAX), int(SAMPLE_RATE / F0_MIN)
    # Autocorrelation of all frames at once via FFT.
    spec = np.fft.rfft(frames, n=2 * frame, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), axis=1)[:, : lag_max + 1]
    ac = ac / np.maximum(ac[:, :1], 1e-9)
    region = ac[:, lag_min: lag_max + 1]
    peak = region.max(axis=1)
    # Avoid octave errors: take the *shortest* lag that reaches 85% of the strongest peak,
    # then climb to the local maximum next to it.
    first = (region >= 0.85 * peak[:, None]).argmax(axis=1)
    rows_all = np.arange(len(region))
    best = first.copy()
    for step in range(1, 8):
        nxt = np.clip(first + step, 0, region.shape[1] - 1)
        better = region[rows_all, nxt] > region[rows_all, best]
        best = np.where(better, nxt, best)
    peak = region[rows_all, best]
    voiced = peak > 0.45
    if voiced.sum() < 3:
        return None
    lags = best[voiced] + lag_min
    # Parabolic interpolation around the peak for sub-sample precision.
    rows = np.flatnonzero(voiced)
    left = ac[rows, np.clip(lags - 1, 0, lag_max)]
    mid = ac[rows, lags]
    right = ac[rows, np.clip(lags + 1, 0, lag_max)]
    denom = left - 2 * mid + right
    shift = np.where(np.abs(denom) > 1e-9, 0.5 * (left - right) / denom, 0.0)
    f0 = SAMPLE_RATE / (lags + np.clip(shift, -0.5, 0.5))
    return float(np.median(f0)), float(voiced.mean())


def classify(f0: float) -> tuple[str | None, str, float]:
    """(gender or None if ambiguous, pitch level, confidence)."""
    if f0 < MALE_MAX:
        gender, conf = "male", min(1.0, (MALE_MAX - f0) / 40 + 0.5)
        level = "low" if f0 < 105 else "high" if f0 > 140 else "mid"
    elif f0 > FEMALE_MIN:
        gender, conf = "female", min(1.0, (f0 - FEMALE_MIN) / 40 + 0.5)
        level = "low" if f0 < 190 else "high" if f0 > 240 else "mid"
    else:
        return None, "mid", 0.0
    return gender, level, conf


def analyze(pcm: bytes, text: str = "") -> VoiceProfile | None:
    est = estimate_f0(pcm)
    if not est:
        return None
    f0, voiced = est
    gender, level, conf = classify(f0)
    if gender is None:
        return None
    seconds = len(pcm) / BYTES_PER_SEC
    rate = len(text.replace(" ", "")) / seconds if text and seconds > 0.5 else 0.0
    return VoiceProfile(gender, f0, level, rate, round(conf * min(1.0, voiced * 2), 2))


class VoiceTracker:
    """Smooths per-sentence profiles so one speaker keeps one dubbing voice.

    The dub voice follows the speaker's gender only (male / female), never their pitch: a pitch-
    matched voice made the dubbing wobble from sentence to sentence. A speaker change needs
    2 confident sentences in a row.
    """

    CONFIDENT = 0.7

    def __init__(self) -> None:
        self.current: VoiceProfile | None = None
        self._candidate: VoiceProfile | None = None

    def update(self, profile: VoiceProfile | None) -> VoiceProfile | None:
        if profile is None:
            return self.current
        profile = replace(profile, level="mid")  # gender decides the voice, pitch doesn't
        if self.current is None:
            self.current = profile
        elif profile.gender == self.current.gender:
            self._candidate = None                          # same speaker (or same kind): keep the voice
        elif profile.confidence < self.CONFIDENT:
            self._candidate = None                          # unsure: not evidence of a new speaker
        elif self._candidate and self._candidate.gender == profile.gender:
            self.current, self._candidate = self._candidate, None   # confirmed speaker change
        else:
            self._candidate = profile
        return self.current


class PcmRing:
    """Thread-safe rolling buffer of the last `seconds` of PCM, addressable by stream time."""

    def __init__(self, seconds: float = 90.0):
        self._cap = int(seconds * BYTES_PER_SEC)
        self._buf = bytearray()
        self._start = 0                 # absolute byte offset of _buf[0]
        self._lock = threading.Lock()

    def write(self, pcm: bytes) -> None:
        with self._lock:
            self._buf += pcm
            extra = len(self._buf) - self._cap
            if extra > 0:
                del self._buf[:extra]
                self._start += extra

    def slice(self, offset_s: float, duration_s: float) -> bytes:
        a = int(offset_s * BYTES_PER_SEC) // 2 * 2
        b = int((offset_s + duration_s) * BYTES_PER_SEC) // 2 * 2
        with self._lock:
            lo, hi = max(a - self._start, 0), max(b - self._start, 0)
            return bytes(self._buf[lo:hi])
