"""Act only when confident (--confident, on by default): the gating of the model's calls. It may only ask or drop, never allow more."""

import unittest

from noria.agent.interpret import bare_reference, may_be_corrected

from action_core_helpers import call
from test_interpret import engine_with, reading


def confident(readings, *rounds, desktop=None):
    engine, desktop, model = engine_with(readings, *rounds, desktop=desktop)
    engine.confident = True
    return engine, desktop, model


class CertaintyTests(unittest.TestCase):
    def test_high_certainty_acts(self):
        engine, desktop, _model = confident([reading("mute the sound")], [call("volume", action="mute")], "Muted.")
        engine.respond("the sound, could you get it muted")
        self.assertTrue(desktop.muted)

    def test_medium_certainty_asks_a_yes_or_no_that_works(self):
        engine, desktop, _model = confident([reading("mute the sound", sure="medium")], [call("volume", action="mute")], "Muted.")
        result = engine.respond("the sound maybe, getting it muted")
        self.assertEqual((result.outcome, desktop.muted), ("confirm", False))
        self.assertTrue(result.text.endswith("Say yes or no."))
        engine.respond("yes")
        self.assertTrue(desktop.muted)

    def test_low_certainty_asks_with_choices(self):
        engine, desktop, _model = confident([reading("change the sound", sure="low", which=["mute it", "turn it up"])])
        result = engine.respond("the sound, the usual thing")
        self.assertEqual((result.outcome, result.text), ("clarify", "Did you mean mute it or turn it up?"))
        engine, desktop, _model = confident([reading("mute the sound", sure="low")], [call("volume", action="mute")])
        result = engine.respond("the sound, the usual thing")
        self.assertEqual((result.outcome, desktop.muted), ("clarify", False))
        self.assertIn("or something else?", result.text)

    def test_medium_may_read(self):
        engine, _desktop, model = confident([reading("what time is it", "ask", "medium")], [call("get_time", request=None)], "It is noon.")
        engine.respond("the clock, what does it say")
        self.assertTrue(model.tool_results())

    def test_without_a_reading_only_a_plain_command_acts(self):
        engine, desktop, _model = confident(["garbage"], [call("volume", action="mute")])
        self.assertEqual(engine.respond("the sound, I'd rather it was off").outcome, "confirm")
        engine, desktop, _model = confident([], [call("volume", action="mute")], "Muted.")
        engine.respond("mute the sound")
        self.assertTrue(desktop.muted)

    def test_a_disruptive_tool_keeps_its_own_question(self):
        engine, desktop, _model = confident([reading("restart the computer")], [call("power", action="restart")])
        result = engine.respond("the computer, go and restart it for me")
        self.assertEqual((result.outcome, desktop.power), ("confirm", []))
        self.assertIn("Restart the computer", result.text)


class HostSignalTests(unittest.TestCase):
    def test_negation_hypothetical_and_speech_only_never_act(self):
        for text in ("don't mute the sound", "would muting the sound help?", "what would happen if I muted the sound",
                     "say mute the sound", "how do I mute the sound"):
            with self.subTest(text):
                engine, desktop, _model = confident([reading("mute the sound")], [call("volume", action="mute")], "Okay.", "Okay.")
                try:
                    engine.respond(text)
                except AssertionError:
                    pass  # The scripted model ran out of rounds; only the effect matters here.
                self.assertFalse(desktop.muted)

    def test_a_reading_of_no_never_acts(self):
        engine, desktop, _model = confident([reading("leave the sound on", "no")], "Okay.")
        engine.respond("the sound can stay as it is")
        self.assertFalse(desktop.muted)

    def test_an_unresolved_it_is_asked_about(self):
        engine, _desktop, _model = confident([reading("close it")])
        result = engine.respond("well please go and close it")
        self.assertEqual((result.outcome, result.text), ("clarify", 'What do you mean by "it"?'))

    def test_bare_references(self):
        for text, word in (("close it", "it"), ("move that to Pictures", "that"), ("read this page", ""), ("make it louder", ""),
                           ("turn it up", ""), ("close the window", "")):
            self.assertEqual(bare_reference(text), word, text)

    def test_page_text_never_starts_an_action(self):
        from noria.agent.loop import _Turn
        engine, desktop, _model = confident([])
        turn = _Turn("what is on this page", ("volume",), [{}], gated=True)
        turn.tainted = True
        self.assertIsNone(engine._handle_call(turn, "volume", {"action": "mute", "request": "asked"}))
        self.assertEqual((desktop.muted, turn.operations[-1].status), (False, "denied"))

    def test_a_change_of_mind_is_resolved_first_or_not_run_as_said(self):
        self.assertTrue(may_be_corrected("mute, no, unmute the sound"))
        self.assertFalse(may_be_corrected("--no-memory"))
        engine, desktop, _model = confident([reading("pause the music", sure="low")], "Which one?")
        engine.respond("close Notepad, no, hmm")
        self.assertEqual(desktop.closed, [])


