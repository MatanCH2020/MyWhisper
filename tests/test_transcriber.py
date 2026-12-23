"""Mixed dictation decoding contracts without a model download or GPU."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from transcriber import Transcriber


class MixedDictationTest(unittest.TestCase):
    def transcriber(self, **settings):
        tr = Transcriber(dict(language="he", model="test", **settings))
        tr.model = Mock(max_length=448)
        # A deterministic tokenizer: UTF-8 bytes approximate multi-token Hebrew
        # and make bounds verifiable without fetching production weights.
        tr.model.hf_tokenizer.encode.side_effect = lambda text: SimpleNamespace(ids=list(text.encode("utf-8")))
        tr.model.transcribe.return_value = (iter([SimpleNamespace(text="אני בונה אפליקציה ל-iOS ול-Android.")]), None)
        return tr

    def test_glossary_uses_one_channel_and_mixed_text_survives(self):
        tr = self.transcriber(initial_prompt="שלום.")
        text = tr.transcribe(np.ones(160, dtype=np.float32),
                            hotwords="GitHub iOS Android", glossary=["GitHub", "iOS", "Android"])
        self.assertEqual(text, "אני בונה אפליקציה ל-iOS ול-Android.")
        args = tr.model.transcribe.call_args.kwargs
        self.assertEqual(args["initial_prompt"], "שלום.")
        self.assertEqual(args["hotwords"].split(), ["Android", "iOS", "GitHub"])
        self.assertEqual(args["task"], "transcribe")
        self.assertEqual(args["language"], "he")
        self.assertFalse(args["condition_on_previous_text"])

    def test_large_dictionary_respects_shared_token_budget_and_new_terms(self):
        tr = self.transcriber(initial_prompt="שלום " * 100)
        glossary = [f"OldTerm{i}" for i in range(200)] + ["iOS", "Android"]
        prompt, vocabulary = tr._prompt_inputs(" ".join(glossary), glossary)
        size = sum(len(tr.model.hf_tokenizer.encode(" " + value).ids) for value in (prompt, vocabulary) if value)
        self.assertLessEqual(size, 112)
        self.assertLessEqual(len(tr.model.hf_tokenizer.encode(" " + prompt).ids), 16)
        self.assertIn("iOS", vocabulary.split())
        self.assertIn("Android", vocabulary.split())

    def test_glossary_switch_off_keeps_explicit_hotwords_without_duplication(self):
        tr = self.transcriber(glossary_prompt=False)
        prompt, vocabulary = tr._prompt_inputs("Python Python Android", ["iOS"])
        self.assertIsNone(prompt)
        self.assertEqual(vocabulary, "Python Android")

    def test_cpu_beam_setting_is_preserved(self):
        tr = self.transcriber(beam_size=5, beam_size_cpu=1)
        tr.device = "cpu"
        tr.transcribe(np.ones(160, dtype=np.float32))
        self.assertEqual(tr.model.transcribe.call_args.kwargs["beam_size"], 1)

    def test_empty_audio_does_not_load_or_decode(self):
        tr = self.transcriber()
        self.assertEqual(tr.transcribe(np.array([], dtype=np.float32)), "")
        tr.model.transcribe.assert_not_called()

    def test_budget_does_not_cut_a_word(self):
        tr = self.transcriber()
        self.assertEqual(tr._fit_hint("iOS Android Python", 12), "iOS Android")

    @patch("transcriber.BatchedInferencePipeline")
    def test_long_dictation_batches_in_order_and_preserves_vocabulary(self, pipeline):
        tr = self.transcriber(initial_prompt="שלום")
        tr.device, tr._batch_size = "cuda", 3
        audio = np.ones(30 * 16000, dtype=np.float32)
        decoder = pipeline.return_value
        decoder.transcribe.return_value = (
            iter(SimpleNamespace(text=s) for s in (" שלום ", "Python", "בסוף.")),
            SimpleNamespace(duration_after_vad=28.2))
        self.assertEqual(tr.transcribe(audio, "Python", ["Python"]), "שלום Python בסוף.")
        tr.model.transcribe.assert_not_called()
        options = decoder.transcribe.call_args.kwargs
        self.assertEqual(options["batch_size"], 3)
        self.assertEqual(options["initial_prompt"], "שלום")
        self.assertEqual(options["hotwords"], "Python")
        self.assertEqual(options["language"], "he")
        self.assertFalse(options["condition_on_previous_text"])
        self.assertEqual(tr.last_diagnostics["speech_seconds"], 28.2)

    @patch("transcriber.BatchedInferencePipeline")
    def test_short_or_vad_disabled_uses_standard_decoder(self, pipeline):
        for vad, length in ((True, 30 * 16000 - 1), (False, 60 * 16000)):
            tr = self.transcriber(vad_filter=vad)
            tr.device = "cuda"
            tr.transcribe(np.ones(length, dtype=np.float32))
            self.assertEqual(tr.model.transcribe.call_args.kwargs["vad_filter"], vad)
        pipeline.assert_not_called()

    @patch("transcriber.WhisperModel")
    def test_oom_load_keeps_same_model_on_cuda_with_lower_precision(self, factory):
        factory.side_effect = [RuntimeError("CUDA failed with error out of memory"), Mock()]
        tr = Transcriber({"model": "chosen", "compute_type": "float16"})
        tr.load()
        self.assertEqual(tr.device, "cuda")
        self.assertIsNone(tr.fallback_reason)
        self.assertEqual(tr.config["compute_type"], "float16")
        self.assertEqual(factory.call_args.args[0], "chosen")
        self.assertEqual(factory.call_args.kwargs["compute_type"], "int8_float16")

    @patch("transcriber.WhisperModel")
    def test_cpu_fallback_cooldown_then_retry_on_new_capture(self, factory):
        factory.side_effect = [RuntimeError("out of memory"), RuntimeError("unsupported"),
                               Mock(), Mock()]
        tr = Transcriber({"model": "chosen"})
        with patch("transcriber.time.monotonic", return_value=20):
            tr.load()
            self.assertEqual(tr.device, "cpu")
            tr.load(retry_cuda=True)
            self.assertFalse(tr.cuda_retry_due())
        with patch("transcriber.time.monotonic", return_value=141):
            tr.ensure_loaded()
            self.assertTrue(tr.cuda_retry_due())
            self.assertEqual(factory.call_count, 3)
            tr.load(retry_cuda=True)
            self.assertFalse(tr.cuda_retry_due())
            self.assertEqual(tr.device, "cuda")
            self.assertIsNone(tr.fallback_reason)

    @patch("transcriber.BatchedInferencePipeline")
    def test_lazy_oom_restarts_without_partial_text_and_bounds_retries(self, pipeline):
        def partial():
            yield SimpleNamespace(text="partial")
            raise RuntimeError("CUDA failed with error out of memory")

        tr = self.transcriber()
        tr.device, tr._batch_size = "cuda", 3
        decoder = pipeline.return_value
        decoder.transcribe.side_effect = [
            (partial(), None), (partial(), None), ([SimpleNamespace(text="complete")], None)]
        audio = np.ones(35 * 16000, dtype=np.float32)
        with patch.object(tr, "_open", return_value=Mock()) as load:
            self.assertEqual(tr.transcribe(audio), "complete")
        load.assert_called_once_with("cpu", "int8")
        calls = decoder.transcribe.call_args_list
        self.assertEqual([c.kwargs["batch_size"] for c in calls], [3, 1, 1])
        self.assertEqual([c.kwargs["beam_size"] for c in calls], [5, 5, 1])
        self.assertTrue(all(c.args[0] is audio for c in calls))

    def test_unrelated_or_cpu_errors_are_not_retried(self):
        for device, message in (("cuda", "decoder failed"), ("cpu", "out of memory")):
            tr = self.transcriber()
            tr.device = device
            tr.model.transcribe.side_effect = RuntimeError(message)
            with self.assertRaisesRegex(RuntimeError, message):
                tr.transcribe(np.ones(16000, dtype=np.float32))
            tr.model.transcribe.assert_called_once()
