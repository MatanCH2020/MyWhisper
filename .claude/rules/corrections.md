---
paths:
  - "app/corrections.py"
  - "app/history.py"
  - "app/history_scanner.py"
  - "app/ui_pages/dictionary_page.py"
  - "scripts/check_mixed_dictation.py"
  - "tests/test_corrections.py"
  - "tests/test_history*.py"
---

# Self-improving correction layer

The accuracy-learning feature. State lives in three JSON files in the project root: `corrections.json` (`{wrong: right}`), `dictionary.json` (approved Hebrew words) and `english_terms.json` (English/tech glossary, seeded with defaults on first use). Flow:

- **Detect**: `flag_tokens(text)` splits a transcription into tokens; a Hebrew word is flagged "unknown" when it's not approved, not a correction target, and absent from the **wordfreq** Hebrew lexicon (offline) — also trying prefix-stripped forms (ו/ה/ב/כ/ל/מ/ש) to cut false positives. The history UI renders each card as a Qt rich-text `QLabel` (`dir="rtl"`) with each Hebrew word an `<a>` link; unknown words are styled red (gated by config `highlight_unknown`). wordfreq lookups are memoized (`_in_lexicon` lru_cache) and the JSON files are mtime-cached so rendering many cards stays fast.
- **Correct**: clicking a word opens a popup → `add_correction(wrong, right)` (also approves `right`) or `approve_word(word)`. The edited entry is rewritten via `apply_corrections` + `history.update(index, text)`. `suggest_similar()` offers close matches from the Hebrew wordlist.
- **Learn**: `apply(text)` whole-word-replaces known mistakes on every future transcription; `bias_terms()` builds the Whisper `hotwords` string with a deliberate priority order — newest English glossary terms first (highest signal for mixed dictation), then correction targets, then the most recently approved dictionary words filling the remaining slots, bounded at `_MAX_BIAS_TERMS` (100). The transcriber further bounds vocabulary by actual token count. `scripts/check_mixed_dictation.py` checks public/synthetic audio locally without microphone or cloud; see `docs/mixed-dictation-validation.md` for measured results and limitations.

If `wordfreq` is unavailable, detection degrades gracefully (nothing is flagged); the rest still works.