class OnlyWhatWasAskedTests(unittest.TestCase):
    def test_an_extra_action_is_asked_about_not_done(self):
        engine, desktop, _model = confident([reading("mute the sound")], [call("volume", action="mute"), call("media", action="next")])
        result = engine.respond("the sound, could you get it muted")
        self.assertEqual((desktop.muted, desktop.media, result.outcome), (True, [], "confirm"))

    def test_a_different_action_is_asked_about_not_done(self):
        engine, desktop, _model = confident([reading("mute the sound")], [call("launch_app", app="Spotify")])
        result = engine.respond("the sound, could you get it muted")
        self.assertEqual((desktop.launched, result.outcome), ([], "confirm"))

    def test_opening_is_dropped_when_not_asked(self):
        from noria.agent.loop import _Turn
        engine, _desktop, _model = confident([])
        turn = _Turn("rename lease to old lease", ("open_file",), [{}], groups=("files",), gated=True, words="rename lease to old lease")
        self.assertIsNone(engine._handle_call(turn, "open_file", {"name": "lease"}))
        self.assertEqual(turn.operations[-1].status, "denied")

    def test_every_step_of_a_request_still_runs(self):
        engine, desktop, _model = confident([reading("mute the sound and lock the screen")],
                                            [call("volume", action="mute"), call("lock_screen")], "Done.")
        engine.respond("the sound muted please and then the screen locked")
        self.assertEqual((desktop.muted, desktop.locked), (True, True))

    def test_only_with_the_reading(self):
        engine, _desktop, _model = engine_with([])
        self.assertFalse(engine.confident)
        from action_core_helpers import ScriptedModel
        from noria.agent.loop import AgentEngine
        from noria.brain.ollama import GenerationSettings
        made = AgentEngine(ScriptedModel(), model="m", settings=GenerationSettings(), registry=engine.registry, context=engine.context,
                           interpreting=False, confident=True)
        self.assertFalse(made.confident)


class SwitchTests(unittest.TestCase):
    def test_on_by_default_everywhere(self):
        import inspect
        from noria.agent.loop import build_engine
        from noria.chat import run_text_chat, run_voice_chat
        from noria.handsfree import run_handsfree
        for made in (build_engine, run_text_chat, run_voice_chat, run_handsfree):
            self.assertIs(inspect.signature(made).parameters["confident"].default, True, made.__name__)

    def test_the_app_switches(self):
        from unittest.mock import patch
        from noria import cli
        for flags, expected in (([], {}), (["--interpret", "off"], {"interpret": False}), (["--confident", "off"], {"confident": False})):
            with patch.object(cli, "run_text_chat", return_value=0) as run:
                cli.main(["chat", *flags])
            got = {k: v for k, v in run.call_args.kwargs.items() if k in {"interpret", "confident"}}
            self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
