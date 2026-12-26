import json
import unittest
from unittest.mock import Mock, patch

from pynput import keyboard

from neyra.data_transfer import create_backup, validate_backup
from neyra.hotkeys import Hotkeys
from neyra.shortcuts import DEFAULT_SHORTCUTS, load_bindings
from neyra.text_tools import apply_style, apply_voice_commands, clean_text, load_app_styles
from tests.test_data_transfer import sample_settings

OLD = {action: value for action, value in DEFAULT_SHORTCUTS.items() if action != "paste_last"}


class VoiceCommandTests(unittest.TestCase):
    def test_commands_and_newlines_survive_cleanup(self):
        for spoken, expected in (
            ("Hello. New line. World.", "Hello.\nWorld."),
            ("dear Bob, new paragraph, thanks for that", "Dear Bob,\n\nThanks for that."),
            ("Buy milk. Buy eggs. Scratch that. Buy bread.", "Buy milk. Buy bread."),
            ("Yes, meet at five, scratch that", "Yes."),
            ("One. New line. Two. Scratch that. Three.", "One.\nThree."),
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(clean_text(apply_voice_commands(spoken)), expected)
        self.assertEqual(apply_style(apply_voice_commands("Done. New line."), "Natural"), "Done.\n")

    def test_ordinary_sentences_are_untouched(self):
        for text in ("We launched a new line of products.", "Please scratch that itch for me."):
            self.assertEqual(apply_voice_commands(text), text)


class PasteAndAppStyleTests(unittest.TestCase):
    def test_old_shortcuts_gain_paste_last_without_clashing(self):
        settings = Mock()
        settings.value.return_value = json.dumps(OLD)
        self.assertEqual(load_bindings(settings), DEFAULT_SHORTCUTS)
        custom = {**OLD, "selection": "Ctrl+Alt+V"}
        settings.value.return_value = json.dumps(custom)
        loaded = load_bindings(settings)
        self.assertEqual(loaded["selection"], "Ctrl+Alt+V")
        self.assertEqual(loaded["paste_last"], "Alt+Shift+V")

    def test_hotkey_emits_once_per_press(self):
        with patch("neyra.hotkeys.keyboard.Listener") as listener:
            hotkeys = Hotkeys()
            hotkeys.start()
        self.addCleanup(hotkeys.stop)
        pasted = Mock()
        hotkeys.paste_last_requested.connect(pasted)
        down = listener.call_args.kwargs["on_press"]
        for key in (keyboard.Key.ctrl_l, keyboard.Key.alt_l, keyboard.KeyCode.from_vk(86)):
            down(key)
        down(keyboard.KeyCode.from_vk(86))
        pasted.assert_called_once()

    def test_backups_accept_old_files_and_reject_bad_app_styles(self):
        payload = create_backup(sample_settings())
        payload["data"]["shortcuts"] = OLD
        del payload["data"]["app_styles"], payload["data"]["voice_commands"]
        restored = validate_backup(payload)
        self.assertEqual(json.loads(restored["shortcuts"]), DEFAULT_SHORTCUTS)
        self.assertTrue(restored["voice_commands"])
        payload["data"]["app_styles"] = {"slack.exe": "Shouting"}
        with self.assertRaises(ValueError):
            validate_backup(payload)

    def test_saved_app_styles_drop_bad_entries(self):
        settings = Mock()
        settings.value.return_value = json.dumps({"Slack.exe": "Formal", "x": "Shouting"})
        self.assertEqual(load_app_styles(settings), {"slack.exe": "Formal"})


if __name__ == "__main__":
    unittest.main()
