"""Voice chat (Enter to record), the action engine's confirmations and conversation, without I/O."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import unittest
from unittest.mock import Mock, patch

from noria import chat
from noria.audio.backend import AudioError
from noria.audio.levels import AudioLevels
from noria.audio.recording import Recording
from noria.brain.ollama import DEFAULT_CHAT_MODEL, ChatEvent, GenerationSettings, ModelInfo, OllamaError
from noria.speech.models import SpeechError
from noria.speech.recognizer import Transcript

from offline_engine import isolate


def transcript(text):
    return Transcript(text, "en", .95, 1.0, -20, -30, 0)


def reply(text="A conversational answer."):
    return iter([ChatEvent(text), ChatEvent(done=True)])


def proposal():
    """The model proposes a confirmation-tier action: putting the PC to sleep."""
    return iter([ChatEvent(done=True, tool_calls=(
        {"function": {"name": "power", "arguments": {"action": "sleep", "request": "asked"}}},))])


def said(message):
    """What the user said, without the host's trailing time context on the newest request."""
    return message["content"].split("\n\n[Noria host context", 1)[0]


SLEEP = "Put the computer to sleep"


class VoiceSemanticIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.recording = Recording(b"\x00\x04" * 80000, 16000, AudioLevels(.03, .03, 0), 0)
        self.client = Mock()
        self.client.check_model.return_value = ModelInfo(DEFAULT_CHAT_MODEL, "test", "qwen3", "non_thinking")
        self.script()
        self.recognizer = Mock()
        patches = {
            "client_factory": patch("noria.chat.session.OllamaClient", return_value=self.client),
            "speech_factory": patch("noria.chat.OfflineRecognizer", return_value=self.recognizer),
            "capture": patch("noria.chat.record_test", return_value=self.recording),
            "reliability": patch("noria.chat.transcript_rejection_reason", return_value=None),
            "network": patch("socket.create_connection", side_effect=AssertionError("Tests must not access Ollama")),
            "process": patch("subprocess.Popen", side_effect=AssertionError("Tests must not launch applications")),
            "dns": patch("socket.getaddrinfo", side_effect=AssertionError("No DNS in voice unit tests")),
            "connect": patch("socket.socket.connect", side_effect=AssertionError("No socket in voice unit tests")),
        }
        for name, manager in patches.items():
            setattr(self, name, manager.start())
            self.addCleanup(manager.stop)
        self.desktop = isolate(self)

    def script(self, *items):
        """Scripted model rounds, then plain answers."""
        queue = list(items)

        def respond(*_args, **_kwargs):
            item = queue.pop(0) if queue else reply()
            if isinstance(item, BaseException):
                raise item
            return item
        self.client.stream_chat.side_effect = respond

    def invoke(self, utterances, inputs=None, **kwargs):
        self.recognizer.transcribe.side_effect = [transcript(text) if isinstance(text, str) else text for text in utterances]
        if inputs is None:
            inputs = [""] * len(utterances) + ["/quit"]
        output, errors = StringIO(), StringIO()
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output), redirect_stderr(errors):
            status = chat.run_voice_chat(**kwargs)
        return status, output.getvalue(), errors.getvalue()

    def test_formula_one_conversation_and_driver_followup_keep_context(self):
        utterances = ["What is Formula One?", "My favorite drivers are Carlos Sainz and Max Verstappen.", "Tell me more about them."]
        status, _output, errors = self.invoke(utterances)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertEqual(self.client.stream_chat.call_count, 3)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual([said(message) for message in messages if message["role"] == "user"], utterances)
        self.assertEqual([message["role"] for message in messages], ["system", "user", "assistant", "user", "assistant", "user"])
        self.assertEqual(self.desktop.power, [])
        self.network.assert_not_called()

    def test_pending_action_can_be_confirmed_only_once(self):
        self.script(proposal())
        status, output, _errors = self.invoke([SLEEP, "Yes, go ahead", "Yes, go ahead"])
        self.assertEqual(status, 0)
        self.assertIn(SLEEP + "? Say yes or no.", output)
        self.assertEqual(self.desktop.power, [("sleep", 0)])
        self.assertIn("There's nothing waiting for a yes.", output)

    def test_affirmative_conversational_followups_retain_context(self):
        utterances = ["What is Formula One?", "Yeah, Carlos Sainz is my favorite driver.", "Yes, tell me more about him."]
        status, _output, errors = self.invoke(utterances)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertEqual(self.client.stream_chat.call_count, 3)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual([said(message) for message in messages if message["role"] == "user"], utterances)
        self.assertEqual(self.desktop.power, [])

    def test_unrelated_conversation_disarms_pending_before_late_confirmation(self):
        self.script(proposal(), reply("Formula One is a motorsport."))
        status, output, errors = self.invoke([SLEEP, "What is Formula One?", "Yes, go ahead"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertEqual(self.desktop.power, [])
        self.assertIn("There's nothing waiting for a yes.", output)
        self.assertTrue(any(said(call.args[0][-1]) == "What is Formula One?" for call in self.client.stream_chat.call_args_list))

    def test_session_controls_and_unrelated_typed_input_disarm_pending(self):
        for control in ("/clear", "/help", "/unknown", "unrelated typed text"):
            with self.subTest(control=control):
                self.script(proposal())
                status, output, _errors = self.invoke([SLEEP, "Yes, go ahead"], ["", control, "", "/quit"])
                self.assertEqual(status, 0)
                self.assertIn(SLEEP + "? Say yes or no.", output)
                self.assertEqual(self.desktop.power, [])

    def test_skipped_unreliable_audio_disarms_pending(self):
        self.script(proposal())
        self.reliability.side_effect = [None, "not reliable", None]
        status, output, _errors = self.invoke([SLEEP, "noise", "Yes, go ahead"])
        self.assertEqual(status, 0)
        self.assertIn("Skipped:", output)
        self.assertEqual(self.desktop.power, [])

    def test_recording_failure_or_interrupt_disarms_pending(self):
        for failure in (AudioError("disconnected"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                self.script(proposal())
                self.capture.side_effect = [self.recording, failure, self.recording]
                status, _output, _errors = self.invoke([SLEEP, "Yes, go ahead"], ["", "", "", "/quit"])
                self.assertEqual(status, 0)
                self.assertEqual(self.desktop.power, [])

    def test_transcription_error_disarms_pending(self):
        self.script(proposal())
        status, _output, errors = self.invoke([SLEEP, SpeechError("recognition failed"), "Yes, go ahead"])
        self.assertEqual(status, 0)
        self.assertIn("recognition failed", errors)
        self.assertEqual(self.desktop.power, [])

    def test_native_model_error_disarms_pending(self):
        self.script(proposal(), OllamaError("timeout"))
        status, output, errors = self.invoke([SLEEP, "What is Formula One?", "Yes, go ahead"])
        self.assertEqual(status, 0)
        self.assertIn("Chat error (model): timeout", errors)
        self.assertIn("There's nothing waiting for a yes.", output)
        self.assertEqual(self.desktop.power, [])

    def test_native_model_interrupt_cancels_only_current_turn(self):
        self.script(KeyboardInterrupt(), reply("Formula One is a motorsport."))
        status, output, errors = self.invoke(["Tell me a story", "What is Formula One?"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertIn("Response cancelled; this turn was not added to history.", output)
        self.assertIn("Formula One is a motorsport.", output)
        self.assertEqual(self.client.stream_chat.call_count, 2)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual([said(message) for message in messages if message["role"] == "user"], ["What is Formula One?"])

    def test_native_request_reuses_requested_context_and_timeout(self):
        settings = GenerationSettings(num_ctx=2048)
        status, _output, errors = self.invoke(["What is Formula One?"], settings=settings, timeout=7)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.client_factory.assert_called_once_with(timeout=7, keep_alive="5m")
        self.client.stream_chat.assert_called_once()
        self.assertEqual(settings.num_ctx, 2048)
        self.assertIs(self.client.stream_chat.call_args.kwargs["settings"], settings)

    def test_native_defaults_keep_existing_model_context_and_timeout(self):
        status, _output, errors = self.invoke(["What is Formula One?"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.client_factory.assert_called_once_with(timeout=120.0, keep_alive="5m")
        self.client.stream_chat.assert_called_once()
        self.assertEqual(self.client.stream_chat.call_args.kwargs["model"], DEFAULT_CHAT_MODEL)
        self.assertEqual(self.client.stream_chat.call_args.kwargs["settings"].num_ctx, 4096)

    def test_voice_diagnostics_report_the_engine_and_a_single_request(self):
        status, output, errors = self.invoke(["What is Formula One?"], diagnostics=True)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertIn("Engine: new; chat requests 1; outcome answer; stage complete", output)
        self.client.stream_chat.assert_called_once()

    def test_normal_voice_output_omits_technical_metadata(self):
        status, output, errors = self.invoke(["What is Formula One?"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertNotIn("diagnostics", self.client.stream_chat.call_args.kwargs)
        self.assertNotIn("Engine:", output)
        self.assertNotIn("Ollama:", output)
        self.client.stream_chat.assert_called_once()


if __name__ == "__main__":
    unittest.main()
