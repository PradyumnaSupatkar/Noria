"""Hands-free fix round from a live voice test: confirmation answers (a longer window, a fresh confirmation for a
repeated request), misheard app names, preloading with the same options, shorter end of speech for short
commands, short spoken confirmations, the Downloads route, and push-to-talk."""

import unittest
from unittest.mock import Mock

from noria.agent.policy import Policy
from noria.audio.hotkey import parse_hotkey
from noria.audio.vad import UtteranceCollector, UtteranceConfig
from noria.brain.ollama import GenerationSettings, OllamaClient
from noria.chat.speech import prepare_spoken
from noria.handsfree import CONFIRM_ANSWER_SECONDS, _answer_window
from noria.speech.postprocess import fix_app_name, phonetic_key

from action_core_helpers import call, make_engine


class ConfirmationAnswerTests(unittest.TestCase):
    def test_a_pending_confirmation_gets_at_least_8_seconds(self):
        engine, _desktop, _model = make_engine([call("power", action="sleep")])
        self.assertEqual(_answer_window(engine, 3.0), 3.0)
        engine.respond("put the computer to sleep")
        self.assertIsNotNone(engine.pending)
        self.assertEqual(_answer_window(engine, 3.0), CONFIRM_ANSWER_SECONDS)

    def test_the_same_request_after_a_lost_answer_asks_afresh_and_never_refuses(self):
        clock = Mock(return_value=0.0)
        engine, desktop, model = make_engine([call("power", action="sleep")], "Going to sleep now.", clock=clock)
        first = engine.respond("put the computer to sleep")
        self.assertEqual(first.outcome, "confirm")
        clock.return_value = 61.0  # The answer was lost and the confirmation timed out.
        again = engine.respond("Put the computer to sleep.")
        self.assertEqual(again.outcome, "confirm")
        self.assertEqual(again.text, first.text)
        self.assertEqual(len(model.requests), 1)  # The host asked again; the model never saw a refusal note.
        engine.respond("yes")
        self.assertEqual([kind for kind, _ in desktop.power], ["sleep"])


class AppNameTests(unittest.TestCase):
    APPS = ["Brave", "Google Chrome", "Notepad", "Spotify", "Discord", "Steam"]

    def test_misheard_app_names_sound_like_the_real_one(self):
        self.assertEqual(phonetic_key("breathe"), phonetic_key("Brave"))
        self.assertEqual(phonetic_key("breath"), phonetic_key("Brave"))
        for heard in ("close breathe", "close breath"):
            with self.subTest(heard=heard):
                self.assertEqual(fix_app_name(heard, candidates=self.APPS, running=["Brave"])[0], "close Brave")
        self.assertEqual(fix_app_name("close notepad", candidates=self.APPS)[0], "close notepad")  # Known: untouched.
        self.assertEqual(fix_app_name("close all", candidates=self.APPS)[0], "close all")  # Too short to guess.

    def test_a_spoken_close_breathe_closes_brave(self):
        engine, desktop, model = make_engine()
        window = desktop.add_window("New Tab - Brave", "brave.exe")
        spoken = prepare_spoken("close breathe", engine)
        self.assertEqual(spoken, "close Brave")
        result = engine.respond(spoken)
        self.assertEqual(desktop.closed, [window.handle])
        self.assertEqual(model.requests, [])
        self.assertIn("Closed", result.text)

    def test_an_unsure_name_asks_did_you_mean(self):
        engine, desktop, _model = make_engine([call("close_app", app="brev")], "Okay.")
        desktop.add_window("New Tab - Brave", "brave.exe")
        desktop.add_window("Steam", "steam.exe")
        result = engine.respond("close brev")
        self.assertIn("Did you mean Brave?", result.text)


