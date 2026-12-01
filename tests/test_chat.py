"""Interactive sessions use mocked local services and synthetic audio only."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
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


class Stream:
    def __init__(self, *events):
        self.events = iter(events)
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        event = next(self.events)
        if isinstance(event, BaseException):
            raise event
        return event

    def close(self):
        self.closed = True


def reply(text="Hello."):
    return Stream(ChatEvent(text), ChatEvent(done=True))


def said(message):
    """What the user said, without the host's trailing time context on the newest request."""
    return message["content"].split("\n\n[Noria host context", 1)[0]


def recording():
    return Recording(bytes(1000), 100, AudioLevels(0.1, 0.05, 0), 0)


def transcript(text="Hello Noria."):
    return Transcript(text, "en", 0.95, 2.0, -12.0, -24.0, 0)


class _SessionHarness(unittest.TestCase):
    def setUp(self):
        # Missing dependency mocks must fail immediately, never wait on Ollama.
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "subprocess.Popen"):
            network_patch = patch(target, side_effect=AssertionError("Session tests must not access the network"))
            network_patch.start()
            self.addCleanup(network_patch.stop)
        self.client = Mock()
        self.client.check_model.return_value = ModelInfo(DEFAULT_CHAT_MODEL, "local-test", "qwen3", "non_thinking")
        self.client.stream_chat.side_effect = lambda *_args, **_kwargs: reply()
        client_patch = patch("noria.chat.session.OllamaClient", return_value=self.client)
        self.factory = client_patch.start()
        self.addCleanup(client_patch.stop)
        isolate(self)
        # One native conversational model response handles ordinary turns.

    def invoke(self, inputs, *, voice=False, **options):
        output, errors = StringIO(), StringIO()
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output), redirect_stderr(errors):
            status = (chat.run_voice_chat if voice else chat.run_text_chat)(**options)
        return status, output.getvalue(), errors.getvalue()


