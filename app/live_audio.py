"""Bounded incremental decoding. One worker owns all samples and model calls."""
from dataclasses import dataclass
import queue
import re
import threading

import numpy as np
from recorder import resample_capture


@dataclass(frozen=True)
class Segment:
    index: int
    text: str
    closed: bool
    end: int  # exclusive source sample position
    final: bool = False
    reconciled: str = ''
    forced: bool = False


def truncated_prefix(source, result):
    """A shorter second pass must not clip an already decoded sentence."""
    before, after = (re.findall(r"\w+", s.casefold()) for s in (source, result))
    return bool(after and len(before) >= len(after) + 2 and before[:len(after)] == after)


def without_overlap(previous, text):
    """Strip only a verified repeated boundary in deliberately overlapping windows."""
    old, new = previous.split(), text.split()
    def key(word):
        return re.sub(r"[^\w]", "", word).casefold()
    for size in range(min(9, len(old), len(new)), 1, -1):
        if list(map(key, old[-size:])) == list(map(key, new[:size])):
            return " ".join(new[size:])
    return text


class LiveDecoder:
    """Coalesce pending inference, never discard unprocessed input.

    Short utterances use one growing window. Commit on a real pause. Long
    continuous ones use a low-energy cut and a small overlapping prefix.
    """
    def __init__(self, model, rate, *, hotwords=None, glossary=None, interval=.32,
                 window=16, pause=.70):
        self.model = model
        self.rate = rate
        self.options = dict(hotwords=hotwords, glossary=glossary)
        self.interval = int(rate * interval)
        self.window = int(rate * window)
        self.pause = int(rate * pause)
        self.audio = np.empty(0, dtype=np.float32)
        self.offset = self.last = self.index = self.overlap = 0
        self.previous = self.preview = ""
        self.reference = []
        self.reconcile = True
        self.total = 0
        self.slow = getattr(self.model, "device", None) == "cpu"

    def _decode(self, samples, preview):
        audio = resample_capture(samples, self.rate)
        text = self.model.transcribe(audio, preview=preview, **self.options).strip()
        if getattr(self.model, "device", None) == "cpu":
            self.slow = True
            self.reference.clear()
        if self.overlap:
            text = without_overlap(self.previous, text)
        return text

    def split(self, chunks):
        """Finalize a caret boundary without terminating or reusing prior audio."""
        self.reconcile = False
        self.reference.clear()
        for update in self.feed(chunks, final=True):
            if update.final:
                update = Segment(update.index, update.text, True, update.end, forced=True)
            yield update
        self.preview = ""
        self.offset = self.total
        self.audio = np.empty(0, dtype=np.float32)
        self.last = self.overlap = 0
        self.reference.clear()

    def feed(self, chunks, final=False):
        self.total += sum(a.size for a in chunks)
        if self.reconcile and not self.slow and self.total <= self.rate * 26:
            self.reference.extend(chunks)
        else:
            self.reference.clear()
        if chunks:
            self.audio = np.concatenate([self.audio, *(a.reshape(-1) for a in chunks)])
        step = self.rate // 50
        while True:
            n = len(self.audio)
            frames = self.audio[:n // step * step].reshape(-1, step)
            rms = np.sqrt(np.mean(frames ** 2, axis=1))
            # Amplitude schedules previews. Closed segments use configured VAD.
            # Quiet speech can stay below the ordinary gate for a whole
            # sentence. Require contrast with the floor and several frames
            # before lowering it, so steady low noise won't trigger previews.
            voiced = np.flatnonzero(rms > .0015)
            if len(rms) >= 10:
                floor = float(np.percentile(rms, 10))
                gate = max(.00030, 3 * floor)
                if gate < .0015:
                    soft = np.flatnonzero(rms > gate)
                    if len(soft) >= 3:
                        voiced = soft
            cut = None
            if len(voiced):
                gaps = np.diff(np.r_[voiced, len(frames)])
                stops = voiced[(gaps * step >= self.pause) & (voiced * step >= self.overlap)]
                if len(stops):
                    cut = int(stops[0] + 1) * step + self.pause // 2
            # At stop, trailing silence alone should not split a short window
            # and trigger a second full decode. Keep every sample (including
            # quiet endings). A genuine internal pause still splits on GPU.
            # CPU always avoids a second pass on short recordings.
            if final and n < self.window and (self.slow or (cut and voiced[-1] * step < cut)):
                cut = None
            forced = n >= self.window and (cut is None or cut > self.window)
            if forced:
                lo = int(self.window * .78) // step
                cut = (lo + int(rms[lo:self.window // step].argmin()) + 1) * step
            if cut is None and not final:
                if self.slow and (self.last > self.overlap or n < self.rate * 1.25):
                    return
                if n - self.last < self.interval or n < self.rate * .32:
                    return
                if not len(voiced) or voiced[-1] * step < self.last - step:
                    return
                text = self._decode(self.audio, True)
                self.last = n
                if text:
                    self.preview = text
                    yield Segment(self.index, text, False, self.offset + n)
                return
            end = cut or n
            complete = final and cut is None
            text = ""
            if end > self.overlap and (not len(voiced) or voiced[-1] * step >= self.overlap):
                text = self._decode(self.audio[:end], False)
                # A short VAD cut can turn a sentence into its opening words.
                # Do not promote a stale preview. Require a fresh decode of
                # this exact window to corroborate the missing words.
                if self.last <= end and truncated_prefix(self.preview, text):
                    try:
                        check = self._decode(self.audio[:end], True)
                    except (RuntimeError, ValueError, OSError):
                        check = ""
                    words = re.findall(r"\w+", self.preview.casefold())
                    if words == re.findall(r"\w+", check.casefold())[:len(words)]:
                        text = check
            new_tail = text and text != self.preview
            self.preview = ""
            if text or self.last or complete:
                # At most one bounded, full-context pass for split short clips.
                reconciled = ""
                if complete and self.index and self.reference:
                    if new_tail:
                        # Do not hold the last words behind the optional second
                        # pass. This is still a preview of the same segment:
                        # no history, clipboard or new cloud request yet.
                        yield Segment(self.index, text, False, self.offset + end)
                    joined = np.concatenate([a.reshape(-1) for a in self.reference])
                    self.reference.clear()
                    try:
                        reconciled = self.model.transcribe(resample_capture(joined, self.rate), **self.options)
                    except (RuntimeError, ValueError, OSError):
                        # All individual segments have already been decoded.
                        # A failed optional pass must not discard them.
                        reconciled = ""
                yield Segment(self.index, text, True, self.offset + end, complete, reconciled, forced)
                self.index += 1
            if complete:
                return
            self.previous = text
            self.overlap = min(self.rate, end // 2) if forced and text else 0
            consumed = end - self.overlap
            self.offset += consumed
            self.audio = self.audio[consumed:].copy()
            self.last = self.overlap


class AudioWorker:
    def __init__(self, decoder, emit):
        self.decoder = decoder
        self.emit = emit
        self.pending = queue.SimpleQueue()
        self.aborted = threading.Event()
        self.thread = threading.Thread(target=self._run, name="LiveASR", daemon=True)
        self.thread.start()

    def submit(self, chunks, final=False):
        if chunks or final:
            self.pending.put((chunks, final))

    def split(self):
        # All samples queued so far belong to the previous caret. A marker
        # prevents coalescing them with speech captured after a manual edit.
        self.pending.put(([], None))

    def cancel(self):
        self.aborted.set()
        self.pending.put(([], True))

    def _run(self):
        try:
            while not self.aborted.is_set():
                chunks, final = self.pending.get()
                while final is False:
                    try:
                        more, final = self.pending.get_nowait()
                    except queue.Empty:
                        break
                    chunks.extend(more)
                if self.aborted.is_set():
                    return
                updates = (self.decoder.split(chunks) if final is None
                           else self.decoder.feed(chunks, final))
                for update in updates:
                    if self.aborted.is_set():
                        return
                    self.emit(update)
                if final:
                    break
        except Exception:
            if not self.aborted.is_set():
                self.emit(None)
        finally:
            self.decoder.reference.clear()
            self.decoder.audio = np.empty(0, dtype=np.float32)
