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

    def test_cache_probe_is_offline_and_rejects_partial_downloads(self):
        from tempfile import TemporaryDirectory
        from transcriber import cached_model
        with TemporaryDirectory() as tmp, patch("transcriber.download_model", return_value=tmp) as probe:
            for file in ("config.json", "model.bin"):
                (Path(tmp) / file).write_bytes(b"test")
            self.assertIsNone(cached_model("synthetic/model"))
            probe.assert_called_once_with("synthetic/model", local_files_only=True)
            (Path(tmp) / "tokenizer.json").write_bytes(b"test")
            self.assertEqual(cached_model("synthetic/model"), tmp)
            self.assertEqual(cached_model(tmp), tmp)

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

    def test_gpu_pressure_retries_same_audio_on_cpu_once(self):
        tr = self.transcriber(device="cuda")
        tr.device = "cuda"
        tr.model.transcribe.side_effect = RuntimeError("CUDA out of memory")
        cpu = self.transcriber().model
        with patch("transcriber.WhisperModel", return_value=cpu) as create:
            self.assertIn("Android", tr.transcribe(np.ones(1600), preview=True))
        self.assertEqual(create.call_count, 1)
        self.assertEqual(create.call_args.kwargs["device"], "cpu")
        self.assertEqual(tr.device, "cpu")
        self.assertEqual(tr.config["device"], "cuda")
        self.assertEqual(tr.fallback_reason, "CUDA out of memory")
        self.assertEqual(cpu.transcribe.call_count, 1)

    def test_preview_warmup_uses_only_synthetic_silence_without_user_vocabulary(self):
        tr = self.transcriber(initial_prompt="private")
        tr.device = "cpu"
        tr.warm_preview()
        tr.model.transcribe.assert_not_called()
        tr.device = "cuda"
        tr.warm_preview()
        args = tr.model.transcribe.call_args
        self.assertEqual(args.args[0].shape, (6400,))
        self.assertFalse(args.args[0].any())
        self.assertNotIn("initial_prompt", args.kwargs)
        self.assertNotIn("hotwords", args.kwargs)
        self.assertEqual(list(tr.model.transcribe.return_value[0]), [])
        self.assertEqual(tr.last_diagnostics, {})
        tr.model.transcribe.side_effect = RuntimeError("private")
        with self.assertLogs("transcriber", level="WARNING") as logs:
            tr.warm_preview()
        self.assertNotIn("private", str(logs.output))
        self.assertTrue(tr.is_loaded())

    def test_empty_audio_does_not_load_or_decode(self):
        tr = self.transcriber()
        self.assertEqual(tr.transcribe(np.array([], dtype=np.float32)), "")
        tr.model.transcribe.assert_not_called()

    def test_budget_does_not_cut_a_word(self):
        tr = self.transcriber()
        self.assertEqual(tr._fit_hint("iOS Android Python", 12), "iOS Android")
