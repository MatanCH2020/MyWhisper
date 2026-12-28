---
paths:
  - "app/chatgpt_auth.py"
  - "app/cloud_http.py"
  - "app/text_editor.py"
  - "app/external_browser.py"
  - "app/mode_controls.py"
  - "app/overlay.py"
  - "scripts/*chatgpt*.py"
  - "scripts/check_cloud_mode_ui.py"
  - "tests/test_chatgpt.py"
  - "tests/test_cloud_modes.py"
  - "tests/test_external_browser.py"
---

# Optional ChatGPT editing and cloud mode

OFF by default on installation and upgrade. Login does not enable editing. Use the official public-client OAuth/PKCE loopback flow and Responses endpoint, never another app's credentials or a shared API key. Each issued client ID + verified subject has a separate DPAPI-encrypted record under `%LOCALAPPDATA%/MatanDigital/MyWhisper/chatgpt.dpapi`, outside the repository. UI receives callbacks/status only.

Verify ID-token RSA signature/JWKS, issuer/audience/expiry/nonce and granted direct-use scopes. Preserve the host ID and issued registration on logout. Refresh tokens only while enabled, serialized; discard/cancel work on disable or account change. Fetch account model catalogs only on explicit login/switch/refresh. Preserve valid existing selections. For a new selection prefer available `gpt-6.1-terra` with reasoning `low`; otherwise require model selection.

Use the persistent HTTP pool, one text-only Responses request with `store=false`, `stream=true`, no tools/history/retries. Only `response.completed` and completed assistant text qualify for delivery; timeout, partial/late/error results fall back to the corrected local text. Never log dictated text, tokens or hinted authorization URLs. Quota/terminal permission errors stop further edit requests and remain on the local path; never switch to paid API billing.

`tests/test_chatgpt.py` covers these contracts without live accounts. `scripts/benchmark_chatgpt.py` supports named synthetic cases (`--case`, repeatable), model comparisons and `--rounds`. It requires cloud mode already enabled or explicit `--allow-plan-use` authorization and acquires the app's single-instance lock; close the normal app first to avoid concurrent refresh-token rotation. Never run live account benchmarks merely to validate documentation. Real latency/quality cannot be claimed from mocks. `scripts/check_dictation_delivery.py` checks native Windows paste and foreground guarding without personal data; close the normal app first to prevent its watcher recording the test.

## Local and cloud modes (1.16.0)

`chatgpt_enabled` is the persisted two-mode choice; do not introduce a second competing mode key.
`ModeSelector` is shared by the main window and recording HUD. Explicit clicks opt in without
another confirmation; login alone remains local. During recording, the last choice applies to
the whole recording. Snapshot mode/model/auth generation at stop, and reject stale generations
before sending. Never use current settings to opt an already captured local recording into cloud.
`Overlay` accepts mouse input but must not activate (WM_MOUSEACTIVATE -> MA_NOACTIVATE).
Destination guarding begins at recording start, including switch-away/back. Native synthetic
validation: `scripts/check_cloud_mode_ui.py` and `scripts/check_dictation_delivery.py --auto`.
Cloud writing follows spoken writing instructions, excludes those instructions from the result,
and gently cleans speech with no explicit instructions. It has no tools or external actions.
The manual history scanner retains its separate data-only prompt and 45-second deadline.
The benchmark requires the app closed so only one process rotates refresh tokens. Its explicit
`--allow-plan-use` flag opts in to synthetic evaluation only and never changes the saved mode.

## Spoken writing instructions (1.16.4 and 1.16.5)

`text_editor.INSTRUCTION` combines all explicit writing requirements in the current recording, including instructions at the end. Self-correction replaces only the conflicting requirement; quoted instructions remain content. Requests do not carry over to later recordings. Add actual emoji only when requested, sparingly where meaningful; “throughout the text” does not mean every line unless explicitly requested. Preserve words, facts and negation alongside emoji.

An explicit WhatsApp drafting request returns only the ready-to-paste message, with short paragraphs and blank lines. Use WhatsApp syntax as needed: `*bold*`, `_italic_`, `~strikethrough~`, `> ` quotes, `- ` bullets or numbered lists. Avoid doubled Markdown delimiters, headings, HTML, Markdown links and code fences; preserve literal URLs. Do not invent quotes or cancelled facts. Explicit plain-text requests override formatting; merely mentioning WhatsApp is not a formatting request. These are model instructions, not a deterministic Markdown converter. Preserve completed response text through delivery rather than adding a regex rewrite layer.

Use `tests/test_chatgpt.py` for transport/prompt regressions and `docs/writing-instructions-validation.md` for synthetic model cases and measured limitations. Mock tests do not establish model compliance, actual WhatsApp rendering, microphone recognition or native paste success.
