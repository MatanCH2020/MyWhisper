"""Microphone recording via sounddevice -> float32 numpy buffer at 16 kHz mono."""
import logging
import queue
import threading
import time
import numpy as np
import sounddevice as sd
from platform_support import IS_MAC

log = logging.getLogger("recorder")

SAMPLE_RATE = 16000  # Whisper expects 16 kHz
CHANNELS = 1


def has_input_device() -> bool:
    """True if Windows exposes a usable default input (microphone) device."""
    try:
        sd.query_devices(kind="input")  # raises if there is no default input
        return True
    except Exception:
        return False


# Input "devices" that are not real microphones — virtual mappers, loopback
# (records system audio, not your voice), line-in, etc. Filtered out of the UI.
_NON_MIC_KEYWORDS = ("sound mapper", "primary sound capture", "stereo mix",
                     "line in", "what u hear", "loopback", "wave out")


def _input_devices_raw():
    """[(index, name, hostapi), ...] for every device with input channels,
    plus the host-API index of the default input device (or None)."""
    devs = []
    pref_api = None
    try:
        try:
            pref_api = sd.query_devices(kind="input").get("hostapi")
        except Exception:
            pref_api = None
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                devs.append((i, (d.get("name") or "").strip(), d.get("hostapi")))
    except Exception:
        pass
    return devs, pref_api


def list_input_devices():
    """Real microphones only, de-duplicated by name.

    Drops virtual mappers, loopback (Stereo Mix), line-in, and cross-host-API
    duplicates (keeps only the default host API). Falls back to the unfiltered
    list if strict filtering would hide every device, so a machine with only an
    oddly-named mic is never left with an empty list.
    """
    devs, pref_api = _input_devices_raw()

    def build(strict):
        seen, out = set(), []
        for i, name, api in devs:
            if not name or name in seen:
                continue
            if strict:
                if any(k in name.lower() for k in _NON_MIC_KEYWORDS):
                    continue
                if pref_api is not None and api != pref_api:
                    continue
            seen.add(name)
            out.append((i, name))
        return out

    return build(True) or build(False)


def resolve_device(name):
    """Map an input-device name to a sounddevice index (checked against ALL
    input devices, not just the filtered display list); None if not present."""
    if not name:
        return None
    try:
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0 and (d.get("name") or "").strip() == name:
                return i
    except Exception:
        pass
    return None


def capture_rate(device):
    if not IS_MAC:
        return SAMPLE_RATE
    try:
        sd.check_input_settings(device=device, channels=CHANNELS, dtype="float32", samplerate=SAMPLE_RATE)
        return SAMPLE_RATE
    except sd.PortAudioError:
        return int(sd.query_devices(device, "input")["default_samplerate"])


