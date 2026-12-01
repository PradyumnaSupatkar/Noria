"""Wake calibration: any phrase, the saved settings, the sweep's choice and the level check. No microphone or
native model (the sweep's job is exercised with a fake spotter)."""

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
from noria.wake.calibrate import Result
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

    def test_labels_variants_and_patterns(self):
        self.assertEqual(phrase.label("Hey, Noria!"), "HEY_NORIA")
        self.assertEqual(phrase.variants("Hey Noria"), ["hey norya", "hi noria", "hi norya"])
        self.assertEqual(phrase.variants("Jarvis"), [])
        self.assertIn("okay computer", phrase.variants("OK Computer"))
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
            saved = settings.WakeSettings("Hey Nova", ["hi nova"], .15, 1.5, 2, "Mic", "2026-12-01T20:00:00", {"after": {}})
            settings.save(saved, path)
            self.assertEqual(settings.load(path), saved)
            self.assertEqual(settings.load(path).phrases, ["Hey Nova", "hi nova"])
            path.write_text('{"phrase": "Hey Nova", "threshold": 7}', encoding="utf-8")
            self.assertEqual(settings.load(path), settings.WakeSettings(phrase="Hey Nova"))
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(settings.load(path), settings.WakeSettings())


def result(threshold, score=1.0, blanks=1, variants=(), detected=8, false_wakes=0, takes=8):
    return Result(threshold, score, blanks, tuple(variants), detected, takes, false_wakes)


class ChoiceTests(unittest.TestCase):
    def test_needs_seven_of_eight_and_no_false_wake(self):
        self.assertEqual(calibrate.needed(8), 7)
        self.assertEqual(calibrate.needed(10), 9)
        self.assertIsNone(calibrate.choose([result(.1, detected=6), result(.05, false_wakes=1)]))

    def test_most_sensitive_eligible_setting_wins(self):
        results = [result(.25), result(.15), result(.1, false_wakes=2), result(.15, variants=["hi noria"]),
                   result(.2, detected=7), result(.15, score=2.0), result(.15, blanks=2)]
        self.assertEqual(calibrate.choose(results), result(.15, variants=["hi noria"]))
        self.assertEqual(calibrate.choose([result(.3, detected=7), result(.35)]), result(.35))
        self.assertEqual(calibrate.default_result(results), result(.25))

    def test_variant_sets_start_with_the_phrase_alone(self):
        sets = calibrate.variant_sets("Hey Noria")
        self.assertEqual(sets[0], ())
        self.assertIn(("hi noria",), sets)
        self.assertEqual(sets[-1], ("hey norya", "hi noria", "hi norya"))

    def test_sweep_job_counts_takes_and_false_wakes(self):
        class Spotter:
            def __init__(self):
                self.streams = []

            def create_stream(self, keywords):
                stream = SimpleNamespace(keywords=keywords, audio=[], decoded=0)
                stream.accept_waveform = lambda _rate, chunk: stream.audio.append(chunk)
                return stream

            def is_ready(self, stream):
                return stream.decoded < len(stream.audio)

            def decode_stream(self, stream):
                stream.decoded += 1

            def get_result(self, stream):
                return "HEY_NORIA" if stream.audio[stream.decoded - 1].max() > .5 else ""

            def reset_stream(self, stream):
                pass

        loud, quiet = np.full(8000, .9, np.float32), np.zeros(8000, np.float32)
        with patch("noria.wake.keyword.make_spotter", return_value=Spotter()), \
                patch.object(phrase, "keyword_lines", side_effect=lambda phrases, _p, name: [f"{p} @{name}" for p in phrases]):
            job = ("model", "Hey Noria", .25, 1, [(1.0, ()), (2.0, ("hi noria",))], [loud] * 7 + [quiet],
                   np.concatenate([quiet, loud, quiet, loud]), 7)
            first, second = calibrate._sweep_job(job)
        self.assertEqual((first.detected, first.false_wakes), (7, 2))
        self.assertEqual(second.variants, ("hi noria",))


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
            calibrate.save_recordings(Path(folder), take[:4000], [take, take], take)
            room, takes, background = calibrate.load_recordings(Path(folder))
        self.assertEqual(len(takes), 2)
        self.assertLess(float(np.max(np.abs(takes[0] - take))), 1e-3)
        self.assertEqual(len(room), 4000)
        self.assertEqual(len(calibrate.pad(take, room)), 16000 + 24000)


if __name__ == "__main__":
    unittest.main()
