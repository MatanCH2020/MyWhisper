"""faster-whisper wrapper — loads the model on demand and transcribes audio.

The model can be unloaded (`unload()`) to free GPU/CPU memory when the app is
idle or a fullscreen game is running, and is transparently reloaded on the next
transcription (`ensure_loaded()`)."""
import gc
import glob
import logging
import os
import sys
import threading
import time

log = logging.getLogger("transcriber")
_dll_handles = []


def _add_cuda_dll_dirs():
    """Add the pip-installed NVIDIA CUDA DLL folders to the DLL search path.

    CTranslate2 (faster-whisper's GPU backend) needs cublas/cudnn DLLs that ship
    in the nvidia-* wheels under site-packages/nvidia/*/bin. Windows does not
    search those folders by default, so GPU inference fails with
    'cublas64_12.dll is not found'. This must run before importing faster_whisper.
    """
    roots = {os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")}
    try:
        import site
        for p in site.getsitepackages():
            roots.add(os.path.join(p, "nvidia"))
    except Exception:
        pass
    bindirs = []
    for nvidia_root in roots:
        bindirs.extend(glob.glob(os.path.join(nvidia_root, "*", "bin")))
    bindirs = sorted(set(bindirs))
    for bindir in bindirs:
        # add_dll_directory helps Python-loaded extensions; PATH is what
        # CTranslate2's own LoadLibrary calls actually honor on Windows.
        if hasattr(os, "add_dll_directory"):
            try:
                _dll_handles.append(os.add_dll_directory(bindir))
            except OSError:
                pass
        os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")
    log.info("CUDA DLL dirs added: %s", bindirs)


_add_cuda_dll_dirs()

import numpy as np
from faster_whisper import BatchedInferencePipeline, WhisperModel


def _out_of_memory(error):
    message = str(error).lower()
    return isinstance(error, MemoryError) or any(marker in message for marker in (
        "out of memory", "cuda_error_out_of_memory", "cublas_status_alloc_failed",
        "cudnn_status_alloc_failed"))


class Transcriber:
    """Holds a warm Whisper model in (GPU) memory and transcribes float32 audio."""

    def __init__(self, config):
        self.config = config
        self.language = config.get("language", "he")
        self.beam_size = config.get("beam_size", 5)
        # On CPU, beam search is expensive; greedy (beam 1) is 2-3x faster for a
        # small accuracy cost. Applied automatically whenever we run on the CPU.
        self.beam_size_cpu = config.get("beam_size_cpu", 1)
        self.cpu_threads = config.get("cpu_threads", 0)  # 0 = CTranslate2 auto-detect
        self.vad_filter = config.get("vad_filter", True)
        self.initial_prompt = config.get("initial_prompt") or None
        # Vocabulary uses one bounded channel; never duplicate the glossary in
        # initial_prompt and hotwords.
        self.glossary_prompt = config.get("glossary_prompt", True)
        self.device = None            # actual device in use after load
        self.fallback_reason = None   # set when GPU load failed and CPU took over
        self.model = None             # loaded lazily via load()/ensure_loaded()
        self._retry_cuda_at = None
        self._batch_size = 1
        self.last_diagnostics = {}
        self._lock = threading.RLock()

    def cuda_retry_due(self):
        deadline = self._retry_cuda_at
        return deadline is not None and time.monotonic() >= deadline

    def load(self, *, retry_cuda=False):
        """Load the model into memory (no-op if already loaded)."""
        with self._lock:
            if retry_cuda and self.cuda_retry_due():
                self.unload()
            if self.model is None:
                self.model = self._load_model()

    def ensure_loaded(self):
        """Load the model if it was released; safe to call before every use."""
        self.load()

    def is_loaded(self) -> bool:
        return self.model is not None

    def unload(self):
        """Release the model, freeing GPU/CPU memory (reloads on next use)."""
        with self._lock:
            if self.model is None:
                return
            self.model = None
            gc.collect()  # drops CTranslate2's GPU/CPU allocation
            log.info("Model unloaded (%s).", self.device or "device")

    def _open(self, device, compute_type):
        return WhisperModel(self.config["model"], device=device, compute_type=compute_type,
                            cpu_threads=self.cpu_threads)

    def _cpu_fallback(self, reason, *, retry_cuda):
        log.warning("GPU unavailable (%s). Falling back to CPU int8.", reason)
        model = self._open("cpu", "int8")
        self.device = "cpu"
        self.fallback_reason = reason
        self._batch_size = 1
        self._retry_cuda_at = time.monotonic() + 120 if retry_cuda else None
        return model

    def _load_model(self):
        model_name = self.config["model"]
        device = self.config.get("device", "cuda")
        compute_type = self.config.get("compute_type", "float16")
        if device == "cpu" and compute_type == "float16":
            compute_type = "int8"  # float16 is a GPU type; int8 is the CPU choice
        log.info("Loading model '%s' on %s (%s)...", model_name, device, compute_type)
        self._retry_cuda_at = None
        oom = False
        reason = "unavailable"
        try:
            model = self._open(device, compute_type)
        except Exception as error:
            if device == "cpu":
                raise
            oom = _out_of_memory(error)
            reason = "out of memory" if oom else type(error).__name__
            model = None
        # Leave the except block first so a traceback cannot retain allocations.
        if model is None:
            if oom and device == "cuda" and compute_type == "float16":
                gc.collect()
                log.warning("CUDA memory exhausted, retrying same model in int8_float16")
                compute_type = "int8_float16"
                try:
                    model = self._open(device, compute_type)
                except Exception as error:
                    log.warning("Reduced-memory load failed (%s)", type(error).__name__)
            if model is None:
                return self._cpu_fallback(reason, retry_cuda=oom and device == "cuda")
        self.device = model.model.device if device == "auto" else device
        self.fallback_reason = None
        self._batch_size = 3 if self.device == "cuda" and compute_type == "float16" else 1
        log.info("Model loaded on %s (beam=%d, compute=%s).", self.device,
                 self._effective_beam(), compute_type)
        return model

    def _effective_beam(self):
        """Fewer beams on CPU for speed; full beam on GPU for accuracy."""
        return self.beam_size_cpu if self.device == "cpu" else self.beam_size

    def _fit_hint(self, text, budget):
        """Keep complete words inside the actual model-token budget."""
        kept = []
        for word in (text or "").split():
            candidate = " ".join(kept + [word])
            if len(self.model.hf_tokenizer.encode(" " + candidate).ids) > budget:
                break
            kept.append(word)
        return " ".join(kept) or None

    def _prompt_inputs(self, hotwords, glossary):
        # faster-whisper adds hotwords AND initial_prompt to the decoder prefix.
        # Repeating a glossary in both overloaded that prefix and could cause
        # spoken English to disappear. Share one bounded vocabulary channel.
        budget = min(112, self.model.max_length // 2 - 8)
        prompt = self._fit_hint(self.initial_prompt, min(16, budget))
        used = len(self.model.hf_tokenizer.encode(" " + prompt).ids) if prompt else 0
        words, seen = [], set()
        sources = list(reversed(glossary or [])) if self.glossary_prompt else []
        sources.append(hotwords or "")
        for source in sources:
            for word in source.split():
                key = word.casefold()
                if key not in seen:
                    seen.add(key)
                    words.append(word)
        return prompt, self._fit_hint(" ".join(words), min(96, budget - used))

    def transcribe(self, audio: np.ndarray, hotwords: str = None,
                   glossary=None) -> str:
        """Transcribe a mono float32 numpy array (16 kHz) and return the text.

        hotwords: optional space-joined vocabulary (learned corrections / approved
        words / English glossary) that biases the model toward those words.
        glossary: optional English vocabulary, prioritized newest first when
        glossary_prompt is on. Vocabulary is deduplicated and bounded together
        with initial_prompt using the loaded model's actual tokenizer.
        """
        self.last_diagnostics = {}
        if audio is None or len(audio) == 0:
            return ""
        rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
        peak = float(np.max(np.abs(audio)))
        self.last_diagnostics = {"duration": len(audio) / 16000, "rms": rms,
                                 "peak": peak, "silent": peak <= 0.0001 and rms <= 0.00001}
        # A muted device may still dither by one signed 16-bit step. Try
        # decoding weak speech normally; only refine a failed diagnosis.
        near_zero = peak <= 0.0001 and rms <= 0.00004
        log.info("Capture: duration=%.3fs rms=%.6f peak=%.6f", len(audio) / 16000, rms, peak)
        if self.last_diagnostics["silent"]:
            log.info("Capture is silent; decoder skipped")
            return ""
        with self._lock:
            self.ensure_loaded()  # reload transparently if it was released
            prompt, vocabulary = self._prompt_inputs(hotwords, glossary)
            started = time.monotonic()
            batched = self.vad_filter and len(audio) >= 30 * 16000
            while True:
                try:
                    text, info = self._decode(audio, prompt, vocabulary, batched)
                    break
                except Exception as error:
                    if self.device != "cuda" or not _out_of_memory(error):
                        raise
                # Generation is lazy. Discard the entire partial result and
                # retry from the original audio before any history/cloud work.
                if batched and self._batch_size > 1:
                    log.warning("CUDA memory exhausted, reducing batch to one")
                    self._batch_size = 1
                else:
                    self.unload()
                    self.model = self._cpu_fallback("out of memory", retry_cuda=True)
            speech_seconds = getattr(info, "duration_after_vad", None)
            self.last_diagnostics.update(silent=near_zero and not text.strip(),
                                         speech_seconds=speech_seconds,
                                         elapsed=time.monotonic() - started)
            log.info("Decode: speech_seconds=%s elapsed=%.3fs result_chars=%d device=%s batch=%d",
                     speech_seconds, self.last_diagnostics["elapsed"], len(text.strip()),
                     self.device, self._batch_size if batched else 0)
            return text.strip()

    def _decode(self, audio, prompt, vocabulary, batched):
        decoder = self.model
        options = {}
        if batched:
            # Independent speech windows, one generation pass per window.
            # Leave enough silence for natural phrase boundaries in Hebrew.
            decoder = BatchedInferencePipeline(model=self.model)
            options.update(batch_size=self._batch_size, chunk_length=18,
                           vad_parameters={"min_silence_duration_ms": 500},
                           temperature=0.0)
        elif self.device == "cpu" or len(audio) >= 30 * 16000:
            # Avoid five increasingly expensive sampling retries per window.
            options.update(temperature=(0.0, 0.2), best_of=1)
        segments, info = decoder.transcribe(
            audio, language=self.language, task="transcribe",
            beam_size=self._effective_beam(), vad_filter=self.vad_filter,
            initial_prompt=prompt, hotwords=vocabulary,
            condition_on_previous_text=False, **options)
        if batched:
            return " ".join(s.text.strip() for s in segments if s.text.strip()), info
        return "".join(s.text for s in segments), info