def resample_capture(audio, rate):
    if rate == SAMPLE_RATE or not len(audio):
        return audio
    from math import gcd
    from scipy.signal import resample_poly
    divisor = gcd(SAMPLE_RATE, rate)
    return resample_poly(audio, SAMPLE_RATE // divisor, rate // divisor).astype(np.float32)


class MicrophoneUnavailable(RuntimeError):
    pass


def selected_device(name):
    index = resolve_device(name)
    if name and index is None:
        raise MicrophoneUnavailable("המיקרופון שנבחר אינו מחובר. בחר מיקרופון זמין בהגדרות.")
    return index


def _rms_level(indata, prev):
    """Smoothed 0..1-ish loudness from an audio block (shared by mic monitor)."""
    rms = float(np.sqrt(np.mean(np.square(indata, dtype=np.float64))))
    target = min(1.0, rms * 12.0)
    return prev + (target - prev) * 0.5


class MicMonitor:
    """Lightweight input-level monitor for the settings mic test — opens a stream
    on a chosen device and exposes a live level, independent of the Recorder."""

    def __init__(self):
        self._stream = None
        self._level = 0.0

    def _callback(self, indata, frames, time_info, status):
        self._level = _rms_level(indata, self._level)

    def start(self, device_name=None):
        """Open the given mic (name or None=default). Raises if it can't open."""
        self.stop()
        self._level = 0.0
        device = selected_device(device_name)
        self._stream = sd.InputStream(
            samplerate=capture_rate(device), channels=CHANNELS, dtype="float32",
            device=device, callback=self._callback)
        try:
            self._stream.start()
        except Exception:
            self.stop()
            raise

    def level(self):
        return self._level if self._stream is not None else 0.0

    def stop(self):
        if self._stream is not None:
            stream, self._stream = self._stream, None
            try:
                stream.stop()
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    log.warning("Could not close microphone monitor")
        self._level = 0.0


class Recorder:
    """Streams microphone audio into a buffer between start() and stop()."""

    def __init__(self, device=None):
        self._stream = None
        self._q = queue.Queue()
        self._accepting = threading.Event()
        self.last_capture_partial = False
        self.recording = False
        self._level = 0.0  # smoothed RMS level (0..1-ish) for the live animation
        # Selected input device name (str), or None for the system default.
        self.device = device or None

    def set_device(self, device):
        """Set the input device by name (or None for the system default)."""
        self.device = device or None

    def _resolve_device(self):
        """Resolve the selected input; only an unset selection uses the default."""
        return selected_device(self.device)

    def interrupted(self):
        """Detect stopped inputs, including a driver that silently stops callbacks."""
        if not self.recording or self._stream is None:
            return False
        try:
            return (getattr(self._stream, "active", True) is False or
                    time.monotonic() - self._last_block[0] > 3.0)
        except Exception:
            return True

    def _stream_callback(self, blocks, accepting, last_block):
        # Bind callbacks to one take, even if the old driver fails to close.
        def callback(indata, frames, time_info, status):
            if not accepting.is_set():
                return
            last_block[0] = time.monotonic()
            if status:
                log.warning("Microphone stream reported discontinuity")
            self._level = _rms_level(indata, self._level)
            # Copy because sounddevice reuses the buffer.
            blocks.put((indata.copy(), bool(getattr(status, "input_overflow", False))))
        return callback

    def get_level(self) -> float:
        """Current smoothed mic loudness in ~0..1, for the UI animation."""
        return self._level if self.recording else 0.0

    def start(self):
        if self.recording:
            return
        self._q = queue.Queue()
        self._accepting = threading.Event()
        self.last_capture_partial = False
        self._level = 0.0
        device = self._resolve_device()
        self._capture_rate = capture_rate(device)
        self._last_block = [time.monotonic()]
        self._stream = sd.InputStream(
            samplerate=self._capture_rate,
            channels=CHANNELS,
            dtype="float32",
            device=device,
            callback=self._stream_callback(self._q, self._accepting, self._last_block),
        )
        self._accepting.set()
        try:
            self._stream.start()
        except Exception:
            self._accepting.clear()
            try:
                self._stream.close()
            finally:
                self._stream = None
                self.recording = False
            raise
        self.recording = True

    def stop(self) -> np.ndarray:
        """Return captured audio, marking any known discontinuity for this take."""
        self.last_capture_partial = False
        if self._stream is None:
            self.recording = False
            return np.array([], dtype=np.float32)
        self.last_capture_partial = self.interrupted()
        stream, self._stream = self._stream, None
        try:
            for finish in (stream.stop, stream.close):
                try:
                    finish()
                except Exception:
                    self.last_capture_partial = True
                    log.exception("Microphone teardown failed; preserving captured audio")
        finally:
            self._accepting.clear()
            self.recording = False
            self._level = 0.0
        chunks = []
        while True:
            try:
                block, overflow = self._q.get_nowait()
            except queue.Empty:
                break
            chunks.append(block)
            self.last_capture_partial |= overflow
        if not chunks:
            return np.array([], dtype=np.float32)
        audio = np.concatenate(chunks, axis=0).flatten().astype(np.float32)
        return resample_capture(audio, getattr(self, "_capture_rate", SAMPLE_RATE))
