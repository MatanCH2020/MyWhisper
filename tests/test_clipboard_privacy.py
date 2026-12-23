"""Synthetic credential regression cases; never use real clipboard data."""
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
    return {
        **{f"github_{prefix}": prefix + "_" + "A1b2" * 9
           for prefix in ("ghp", "gho", "ghu", "ghs", "ghr")},
        "github_fine_grained": "github_pat_" + "a1B2_" * 17,
        "telegram": telegram,
        "telegram_url": "https://api.telegram.org/bot" + telegram + "/sendMessage",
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
