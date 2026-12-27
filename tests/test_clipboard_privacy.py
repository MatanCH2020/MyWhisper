"""Synthetic credential regression cases; never use real clipboard data."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from clipboard_privacy import contains_secret
import clips


def credential_cases():
    # Assemble fixtures so source files never contain complete usable keys.
    telegram = "123456789:" + "A" + ("b2_-" * 9)[:34]
    body = "aB12" * 12
    return {
        **{prefix: prefix + body for prefix in (
            "sk-ant-api03-", "sk-or-v1-", "sk-svcacct-", "xai-", "gsk_", "hf_", "pplx-",
            "glpat-", "glrt-", "gldt-", "glptt-", "glcbt-", "glagent-", "gloas-",
            "cfut_", "cfat_", "dop_v1_", "doo_v1_", "dor_v1_", "vcp_", "dckr_pat_",
            "sntrys_", "sntryu_", "lin_api_", "shpat_", "ntn_", "whsec_", "npm_",
            "pypi-AgEI", "AQ.", "ya29.", "GOCSPX-", "1//", "xapp-", "xoxe.xoxb-",
            "rk_live_", "sk_test_", "sbo_", "sbr_", "sbu_",
        )},
        "redis_no_name": "redis://:" + "abcd" + "@example.test",
        "inline_hebrew": "המפתח" + "glpat-" + body,
        "inline_ascii": "sample" + "cfut_" + body,
        "azure_pat": "a2B" * 25 + "AZDO" + "z3y2X",
        "azure_sas": "https://storage.example.test/data?sv=1&sig=" + body + "%3D&sp=r",
        "azure_connection": "AccountName=demo;AccountKey=" + body + "==;EndpointSuffix=example.test",
        "sendgrid": "SG." + body[:22] + "." + body[:43],
        "resend": "re_" + body[:8] + "_" + body[:24],
        "slack_webhook": "https://hooks.slack.com/services/T00000/B00000/" + body[:24],
        "discord_webhook": "https://discord.com/api/webhooks/" + "123" * 6 + "/" + body,
        "totp": "otpauth://totp/Example?issuer=Test&secret=" + "ABCD2345" * 2,
        "redis_auth": "rediss://user:" + "abcd" + "@example.test:1234",
        "aws_secret": "AWS_SECRET_ACCESS_KEY=" + body[:40],
        "http_header": "X-API-Key: " + body,
        "hebrew_key": "מפתח API: " + body,
        "json_passphrase": '{"login":{"username":"demo","password":"one two three four"}}',
        "short_labeled": "password: " + "abc",
        "short_first_word": "passphrase: " + "a long phrase of words",
        "passcode": "passcode=" + "4321",
        "hebrew_pair": "שם משתמש: demo\nסיסמא: " + "דוגמה",
        "email_pair": "someone@example.test:" + "short",
        "mail_lines": "user@example.test\r\n" + "demo@abc",
        "login_pair": "alice|" + "Q8!river42",
        "login_lines": "alice\n" + "P7!river42",
        "bitwarden": 'name,login_uri,login_username,login_password,login_totp\r\ndemo,,user,"one, two",',
        "csv": '"Title","URL","Username","Password"\n"Demo","https://example.test","demo","abc"',
        "tsv": "username\tpassword\nuser\t\nother\tone two",
        "semicolon": "שם משתמש;סיסמה\nuser;אבג",
        "encoded_token": "https://example.test/?arg=glpat%2D" + body,
        "invisible": "cf\u200but_" + body,
        **{f"github_{prefix}": prefix + "_" + "A1b2" * 9
           for prefix in ("ghp", "gho", "ghu", "ghs", "ghr")},
        "github_fine_grained": "github_pat_" + "a1B2_" * 17,
        "telegram": telegram,
        "telegram_url": "https://api.telegram.org/bot" + telegram + "/sendMessage",
        "supabase_personal": "sbp_" + "aB12" * 10,
        "supabase_secret": "sb_secret_" + "aB12_-" * 6,
        "supabase_publishable": "sb_publishable_" + "aB12_-" * 6,
        "supabase_in_code": 'const key = "sb_secret_' + "aB12_-" * 6 + '";',
        "supabase_in_url": "https://example.test/?data=sb%5Fsecret%5F" + "A7Zm" * 9,
        "supabase_bidi": "sb\u2066p_\u2069" + "aB12" * 10,
        "supabase_role": "SUPABASE_SERVICE_ROLE_KEY=" + "aB12" * 6,
        "google": "AIza" + "bA923" * 7,
        "stripe": "sk_live_" + "tY5u" * 6,
        "password_symbols": 'password="demo@' + '4%#Z9"',
        "password_hebrew": 'סיסמה: ' + 'ערךבדיקה',
        "meta": "EAA" + "aB12" * 20,
        "openai": "sk-proj-" + "aB12_" * 12,
        "aws": "AKIA" + "A1B2" * 4,
        "slack": "xoxb-" + "12345-" * 6,
        "jwt": ".".join(("eyJ" + "abc123" * 3, "eyJ" + "def456" * 4, "aB12_-" * 6)),
        "private_key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nsynthetic",
        "bearer": "Authorization: Bearer " + "aB12" * 8,
        "basic": "Authorization: Basic " + "aB12" * 8,
        "env": "SERVICE_API_KEY=" + "aB12" * 8,
        "json": '{"client_secret": "' + "aB12" * 8 + '"}',
        "query": "https://example.test/?access_token=" + "aB12" * 8 + "&page=1",
        "encoded_query": "https://example.test/?api_key%3D" + "aB12" * 8,
        "password_literal": "password='" + "aB12" * 4 + "'",
        "credential_url": "postgresql://alice:" + "aB12" * 4 + "@localhost/db",
    }


def delivery_reference_cases():
    reference = "delivery:" + "12345678901:" + "0123456789abcdef" * 4
    message_id = "<synthetic." + "12345678901." + "abcdef0123456789" * 4 + "@mail.example.test>"
    return (
        reference,
        'sourceMessageId="' + reference + '"',
        '{"sourceMessageId": "' + message_id + '", "deliveryId": "' + reference + '"}',
        "https://example.test/delivery/" + reference + "?sourceMessageId=" + message_id,
        "https://example.test/?deliveryId=" + reference.replace(":", "%3A"),
    )


ORDINARY_TEXT = (
    "שלום עולם, אפשר להעתיק טקסט רגיל.",
    "Please send the access token through the password manager.",
    "https://github.com/example/project/issues/123?tab=readme",
    "https://example.test/?page=123456789&sort=desc#section",
    "alice@example.test",
    "C:/Users/example/Documents/report.txt",
    "api_key = os.environ['SERVICE_API_KEY']",
    "access_token = get_access_token()",
    'config = {"client_secret": "<YOUR_CLIENT_SECRET>"}',
    'password = "example"',
    "const token = 'ordinary_identifier';",
    "def password_length(password):\n    return len(password)",
    "ghp_ is the classic prefix; github_pat_ is another prefix.",
    "123456789: a normal reference number",
    "EAABoardMeetingNotes2026",
    "a1b2c3d4" * 8,  # ordinary hashes/identifiers are not classified by entropy
    "if password == expected_value: return",
    "password = get_password()",
    "password = process.env.PASSWORD",
    "client_secret = " + "os.environ['MY_CLIENT_SECRET']",
    "token = " + "get_access_token()",
    "username,password\nalice,\nbob,",
    "name,url,username,password",
    "username,email\nalice,alice@example.test",
    "user@example.test\nother@example.test",
    "Documentation for glpat-, cfut_, vcp_, whsec_, xapp- and sntrys_",
    "https://hooks.slack.com/services/",
    "https://example.test/?sig=short",
    "Report-2026-Preview.txt",
    "Example2026-Preview.md",
    "x" * 100_000,
    "a-" * 50_000,  # segmented text must not trigger unbounded prefix rescans
) + delivery_reference_cases()


class ClipboardPrivacyTest(unittest.TestCase):
    def test_recognizable_credentials_inside_text_are_rejected(self):
        for label, value in credential_cases().items():
            with self.subTest(case=label):
                self.assertTrue(contains_secret(value), label)
                self.assertTrue(contains_secret("copied snippet:\n" + value + "\nend"), label)

    def test_ordinary_prose_code_addresses_and_identifiers_remain_eligible(self):
        for index, value in enumerate(ORDINARY_TEXT):
            with self.subTest(case=index):
                self.assertFalse(contains_secret(value), f"ordinary case {index}")

    def test_password_like_single_values_are_temporary(self):
        self.assertTrue(contains_secret("Demo" + "!9027z"))
        self.assertTrue(contains_secret("RkL4vsJ9Qwb0FHpE" * 2))
        self.assertFalse(contains_secret("https://example.test/project/Example2026!"))
        self.assertFalse(contains_secret("מה זה מפתח API של Supabase?"))
        self.assertFalse(contains_secret("SUPABASE_SERVICE_ROLE_KEY = os.environ['KEY']"))

    def test_token_at_end_of_large_snippet(self):
        key = credential_cases()["glpat-"]
        self.assertTrue(contains_secret("x" * (100_000 - len(key)) + key))

    def test_generated_passwords_and_bundles(self):
        for sample in ("Mb82_river-Desk", "RkL4vsJ9Qwb0FHpE", "D3m0-Blue.River", "T7@clipDemo", "Ocean!Hill#River"):
            self.assertTrue(contains_secret(sample))
            self.assertTrue(contains_secret("alice:" + sample))

    def test_empty_and_whitespace_are_not_credentials(self):
        self.assertFalse(contains_secret(""))
        self.assertFalse(contains_secret(" \n\t"))

    def test_telegram_requires_the_complete_token_tail(self):
        for length in (30, 33, 34, 36, 64):
            with self.subTest(tail_length=length):
                value = "12345678901:" + "A" + "b" * (length - 1)
                self.assertFalse(contains_secret(value), f"tail length {length}")
                self.assertFalse(contains_secret("https://api.telegram.org/bot" + value + "/getMe"))
        # The complete format stays blocked both alone and within API URLs.
        value = "12345678901:" + "A" + "b" * 34
        self.assertTrue(contains_secret(value))
        self.assertTrue(contains_secret("https://api.telegram.org/bot" + value + "/getMe"))


class ClipboardPrivacyStoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "clips.json"
        for attr, value in (("CLIPS_PATH", self.path),
                            ("IMAGE_DIR", Path(folder.name) / "images")):
            patcher = patch.object(clips, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_add_rejects_each_credential_before_any_store_io(self):
        with patch.object(clips, "_read") as read, patch.object(clips, "_write") as write:
            for label, value in credential_cases().items():
                with self.subTest(case=label):
                    self.assertIsNone(clips.add_text(value), label)
            read.assert_not_called()
            write.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_ordinary_entries_round_trip_exactly(self):
        for index, value in enumerate(ORDINARY_TEXT):
            with self.subTest(case=index):
                entry = clips.add_text(value)
                self.assertIsNotNone(entry, f"ordinary case {index}")
                self.assertEqual(clips.load()[0]["text"], value)

    def test_import_filters_new_credentials_and_preserves_existing_entries(self):
        # In-memory legacy fixture only: loading/pinning old items is not a purge.
        legacy = {"id": "legacy", "kind": "text", "time": "2020-01-01",
                  "text": credential_cases()["github_ghp"], "pinned": True}
        new_items = [{"text": value, "time": "2021-01-01"}
                     for value in credential_cases().values()]
        new_items.append({"text": "ordinary import", "time": "2022-01-01"})
        with patch.object(clips, "_read", return_value=[legacy]), \
                patch.object(clips, "_write", return_value=True) as write:
            self.assertTrue(clips.import_transcriptions(new_items))
        saved = write.call_args.args[0]
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0]["text"], "ordinary import")
        self.assertEqual(saved[1], legacy)

    def test_recopied_legacy_credential_does_not_update_store(self):
        with patch.object(clips, "_read") as read, patch.object(clips, "_write") as write:
            self.assertIsNone(clips.add_text(credential_cases()["meta"]))
            read.assert_not_called()
            write.assert_not_called()

    def test_ordinary_add_preserves_a_legacy_credential_without_filtering_history(self):
        legacy = {"id": "legacy", "kind": "text", "time": "2020-01-01",
                  "text": credential_cases()["meta"]}
        with patch.object(clips, "_read", return_value=[legacy]), \
                patch.object(clips, "_write", return_value=True) as write:
            self.assertIsNotNone(clips.add_text("ordinary copy"))
        self.assertEqual(write.call_args.args[0][1], legacy)

    def test_old_keys_hidden_without_implicit_delete_or_reappearance(self):
        entry = {"id": "old", "kind": "text", "pinned": True,
                 "text": credential_cases()["supabase_personal"]}
        self.path.write_text(json.dumps([entry]), encoding="utf-8")
        self.assertEqual(clips.load(), [])
        self.assertEqual(clips.count(), 0)
        self.assertIsNotNone(clips.add_text("safe"))
        self.assertEqual(clips.count(), 1)
        self.assertEqual([e["text"] for e in clips.load()], ["safe"])
        self.assertIn(entry, json.loads(self.path.read_text(encoding="utf-8")))

    def test_restore_cannot_insert_new_credential(self):
        with patch.object(clips, "_read") as read, patch.object(clips, "_write") as write:
            for label, value in credential_cases().items():
                with self.subTest(case=label):
                    self.assertIsNone(clips.restore(
                        {"id": "restored", "kind": "text", "text": value}, 0))
            read.assert_not_called()
            write.assert_not_called()

    def test_skipping_does_not_log_clipboard_content(self):
        with self.assertLogs("clips", level="INFO") as captured:
            clips.add_text(credential_cases()["github_ghp"])
        self.assertEqual(captured.output,
                         ["INFO:clips:Clip skipped: text resembles a credential."])


if __name__ == "__main__":
    unittest.main()
