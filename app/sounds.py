"""Soft audio feedback cues. Plays the Kolbo-generated WAV chimes via sounddevice
at a gentle, configurable volume. Falls back to a quiet winsound beep if the WAV
assets are missing."""
import logging
import wave
from platform_support import IS_MAC, data_dir
if not IS_MAC:
    import winsound
from pathlib import Path

import numpy as np
import sounddevice as sd

log = logging.getLogger("sounds")

ASSETS = Path(__file__).resolve().parent / "assets"

_enabled = True
_volume = 0.35  # gentle default (0..1)
_cache = {}


def configure(enabled: bool = True, volume: float = 0.35):
    global _enabled, _volume
    _enabled = enabled
    _volume = max(0.0, min(1.0, float(volume)))


def _load(name):
    if name in _cache:
        return _cache[name]
    path = data_dir() / "sounds" / f"{name}.wav"
    if not path.exists():
        path = ASSETS / f"{name}.wav"
    data = None
    if path.exists():
        try:
            with wave.open(str(path), "rb") as w:
                rate = w.getframerate()
                frames = w.readframes(w.getnframes())
            audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            data = (audio, rate)
        except Exception:
            data = None
    _cache[name] = data
    return data


def _play(name, fallback_freq):
    if not _enabled:
        return
    clip = _load(name)
    if clip is None:
        try:
            if not IS_MAC:
                winsound.Beep(fallback_freq, 100)
        except RuntimeError:
            pass
        return
    audio, rate = clip
    try:
        sd.play(audio * _volume, rate)
    except Exception:
        pass


def play(name):
    """Public test-play of a named cue ('start' or 'stop'), ignoring _enabled."""
    clip = _load(name)
    if clip is None:
        return
    audio, rate = clip
    try:
        sd.play(audio * _volume, rate)
    except Exception:
        pass


def import_sound(name: str, src_path: str) -> bool:
    """Convert any audio file (wav/mp3/m4a/...) into the per-user sounds subdirectory.

    Returns True on success. Reloads the cache so the new sound is used at once.
    """
    import av  # ships with faster-whisper

    if name not in ("start", "stop"):
        return False
    target = data_dir() / "sounds"
    dst = target / f"{name}.wav"
    try:
        target.mkdir(parents=True, exist_ok=True)
        container = av.open(str(src_path))
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=44100)
        chunks = []
        for frame in container.decode(stream):
            for rframe in resampler.resample(frame):
                chunks.append(rframe.to_ndarray().reshape(-1))
        container.close()
        audio = np.concatenate(chunks).astype(np.float32)
        peak = float(np.max(np.abs(audio))) or 1.0
        audio = (audio * (0.9 * 32767 / peak)).astype(np.int16)
        with wave.open(str(dst), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(audio.tobytes())
        _cache.pop(name, None)  # force reload on next play
        return True
    except Exception as e:
        log.error("import_sound failed (%s)", type(e).__name__)
        return False


def start_recording():
    _play("start", 660)


def stop_recording():
    _play("stop", 440)


def done():
    # No extra sound; the paste itself is the confirmation.
    pass


def paste_withheld():
    """One soft tone for a known pre-dispatch stop; honor mute and volume."""
    if not _enabled or _volume <= 0:
        return
    tone = _cache.get("paste_withheld")
    if tone is None:
        rate = 44100
        t = np.arange(int(0.13 * rate), dtype=np.float32) / rate
        envelope = np.minimum(1.0, t / 0.009) * np.exp(-28 * t)
        tone = (0.32 * envelope * np.sin(2 * np.pi * 740 * t), rate)
        _cache["paste_withheld"] = tone
    audio, rate = tone
    try:
        sd.play(audio * _volume, rate)
    except Exception:
        pass


def error():
    _play("stop", 220)
