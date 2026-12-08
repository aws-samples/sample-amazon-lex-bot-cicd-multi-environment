import io
import json
from pathlib import Path
import sys
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda"))

import export_handler


class ExportHandlerTests(unittest.TestCase):
    def _archive(self, files):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return buffer.getvalue()

    def test_normalize_json_removes_volatile_keys_and_sorts(self):
        raw = json.dumps(
            {
                "z": 1,
                "creationDateTime": "discard",
                "nested": {"lastUpdatedDateTime": "discard", "a": 2},
            }
        ).encode()

        normalized = export_handler.normalize_json(raw)

        self.assertEqual(
            normalized,
            b'{\n  "nested": {\n    "a": 2\n  },\n  "z": 1\n}\n',
        )

    def test_unpack_export_requires_root_manifest(self):
        archive = self._archive({"Bot/Bot.json": "{}"})

        with self.assertRaisesRegex(ValueError, "Manifest.json"):
            export_handler.unpack_export(
                archive,
                repo_bot_dir="bot-definition",
            )

    def test_unpack_export_rejects_parent_traversal(self):
        archive = self._archive(
            {
                "Manifest.json": "{}",
                "../.github/workflows/replace.yml": "malicious",
            }
        )

        with self.assertRaisesRegex(ValueError, "Unsafe archive path"):
            export_handler.unpack_export(
                archive,
                repo_bot_dir="bot-definition",
            )

    def test_unpack_export_normalizes_json(self):
        archive = self._archive(
            {
                "Manifest.json": '{"lastUpdatedDateTime":"discard","version":1}',
                "Example/Bot.json": '{"name":"Example"}',
            }
        )

        files = export_handler.unpack_export(
            archive,
            repo_bot_dir="bot-definition",
        )

        self.assertEqual(
            files["bot-definition/Manifest.json"],
            b'{\n  "version": 1\n}\n',
        )
        self.assertIn("bot-definition/Example/Bot.json", files)

    def test_tree_deletions_remove_only_stale_bot_files(self):
        existing = {
            "README.md",
            "bot-definition/Manifest.json",
            "bot-definition/Old/Intent.json",
        }
        current = {"bot-definition/Manifest.json"}

        deletions = export_handler._tree_deletions(
            existing,
            current,
            "bot-definition",
        )

        self.assertEqual(
            deletions,
            [
                {
                    "path": "bot-definition/Old/Intent.json",
                    "mode": "100644",
                    "type": "blob",
                    "sha": None,
                }
            ],
        )

    def test_release_event_is_scoped_to_bot_and_alias(self):
        event = {
            "detail": {
                "eventSource": "lex.amazonaws.com",
                "eventName": "UpdateBotAlias",
                "requestParameters": {
                    "botId": "BOT123",
                    "botVersion": "7",
                    "botAliasName": "live",
                },
            }
        }

        self.assertEqual(
            export_handler.parse_release_event(
                event,
                expected_bot_id="BOT123",
                expected_alias_name="live",
            ),
            ("BOT123", "7", "live"),
        )

        with self.assertRaisesRegex(ValueError, "EXPECTED_BOT_ID"):
            export_handler.parse_release_event(
                event,
                expected_bot_id="OTHER",
                expected_alias_name="live",
            )
    def test_sample_bot_has_no_enabled_code_hooks_or_healthcare_text(self):
        sample_root = Path(__file__).resolve().parents[1] / "bot-definition"

        def walk(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "enableCodeHookInvocation":
                        self.assertFalse(child)
                    if key == "type":
                        self.assertNotEqual(child, "InvokeDialogCodeHook")
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        combined_text = []
        for path in sample_root.rglob("*.json"):
            text = path.read_text()
            combined_text.append(text.lower())
            walk(json.loads(text))

        sample_text = "\n".join(combined_text)
        for healthcare_term in ("dental", "teeth", "whitening"):
            self.assertNotIn(healthcare_term, sample_text)


if __name__ == "__main__":
    unittest.main()
