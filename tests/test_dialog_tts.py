import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dialog_tts import split_dialog, synthesize_dialog, write_dialog_plan


class DialogSpeakerLabelsTests(unittest.TestCase):
    def test_removes_only_line_initial_speaker_labels(self):
        text = 'Me: Hello: there.\n\tTHEM : Hi.\n\nAsk them: when?\nTheme: Other.'
        self.assertEqual(split_dialog(text), ['Hello: there.\nHi.\n\nAsk them: when?\nTheme: Other.'])

    def test_label_only_dialogue_is_empty(self):
        self.assertEqual(split_dialog('Me:\n\nThem:'), [])

    def test_dry_run_and_synthesis_use_same_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'dialog.txt'
            source.write_text('\nMe: Hello.\n\nThem: Goodbye.\n', encoding='utf-8')
            manifest = write_dialog_plan(source)
            record = json.loads(manifest.read_text(encoding='utf-8'))
            spoken = []

            def synthesize(_title, text):
                spoken.append(text)
                return str(source.with_suffix('.fragment.mp3'))

            def join(cmd, **_kwargs):
                Path(cmd[-1]).touch()

            with patch('dialog_tts.shutil.which', return_value='ffmpeg'), \
                    patch('dialog_tts.subprocess.run', side_effect=join):
                synthesize_dialog(source, synthesize)

        self.assertEqual(record, {
            'number': 1, 'begin_row': 2, 'end_row': 4, 'text': 'Hello.\n\nGoodbye.',
        })
        self.assertEqual(spoken, [record['text']])
