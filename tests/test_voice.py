import numpy as np
import pytest

from app.voice import PcmRing, VoiceProfile, VoiceTracker, analyze, classify

SR = 16_000


def synth_voice(f0: float, seconds: float = 3.0, weak_fundamental: bool = False) -> bytes:
    rng = np.random.default_rng(0)
    t = np.arange(int(SR * seconds)) / SR
    phase = 2 * np.pi * np.cumsum(f0 * (1 + 0.02 * np.sin(2 * np.pi * 5 * t))) / SR
    sig = sum(((0.15 if k == 1 and weak_fundamental else 1) / k) * np.sin(k * phase) for k in range(1, 12))
    sig = sig * 0.5 * (1 + np.sin(2 * np.pi * 3 * t)) + 0.02 * rng.standard_normal(len(t))
    return (sig / np.abs(sig).max() * 0.5 * 32767).astype("<i2").tobytes()


@pytest.mark.parametrize("f0,gender", [(95, "male"), (125, "male"), (150, "male"),
                                       (200, "female"), (230, "female"), (280, "female")])
def test_pitch_and_gender(f0, gender):
    for weak in (False, True):  # weak fundamental must not cause octave errors
        p = analyze(synth_voice(f0, weak_fundamental=weak), "hello there everyone")
        assert p is not None and p.gender == gender
        assert abs(p.f0 - f0) < 3


def test_silence_and_ambiguous():
    assert analyze(bytes(SR * 2 * 2)) is None
    assert classify(168)[0] is None


def mk(gender, conf=0.9):
    return VoiceProfile(gender, 120 if gender == "male" else 210, "mid", 0, conf)


def test_tracker_needs_two_confident_sentences_to_switch():
    t = VoiceTracker()
    assert t.update(mk("male")).gender == "male"
    assert t.update(mk("female")).gender == "male"      # one sentence: could be noise
    assert t.update(mk("female")).gender == "female"    # confirmed change
    assert t.update(None).gender == "female"


def test_tracker_keeps_one_voice_per_speaker():
    t = VoiceTracker()
    first = t.update(VoiceProfile("male", 100, "low", 0, 0.9))
    assert first.level == "mid"                                            # the voice follows gender only
    assert t.update(VoiceProfile("male", 150, "high", 0, 0.9)) is first   # same speaker: same voice
    t.update(VoiceProfile("female", 200, "mid", 0, 0.5))                  # unsure sentences never switch
    assert t.update(VoiceProfile("female", 200, "mid", 0, 0.5)) is first
    t.update(VoiceProfile("female", 200, "mid", 0, 0.9))
    t.update(VoiceProfile("male", 110, "mid", 0, 0.9))                    # interrupted: start counting again
    assert t.update(VoiceProfile("female", 210, "mid", 0, 0.9)) is first


def test_ring_slices_by_stream_time():
    ring = PcmRing(seconds=1.0)
    ring.write(bytes(range(256)) * 250)        # 64000 bytes = 2 s, only the last 1 s kept
    assert len(ring.slice(1.0, 0.5)) == 16_000
    assert ring.slice(0.0, 0.5) == b""         # already dropped
