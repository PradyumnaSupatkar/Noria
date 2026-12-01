"""TTS engine setup against a fake sherpa_onnx module: no models, no native code."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from noria.voice import engines
from noria.voice.engines import (
    SETUP_COMMAND, FakeEngine, KokoroEngine, NullEngine, SpeechEngine, VoiceError,
    load_engine,
)


class Recorder:
    """Stand-in for each sherpa config class: remembers its keyword arguments."""
    def __init__(self, name):
        self.name = name

    def __call__(self, **kwargs):
        return SimpleNamespace(kind=self.name, **kwargs)


class FakeTts:
    instances = []

    def __init__(self, config):
        self.config = config
        self.sample_rate = 24000
        self.num_speakers = 30
        self.calls = []
        FakeTts.instances.append(self)

    lang = "en-us"

    def generate(self, text, config):
        self.calls.append((text, config.sid, config.speed, config.phoneme_codepoints))
        return SimpleNamespace(samples=[0.0, .25, -.25], sample_rate=self.sample_rate)


class GenerationConfig:
    sid, speed, phoneme_codepoints = 0, 1.0, []


def fake_sherpa():
    return SimpleNamespace(
        OfflineTtsKokoroModelConfig=Recorder("kokoro"), OfflineTtsModelConfig=Recorder("model"),
        OfflineTtsConfig=Recorder("config"), OfflineTts=FakeTts, GenerationConfig=GenerationConfig,
    )


def fake_espeak(text, lang):
    """Deterministic stand-in for piper_phonemize.phonemize_espeak."""
    return [list(text.lower())]


TOKENS = "\n".join(f"{symbol} {index}" for index, symbol in enumerate(" .,?abcdefghijklmnopqrstuvwxyzəO")) + "\n"


class EngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        FakeTts.instances.clear()
        runtime = patch("noria.voice.engines._configure_runtime")
        self.runtime = runtime.start()
        self.addCleanup(runtime.stop)
        modules = patch.dict("sys.modules", {"sherpa_onnx": fake_sherpa()})
        modules.start()
        self.addCleanup(modules.stop)
        espeak = patch("noria.voice.phonemes._espeak", return_value=fake_espeak)
        self.espeak = espeak.start()
        self.addCleanup(espeak.stop)

    def install(self, name, files):
        path = self.root / name
        path.mkdir(parents=True)
        for item in files:
            content = {"tokens.txt": TOKENS, "lexicon-us-en.txt": "hello h ə l O\n",
                       "lexicon-gb-en.txt": "hello h ə l ə ʊ\n"}.get(item, "x")
            (path / item).write_text(content, encoding="utf-8")
        return path

    def test_missing_files_name_the_setup_command_and_load_nothing(self):
        for engine in (KokoroEngine,):
            with self.subTest(engine=engine.__name__):
                with self.assertRaises(VoiceError) as error:
                    engine(self.root / "absent")
                message = str(error.exception)
                self.assertIn("noria setup-voice --engine", message)
                self.assertIn("No download was attempted", message)
        self.runtime.assert_not_called()
        self.assertEqual(FakeTts.instances, [])

    def test_incomplete_kokoro_lists_missing_files(self):
        path = self.install("kokoro", ["model.onnx", "tokens.txt"])
        with self.assertRaises(VoiceError) as error:
            KokoroEngine(path)
        self.assertIn("voices.bin", str(error.exception))
        self.assertNotIn("tokens.txt", str(error.exception))

    def test_kokoro_uses_installed_sherpa_kokoro_config(self):
        path = self.install("kokoro", ["model.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt", "lexicon-gb-en.txt"])
        engine = KokoroEngine(path, voice="af_heart", speed=1.2)
        self.runtime.assert_called_once()
        tts = FakeTts.instances[-1]
        model = tts.config.model
        self.assertEqual((model.num_threads, model.provider, model.debug), (4, "cpu", False))  # Kokoro default
        self.assertEqual(model.kokoro.kind, "kokoro")
        self.assertEqual(model.kokoro.model, str(path / "model.onnx"))
        self.assertEqual(model.kokoro.voices, str(path / "voices.bin"))
        self.assertFalse(hasattr(model.kokoro, "data_dir"))  # sherpa-onnx 2.x ignores espeak-ng-data
        self.assertEqual(model.kokoro.lexicon, str(path / "lexicon-us-en.txt"))
        self.assertEqual(engine.sample_rate, 24000)
        samples = engine.synthesize("Hello, Noria?")
        self.assertEqual(samples.dtype, np.float32)
        # Lexicon word "hello" -> həlO; unknown "noria" -> espeak, then mapped to Kokoro's symbols (o -> O; r has no
        # token in this fake vocabulary); punctuation kept; text itself not sent.
        self.assertEqual(tts.calls, [("", 3, 1.2, [[ord(c) for c in "həlO, nOia?"]])])
        self.assertEqual(engine.synthesize("--- !").size, 0)  # nothing speakable -> no generate call
        self.assertEqual(len(tts.calls), 1)
        self.assertIsInstance(engine, SpeechEngine)

    def test_piper_and_kitten_are_gone_and_kokoro_is_the_only_engine(self):
        self.assertEqual(engines.ENGINE_NAMES, ("kokoro", "none"))
        self.assertEqual(set(engines.ENGINE_CLASSES), {"kokoro"})
        for name in ("piper", "kitten"):
            with self.subTest(engine=name), self.assertRaises(VoiceError):
                load_engine(name)
        for symbol in ("PiperEngine", "KittenEngine", "PIPER_VOICES", "KITTEN_VOICES"):
            self.assertFalse(hasattr(engines, symbol), symbol)

    def test_invalid_voice_speed_threads_and_engine(self):
        path = self.install("kokoro", ["model.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt", "lexicon-gb-en.txt"])
        for options in ({"voice": "nobody"}, {"speed": 0}, {"speed": float("nan")}, {"num_threads": 0}, {"voice": "99"}):
            with self.subTest(options=options), self.assertRaises(VoiceError):
                KokoroEngine(path, **options)
        with self.assertRaises(VoiceError):
            load_engine("espeak")

    def test_none_and_fake_engines(self):
        self.assertIsInstance(load_engine("none"), NullEngine)
        self.assertEqual(NullEngine().synthesize("hi").size, 0)
        fake = FakeEngine(fail_on=2)
        self.assertEqual(fake.synthesize("ab").size, 8)
        with self.assertRaises(VoiceError):
            fake.synthesize("x")
        self.assertEqual(fake.texts, ["ab", "x"])

    def test_default_directories_live_under_the_project_models_folder(self):
        for name, path in engines.ENGINE_DIRS.items():
            self.assertEqual(path.parent, Path(__file__).resolve().parents[1] / "models")

    def test_directories_match_setup_voice(self):
        from noria.voice.setup import ASSETS
        self.assertEqual(engines.engine_dir("kokoro"), ASSETS["kokoro"].directory)
        self.assertEqual(set(ASSETS), {"kokoro"})

    def test_kokoro_lexicon_follows_voice_accent(self):
        files = ["model.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt", "lexicon-gb-en.txt"]
        path = self.install("kokoro-both", files)
        for voice, lexicon in (("bm_george", "lexicon-gb-en.txt"), ("bf_emma", "lexicon-gb-en.txt"),
                               ("21", "lexicon-gb-en.txt"), ("am_adam", "lexicon-us-en.txt"), ("af_heart", "lexicon-us-en.txt")):
            with self.subTest(voice=voice):
                KokoroEngine(path, voice=voice)
                self.assertEqual(FakeTts.instances[-1].config.model.kokoro.lexicon, str(path / lexicon))
        engine = load_engine("kokoro", model_dir=path, voice="bm_lewis")
        self.assertEqual(FakeTts.instances[-1].config.model.kokoro.model, str(path / "model.onnx"))
        self.assertEqual(engine.speaker_id, 27)

    def test_int8_kokoro_engine_was_removed(self):
        self.assertNotIn("kokoro-int8", engines.ENGINE_NAMES)
        self.assertNotIn("kokoro-int8", engines.ENGINE_CLASSES)
        with self.assertRaises(VoiceError):
            load_engine("kokoro-int8")

    def test_thread_defaults_per_engine_and_override(self):
        self.assertEqual(engines.DEFAULT_THREADS, {"kokoro": 4})
        kokoro = self.install("k", ["model.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt", "lexicon-gb-en.txt"])
        loaded = load_engine("kokoro", model_dir=kokoro)
        self.assertEqual((loaded.num_threads, FakeTts.instances[-1].config.model.num_threads), (4, 4))
        load_engine("kokoro", model_dir=kokoro, num_threads=3)
        self.assertEqual(FakeTts.instances[-1].config.model.num_threads, 3)

    def test_default_and_documented_voices(self):
        self.assertEqual(engines.DEFAULT_ENGINE, "kokoro")
        self.assertEqual(engines.DEFAULT_VOICES["kokoro"], "af_heart")
        self.assertEqual(engines.MALE_VOICE, "am_puck")
        self.assertEqual(engines.KOKORO_ENGLISH_VOICES["am_puck"], ("male", "American"))
        self.assertEqual(set(engines.DEFAULT_VOICES), {"kokoro"})

    def test_voice_tables_match_the_sherpa_onnx_docs(self):
        self.assertEqual(len(engines.KOKORO_VOICES), 28)
        self.assertEqual((engines.KOKORO_VOICES["af_alloy"], engines.KOKORO_VOICES["am_santa"],
                          engines.KOKORO_VOICES["bf_alice"], engines.KOKORO_VOICES["bm_lewis"]), (0, 19, 20, 27))
        self.assertEqual(sum(1 for g, a in engines.KOKORO_ENGLISH_VOICES.values() if a == "British"), 8)


if __name__ == "__main__":
    unittest.main()