class LatencyTests(unittest.TestCase):
    def test_preload_sends_exactly_the_options_of_every_request(self):
        client = OllamaClient()
        sent = {}
        client._json = lambda path, body=None: sent.setdefault(path, body) or {}
        settings = GenerationSettings()
        self.assertTrue(client.preload("qwen3:4b-instruct", settings))
        chat = client._payload([{"role": "user", "content": "hi"}], model="qwen3:4b-instruct", settings=settings,
                               tools=None, streaming=True)
        self.assertEqual(sent["/api/chat"]["options"], chat["options"])
        self.assertEqual(sent["/api/chat"]["messages"], [])
        self.assertEqual(sent["/api/chat"]["keep_alive"], chat["keep_alive"])

    def test_a_short_command_ends_sooner_than_long_speech(self):
        import numpy as np
        config = UtteranceConfig(end_silence=.8, short_end_silence=.45, pre_roll=0)
        frame = np.zeros(512, dtype=np.float32)

        def silence_until_end(voiced_frames: int) -> float:
            collector = UtteranceCollector(config)
            collector.begin(np.empty(0, dtype=np.float32))
            for _ in range(voiced_frames):
                collector.push(frame, .9)
            for quiet in range(1, 200):
                event = collector.push(frame, 0.0)
                if event is not None:
                    return quiet * 512 / 16000
            return 0.0
        self.assertLess(silence_until_end(20), .5)    # "pause": about 0.6 s of speech
        self.assertGreater(silence_until_end(60), .79)  # two seconds of speech keep the full 0.8 s

    def test_host_actions_are_spoken_as_short_confirmations(self):
        from noria.browser.fake import FakeBrowserBridge
        engine, _desktop, _model = make_engine()
        bridge = FakeBrowserBridge()
        bridge.add_tab("chrome", 100)
        engine.context.browser = bridge
        printed, spoken = [], []
        result = engine.respond("pause the video", on_text=printed.append, on_speech=spoken.append)
        self.assertEqual("".join(printed), "Paused the video.")
        self.assertEqual("".join(spoken), "Paused.")
        self.assertEqual(result.text, "Paused the video.")

    def test_open_downloads_folder_needs_no_model_round(self):
        import shutil
        import tempfile
        from noria.files.sandbox import make_sandbox
        root = tempfile.mkdtemp(prefix="noria-dl-")
        self.addCleanup(shutil.rmtree, root, True)
        engine, desktop, model = make_engine()
        engine.context.files = make_sandbox(root, desktop=desktop)
        result = engine.respond("open Downloads folder")
        self.assertEqual(model.requests, [])
        self.assertEqual(len(engine.context.files.shell.opened), 1)
        self.assertIn("Downloads", result.text)


class PushToTalkTests(unittest.TestCase):
    def test_hotkeys_parse_and_need_a_modifier(self):
        self.assertEqual(parse_hotkey("ctrl+alt+space"), (0x2 | 0x1, 0x20))
        self.assertEqual(parse_hotkey("Ctrl+Shift+F9"), (0x2 | 0x4, 0x78))
        for bad in ("space", "shift+a", "ctrl+alt+nope"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_hotkey(bad)

    def test_push_to_talk_starts_a_capture_like_the_wake_word(self):
        from noria.handsfree import HandsfreeFrontend
        frontend = HandsfreeFrontend(Mock(), Mock(), UtteranceConfig(pre_roll=0), cooldown=0)
        self.assertFalse(frontend.active)
        frontend.start_capture(keep_context=False)
        self.assertTrue(frontend.active)
        self.assertFalse(frontend.follow_up)

    def test_auto_uses_the_first_hotkey_that_registers(self):
        from unittest.mock import patch
        from noria.audio import hotkey as module

        def fake(taken):
            class Fake(module.PushToTalk):
                def start(self):
                    self.error = "already used by another program" if self.hotkey in taken else ""
                    return self
            return Fake

        with patch.object(module, "PushToTalk", fake({"ctrl+alt+space"})):
            active, note = module.start_push_to_talk("auto")
            self.assertEqual(active.label, "Ctrl+Alt+Q")
            self.assertIn("Push-to-talk: Ctrl+Alt+Q", note)
        with patch.object(module, "PushToTalk", fake(set(module.AUTO_HOTKEYS))):
            active, note = module.start_push_to_talk("auto")
            self.assertIsNone(active)
            self.assertIn("Ctrl+Alt+F9", note)
        with patch.object(module, "PushToTalk", fake({"ctrl+alt+space"})):
            active, note = module.start_push_to_talk("ctrl+alt+space")
            self.assertIsNone(active)  # An explicit choice is not replaced by another combination.
        self.assertEqual(module.start_push_to_talk(None), (None, "Push-to-talk: off."))


if __name__ == "__main__":
    unittest.main()