class SessionTests(_SessionHarness):
    def test_text_keeps_successful_context_and_streams_multiple_turns(self):
        streams = [reply("I remember."), reply("Your name is Sam.")]
        self.client.stream_chat.side_effect = streams
        status, output, errors = self.invoke(["My name is Sam.", "What is my name?", "/quit"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.client.check_model.assert_called_once_with(DEFAULT_CHAT_MODEL)
        self.assertEqual(self.client.stream_chat.call_count, 2)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual([(m["role"], said(m)) for m in messages[1:]], [
            ("user", "My name is Sam."), ("assistant", "I remember."),
            ("user", "What is my name?"),
        ])
        self.assertIn("Noria: I remember.", output)
        self.assertIn("Your name is Sam.", output)
        self.assertTrue(all(stream.closed for stream in streams))

    def test_help_unknown_blank_and_clear_controls_do_not_reach_model(self):
        status, output, _errors = self.invoke(["", "/help", "/unknown", "Remember this.", "/clear", "New turn.", "/quit"])
        self.assertEqual(status, 0)
        self.assertEqual(self.client.stream_chat.call_count, 2)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual(len(messages), 2)
        self.assertEqual(said(messages[-1]), "New turn.")
        self.assertIn("Conversation cleared", output)
        self.assertIn("Unknown command", output)

    def test_history_is_bounded_in_live_session(self):
        status, _output, _errors = self.invoke(["One", "Two", "Three", "/quit"], max_turns=1)
        self.assertEqual(status, 0)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual([said(m) for m in messages if m["role"] == "user"], ["Two", "Three"])

    def test_failed_stream_is_closed_and_partial_turn_not_remembered(self):
        broken = Stream(ChatEvent("Partial answer"), OllamaError("stream disconnected"))
        self.client.stream_chat.side_effect = [broken, reply("Complete.")]
        status, output, errors = self.invoke(["First", "Second", "/quit"])
        self.assertEqual(status, 0)
        self.assertTrue(broken.closed)
        self.assertIn("Complete.", output)
        self.assertIn("stream disconnected", errors)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual(len(messages), 2)
        self.assertNotIn("Partial answer", str(messages))

    def test_interrupted_stream_is_closed_and_next_turn_has_clean_context(self):
        interrupted = Stream(ChatEvent("Partial"), KeyboardInterrupt())
        self.client.stream_chat.side_effect = [interrupted, reply("Complete.")]
        status, output, errors = self.invoke(["First", "Second", "/quit"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertTrue(interrupted.closed)
        self.assertIn("Response cancelled", output)
        self.assertEqual(len(self.client.stream_chat.call_args.args[0]), 2)

    def test_incomplete_stream_cannot_commit_a_turn(self):
        broken = Stream(ChatEvent("Not done"))
        self.client.stream_chat.side_effect = [broken, reply("Done.")]
        status, _output, errors = self.invoke(["First", "Second", "/quit"])
        self.assertEqual(status, 0)
        self.assertIn("without completing it", errors)
        self.assertEqual(len(self.client.stream_chat.call_args.args[0]), 2)
        self.assertTrue(broken.closed)

    def test_raw_reasoning_channel_is_rejected_without_display_or_history(self):
        self.client.stream_chat.side_effect = [
            Stream(ChatEvent("<thi"), ChatEvent("nk>private chain"), ChatEvent("</think>Hi."), ChatEvent(done=True)),
            reply("Next."),
        ]
        status, output, errors = self.invoke(["First", "Second", "/quit"], diagnostics=True)
        self.assertEqual(status, 0)
        self.assertNotIn("private chain", output)
        self.assertNotIn("<think", output)
        self.assertIn("reasoning marker", errors)
        self.assertIn("outcome error; stage model", output)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual(len(messages), 2)
        self.assertNotIn("private chain", str(messages))

    def test_empty_reply_is_never_committed_as_an_empty_answer(self):
        self.client.stream_chat.side_effect = [Stream(ChatEvent(done=True)), reply()]
        status, output, _errors = self.invoke(["First", "Second", "/quit"], diagnostics=True)
        self.assertEqual(status, 0)
        self.assertIn("Noria: Sorry, I didn't get a reply. Please try again.", output)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertTrue(all(m["content"].strip() for m in messages if m["role"] == "assistant"))

    def test_literal_think_tags_in_legitimate_answers_are_preserved_and_remembered(self):
        answer = "Use `<think>literal</think>` as the example markup."
        self.client.stream_chat.side_effect = [reply(answer), reply("Next.")]
        status, output, errors = self.invoke(["Explain this tag", "Next question", "/quit"])
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertIn(answer, output)
        self.assertEqual(self.client.stream_chat.call_args.args[0][-2]["content"], answer)

    def test_preflight_failure_prevents_input_and_generation(self):
        self.client.check_model.side_effect = OllamaError("model missing")
        with patch("builtins.input") as read, redirect_stderr(StringIO()):
            status = chat.run_text_chat()
        self.assertEqual(status, 1)
        read.assert_not_called()
        self.client.stream_chat.assert_not_called()

    def test_eof_and_prompt_interrupt_exit_cleanly(self):
        for ending in (EOFError(), KeyboardInterrupt()):
            with self.subTest(ending=type(ending).__name__):
                status, output, errors = self.invoke([ending])
                self.assertEqual(status, 0)
                self.assertEqual(errors, "")
                self.assertIn("Chat ended", output)

    def test_configuration_reaches_only_local_client_and_generation(self):
        settings = GenerationSettings(temperature=0.1, num_predict=32, num_ctx=2048)
        self.client.check_model.return_value = ModelInfo("other:local", "test")
        status, _output, _errors = self.invoke(["Hello", "/quit"], model="other:local", settings=settings, timeout=7)
        self.assertEqual(status, 0)
        self.factory.assert_called_once_with(timeout=7, keep_alive="5m")
        self.client.check_model.assert_called_once_with("other:local")
        kwargs = self.client.stream_chat.call_args.kwargs
        self.assertEqual(set(kwargs), {"model", "settings", "tools"})
        self.assertEqual((kwargs["model"], kwargs["settings"]), ("other:local", settings))

    def test_oversized_typed_request_is_not_sent(self):
        status, output, errors = self.invoke(["a" * 13000, "Hello", "/quit"])
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("Noria: That's too long for me. Try a shorter request.", output)
        self.assertEqual(self.client.stream_chat.call_count, 1)  # Only "Hello" reached the model.
        self.assertNotIn("a" * 100, str(self.client.stream_chat.call_args.args[0]))

    def test_legacy_thinking_notice_and_longer_default_timeout(self):
        self.client.check_model.return_value = SimpleNamespace(
            name="qwen3:4b", version="local-test", thinking_control="hidden",
        )
        status, output, errors = self.invoke(["/quit"], model="qwen3:4b")
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.factory.assert_called_once_with(timeout=120.0, keep_alive="5m")
        self.assertIn("may think before answering", output)
        self.assertIn("first visible reply may take longer", output)
        self.client.check_model.assert_called_once_with("qwen3:4b")


class VoiceSessionTests(_SessionHarness):
    def setUp(self):
        super().setUp()
        self.recognizer = Mock()
        self.recognizer.transcribe.return_value = transcript()
        recognizer_patch = patch("noria.chat.OfflineRecognizer", return_value=self.recognizer)
        self.recognizer_class = recognizer_patch.start()
        self.addCleanup(recognizer_patch.stop)
        capture_patch = patch("noria.chat.record_test", return_value=recording())
        self.capture = capture_patch.start()
        self.addCleanup(capture_patch.stop)
        reliability_patch = patch("noria.chat.transcript_rejection_reason", return_value=None)
        self.reliable = reliability_patch.start()
        self.addCleanup(reliability_patch.stop)

    def test_voice_loads_whisper_once_and_retains_context_across_recordings(self):
        status, output, errors = self.invoke(["", "", "/quit"], voice=True)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.recognizer_class.assert_called_once_with()
        self.assertEqual(self.capture.call_count, 2)
        self.assertEqual(self.recognizer.transcribe.call_count, 2)
        self.capture.assert_called_with(device=None, sample_rate=None)
        self.recognizer.transcribe.assert_called_with(self.capture.return_value.pcm, 100, gain_db=0.0, language="en")
        self.assertEqual(len(self.client.stream_chat.call_args.args[0]), 4)
        self.assertIn("Recognized text: Hello Noria.", output)

    def test_ordinary_voice_conversation_preserves_formula_one_context(self):
        requests = [
            "What is Formula One?",
            "My favorite drivers are Carlos Sainz and Max Verstappen.",
            "Tell me more about them.",
        ]
        self.recognizer.transcribe.side_effect = [transcript(text) for text in requests]
        self.client.stream_chat.side_effect = [
            reply("Formula One is a motorsport championship."),
            reply("Great choices, both are fast."),
            reply("Carlos Sainz and Max Verstappen are Formula One drivers."),
        ]
        status, output, errors = self.invoke(["", "", "", "/quit"], voice=True)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertEqual(self.client.stream_chat.call_count, 3)
        self.assertEqual([said(call.args[0][-1]) for call in self.client.stream_chat.call_args_list], requests)
        messages = self.client.stream_chat.call_args.args[0]
        self.assertEqual([said(message) for message in messages if message["role"] == "user"], requests)
        self.assertEqual(len(messages), 6)
        self.assertIn("Carlos Sainz and Max Verstappen", output)

    def test_oversized_transcript_is_not_sent(self):
        self.recognizer.transcribe.side_effect = [transcript("word " * 3000), transcript("Hello Noria.")]
        status, output, errors = self.invoke(["", "", "/quit"], voice=True)
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("Noria: That's too long for me. Try a shorter request.", output)
        self.assertEqual(self.client.stream_chat.call_count, 1)  # Only the second recording reached the model.

    def test_empty_and_unreliable_transcripts_never_reach_llm(self):
        self.recognizer.transcribe.side_effect = [transcript(""), transcript("Maybe hallucinated.")]
        self.reliable.side_effect = ["No speech was recognized.", "Speech confidence was too low."]
        status, output, errors = self.invoke(["", "", "/quit"], voice=True)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertEqual(self.capture.call_count, 2)
        self.assertIn("Skipped:", output)
        self.client.stream_chat.assert_not_called()

    def test_voice_controls_and_arbitrary_typed_text_do_not_capture(self):
        status, output, errors = self.invoke(["/help", "/clear", "typed message", "/unknown", "/quit"], voice=True)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.capture.assert_not_called()
        self.client.stream_chat.assert_not_called()
        self.assertIn("Press Enter to record", output)

    def test_ollama_preflight_failure_does_not_load_whisper_or_microphone(self):
        self.client.check_model.side_effect = OllamaError("service unavailable")
        status, _output, errors = self.invoke([], voice=True)
        self.assertEqual(status, 1)
        self.assertIn("service unavailable", errors)
        self.recognizer_class.assert_not_called()
        self.capture.assert_not_called()

    def test_missing_speech_model_prevents_prompt_and_capture(self):
        self.recognizer_class.side_effect = SpeechError("Small model is missing")
        status, _output, errors = self.invoke([], voice=True)
        self.assertEqual(status, 1)
        self.assertIn("Small model is missing", errors)
        self.capture.assert_not_called()

    def test_microphone_and_transcription_errors_return_to_prompt(self):
        self.capture.side_effect = [AudioError("device unplugged"), recording(), recording()]
        self.recognizer.transcribe.side_effect = [SpeechError("recognition failed"), transcript()]
        status, _output, errors = self.invoke(["", "", "", "/quit"], voice=True)
        self.assertEqual(status, 0)
        self.assertIn("device unplugged", errors)
        self.assertIn("recognition failed", errors)
        self.client.stream_chat.assert_called_once()

    def test_recording_interrupt_cancels_only_that_turn(self):
        self.capture.side_effect = [KeyboardInterrupt(), recording()]
        status, output, errors = self.invoke(["", "", "/quit"], voice=True)
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.assertIn("Voice turn cancelled", output)
        self.client.stream_chat.assert_called_once()

    def test_voice_settings_hints_and_separate_latencies_are_reported(self):
        with patch("noria.chat.perf_counter", side_effect=[0, 2, 10, 15.1]), \
                patch("noria.chat.speech.perf_counter", side_effect=[20, 21.5]):
            status, output, errors = self.invoke(
                ["", "/quit"], voice=True, speech_model_dir=Path("local/small"),
                device=7, sample_rate=44100, gain_db=-3, language="en",
                hotwords="Noria, Python", diagnostics=True,
            )
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")
        self.recognizer_class.assert_called_once_with(Path("local/small"))
        self.capture.assert_called_once_with(device=7, sample_rate=44100)
        self.recognizer.transcribe.assert_called_once_with(
            self.capture.return_value.pcm, 100, gain_db=-3, language="en", hotwords="Noria, Python",
        )
        self.assertIn("Speech model loading: 2.000s", output)
        self.assertIn("Audio capture: 5.100s wall", output)
        self.assertIn("Speech transcription: 1.500s", output)
        self.assertIn("Ollama: first visible token ", output)
