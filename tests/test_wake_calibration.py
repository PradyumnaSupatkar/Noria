"""Wake calibration: any phrase, the saved settings, the recordings and the level check. No microphone or native model."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from noria.handsfree import HandsfreeFrontend, command_text
from noria.audio.vad import UtteranceConfig
from noria.voice import text as voice_text
from noria.wake import calibrate, phrase, settings
from noria.wake.models import WakeError

MODEL = Path(__file__).resolve().parents[1] / "models" / "sherpa-kws-en-int8"


class PhraseTests(unittest.TestCase):
    @unittest.skipUnless((MODEL / "bpe.model").is_file(), "local wake model not installed")
    def test_spelling_matches_the_pinned_hey_noria_definition_and_any_phrase_works(self):
        from noria.wake.keyword import WAKE_TOKENS
        self.assertEqual(phrase.tokens("Hey Noria", MODEL), WAKE_TOKENS)
        self.assertEqual(phrase.tokens("hi noria", MODEL), ("\u2581HI", "\u2581NO", "RI", "A"))
        self.assertEqual(phrase.tokens("Hey Jarvis", MODEL)[:2], ("\u2581HE", "Y"))
        with self.assertRaises(WakeError):
            phrase.tokens("123 !!", MODEL)

    def test_labels_and_patterns(self):
        self.assertEqual(phrase.label("Hey, Noria!"), "HEY_NORIA")
        lead = phrase.leading_pattern(["Hey Nova", "hi nova"])
        self.assertEqual(lead.sub("", "Hi Nova, open Chrome"), "open Chrome")
        self.assertEqual(lead.sub("", "Nova, mute"), "mute")
        self.assertEqual(lead.sub("", "Novak said"), "Novak said")

    def test_command_text_and_speech_follow_the_configured_phrase(self):
        self.assertEqual(command_text("Hey Nova, open Chrome.", ["Hey Nova"]), "open Chrome.")
        self.assertEqual(command_text("Hey Noria, open Chrome.", ["Hey Nova"]), "Hey Noria, open Chrome.")
        self.assertEqual(command_text("Hey Noria, open Chrome."), "open Chrome.")
        saved = voice_text._WAKE, voice_text._WAKE_LEADS
        self.addCleanup(lambda: setattr(voice_text, "_WAKE", saved[0]) or setattr(voice_text, "_WAKE_LEADS", saved[1]))
        voice_text.set_wake_phrases(["OK Nova"])
        self.assertEqual(voice_text.speakable("Just say OK, Nova to start."), "Just say to start.")
        self.assertTrue(voice_text._is_hey("ok"))


class FrontendTests(unittest.TestCase):
    def test_any_configured_phrase_wakes_and_another_keyword_does_not(self):
        detector = Mock(phrase="Hey Nova")
        frontend = HandsfreeFrontend(detector, Mock(), UtteranceConfig(pre_roll=0), cooldown=0)
        detector.feed.return_value = SimpleNamespace(keyword="Hey Nova")
        self.assertEqual(frontend.feed(np.zeros(512, np.float32), now=1).status, "wake")
        frontend.collector = None
        detector.feed.return_value = SimpleNamespace(keyword="Hey Noria")
        with self.assertRaises(WakeError):
            frontend.feed(np.zeros(512, np.float32), now=5)


class SettingsTests(unittest.TestCase):
    def test_round_trip_and_bad_files_fall_back_to_defaults(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "wake.json"
            self.assertEqual(settings.load(path), settings.WakeSettings())
            saved = settings.WakeSettings("Hey Nova", ["hi nova"], .15, 1.5, 2, device_name="Mic", calibrated="2026-12-01T20:00:00", result={"after": {}})
            settings.save(saved, path)
            self.assertEqual(settings.load(path), saved)
            self.assertEqual(settings.load(path).phrases, ["Hey Nova", "hi nova"])
            path.write_text('{"phrase": "Hey Nova", "threshold": 7}', encoding="utf-8")
            self.assertEqual(settings.load(path), settings.WakeSettings(phrase="Hey Nova"))
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(settings.load(path), settings.WakeSettings())


class LevelTests(unittest.TestCase):
    def test_low_windows_input_volume_is_named_and_settings_offered(self):
        self.assertTrue(calibrate.low_volume(-30, -35))   # Peaks too low: input volume at 13 %.
        self.assertTrue(calibrate.low_volume(-20, -45))
        self.assertFalse(calibrate.low_volume(-8, -28))
        console = SimpleNamespace(interactive=True, ask=Mock(return_value=""))
        with patch("os.startfile", create=True) as start, patch("builtins.print") as shown:
            calibrate.offer_sound_settings(console)
        start.assert_called_once_with("ms-settings:sound")
        self.assertIn("Your microphone volume looks low (Windows input volume). Raise it in Settings > System > "
                      "Sound > Input, then try again.", shown.call_args_list[0].args[0])
        console.ask.return_value = "n"
        with patch("os.startfile", create=True) as start, patch("builtins.print"):
            calibrate.offer_sound_settings(console)
        start.assert_not_called()

    def test_recordings_round_trip_as_16k_wav(self):
        with TemporaryDirectory() as folder:
            take = np.linspace(-.5, .5, 16000, dtype=np.float32)
            calibrate.save_recordings(Path(folder), take[:4000], [take, take], take, take[:8000])
            room, takes, talk, noise = calibrate.load_recordings(Path(folder))
        self.assertEqual(len(takes), 2)
        self.assertLess(float(np.max(np.abs(takes[0] - take))), 1e-3)
        self.assertEqual((len(room), len(talk), len(noise)), (4000, 16000, 8000))
        self.assertEqual(len(calibrate.pad(take, room)), 16000 + 24000)


if __name__ == "__main__":
    unittest.main()
