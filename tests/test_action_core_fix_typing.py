"""Fix 2: dictated text is typed at once; text the model wrote is read back and confirmed;
launching an unnamed app only to type into it asks first."""

import unittest

from noria.agent.context import ToolContext
from noria.agent.policy import CONFIRM, RUN, Policy
from noria.tools import build_registry
from noria.tools.app_index import AppIndex
from noria.tools.fake import FakeDesktop
from noria.tools.input import dictated, readback

from action_core_helpers import call, make_engine

POEM = "Soft rain on the window, grey skies hum along, the garden drinks slowly"


def notepad_desktop():
    desktop = FakeDesktop()
    notepad = desktop.add_window("Untitled - Notepad", "notepad.exe", front=False)
    return desktop, notepad


class DictationTests(unittest.TestCase):
    def test_users_own_words_count_as_dictation(self):
        for text, request in (("Hello I am Noria", "Open Notepad and write Hello I am Noria"),
                              ("Hello, I am Noria.", "right hello I am noria into the notepad"),
                              ("Don't open Chrome.", 'Type "Don\'t open Chrome." into Notepad'),
                              ("shopping list", "Open Notepad, write shopping list, then minimise it")):
            self.assertTrue(dictated(text, request), text)
        for text, request in ((POEM, "write a short poem about rain into Notepad"),
                              ("Hello, world!", "Write something into my open Notepad window."),
                              ("My name is Sam.", "Put that in there."),
                              ("Hello", "help")):
            self.assertFalse(dictated(text, request), text)

    def test_readback_is_shortened_for_long_text(self):
        long_text = "word " * 100
        self.assertTrue(readback(long_text).endswith("(100 words)"))
        self.assertEqual(readback("short"), "short")


class TypingFlowTests(unittest.TestCase):
    def test_dictated_text_is_typed_immediately(self):
        desktop, notepad = notepad_desktop()
        engine, _, _ = make_engine([call("type_text", text="meeting at noon", app="Notepad")], "Typed it.",
                                   desktop=desktop)
        result = engine.respond("write meeting at noon into Notepad")
        self.assertEqual(result.outcome, "action")
        self.assertEqual(desktop.text, {notepad.handle: "meeting at noon"})

    def test_poem_is_read_back_then_typed_on_yes(self):
        desktop, notepad = notepad_desktop()
        engine, _, _ = make_engine([call("type_text", text=POEM, app="Notepad")], "Typed the poem into Notepad.",
                                   desktop=desktop)
        asked = engine.respond("write a short poem about rain into Notepad")
        self.assertEqual(asked.outcome, "confirm")
        # Over 12 words: summarised aloud, the full text shown.
        self.assertEqual(asked.text, "I'll type a short poem about rain into Notepad, 13 words. Go ahead?")
        self.assertEqual(asked.detail, POEM)
        self.assertEqual(desktop.typed, [])
        self.assertTrue(engine.awaiting_answer)  # Hands-free opens its answer window.
        self.assertEqual(engine.respond("yes").text, "Typed your text into Notepad.")  # Host-written after the yes.
        self.assertEqual(desktop.text, {notepad.handle: POEM})

    def test_poem_declined_types_nothing(self):
        desktop, _ = notepad_desktop()
        engine, _, _ = make_engine([call("type_text", text=POEM, app="Notepad")], desktop=desktop)
        engine.respond("write a short poem about rain into Notepad")
        self.assertEqual(engine.respond("no").text, "Okay, I won't.")
        self.assertEqual(desktop.typed, [])

    def test_invented_text_for_write_something_asks_first(self):
        desktop, _ = notepad_desktop()
        engine, _, _ = make_engine([call("type_text", text="Hello, world!", app="Notepad")], desktop=desktop)
        result = engine.respond("Write something into my open Notepad window.")
        self.assertEqual(result.outcome, "confirm")
        self.assertIn("'Hello, world!'", result.text)
        self.assertEqual(desktop.typed, [])


class LaunchToTypeTests(unittest.TestCase):
    def context(self, desktop, request):
        ctx = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries, clock=desktop.monotonic), policy=Policy())
        ctx.begin_request(request)
        return ctx

    def test_unnamed_app_for_typing_is_confirmed(self):
        launch = build_registry().get("launch_app")
        ctx = self.context(FakeDesktop(), "Please type Hello from Noria.")
        decision = ctx.policy.decide(launch, {"app": "Notepad", "request": "asked"}, ctx)
        self.assertEqual((decision.action, decision.question), (CONFIRM, "Open Notepad to type into it? Say yes or no."))

    def test_named_app_or_non_typing_request_launches(self):
        launch = build_registry().get("launch_app")
        for request, app in (("Open Notepad and write hello", "Notepad"), ("write hello in note pad", "Notepad"),
                             ("type hello in vs code", "VS Code"), ("could you bring up my coding environment?", "VS Code")):
            ctx = self.context(FakeDesktop(), request)
            self.assertEqual(ctx.policy.decide(launch, {"app": app, "request": "asked"}, ctx).action, RUN, request)
        # A wish that names no app ("I feel like programming" -> VS Code) is the model's idea: the host asks.
        ctx = self.context(FakeDesktop(), "I feel like programming")
        decision = ctx.policy.decide(launch, {"app": "VS Code", "request": "asked"}, ctx)
        self.assertEqual((decision.action, decision.question), ("confirm", "Open Visual Studio Code? Say yes or no."))

    def test_already_open_app_is_not_a_guess(self):
        desktop, _ = notepad_desktop()
        launch = build_registry().get("launch_app")
        ctx = self.context(desktop, "Please type Hello from Noria.")
        self.assertEqual(ctx.policy.decide(launch, {"app": "Notepad", "request": "asked"}, ctx).action, RUN)

    def test_launch_then_type_after_yes(self):
        engine, desktop, _ = make_engine([call("launch_app", app="Notepad")], [call("type_text", text="Hello from Noria")],
                                         "Opened Notepad and typed your text.")
        asked = engine.respond("Please type Hello from Noria.")
        # Round 4: nowhere to type, so the host asks where (the model's guess at Notepad is never needed).
        self.assertEqual(asked.text, "Which app should I type that into?")
        self.assertEqual(desktop.launched, [])
        engine.respond("Notepad")
        self.assertEqual(desktop.launched, ["Notepad"])
        self.assertEqual(list(desktop.text.values()), ["Hello from Noria"])



def garbling_desktop(*, typed=None):
    """Notepad where typing changes the document but the text does not arrive as sent
    (``typed`` characters only, when given: focus moved away part-way)."""
    desktop, notepad = notepad_desktop()
    real = desktop.type_text

    def type_text(handle, text):
        count = real(handle, text if typed is None else text[:typed])
        desktop.text[handle] = desktop.text[handle].lower() + "zz" if typed is None else desktop.text[handle]
        return count
    desktop.type_text = type_text
    return desktop, notepad


class ReferenceOnlyTextTests(unittest.TestCase):
    def test_a_bare_reference_is_asked_about_never_typed(self):
        for text, app in (("that", "Notepad"), ("This.", None), ("what I said", "Notepad"), ("the above", None)):
            with self.subTest(text=text):
                desktop, notepad = notepad_desktop()
                engine, _, _ = make_engine([call("type_text", text=text, **({"app": app} if app else {}))],
                                           desktop=desktop)
                result = engine.respond("Write that into my open Notepad window.")
                self.assertEqual(result.outcome, "clarify")
                self.assertTrue(result.text.startswith("What should I write"))
                self.assertEqual(desktop.typed, [])
                self.assertFalse(engine.awaiting_app)  # Naming an app next must not type the word.

    def test_that_after_a_composed_reply_types_the_reply_after_its_read_back(self):
        replies = {
            "poem": ("write me a short poem about rain",
                     "Here's a short poem about rain:\nSoft rain on the window,\ngrey skies hum along,\nthe garden "
                     "drinks slowly.\nWould you like me to type it somewhere?",
                     "Soft rain on the window,\ngrey skies hum along,\nthe garden drinks slowly."),
            "list": ("make me a shopping list", "Shopping list:\n- milk\n- eggs\n- bread", "- milk\n- eggs\n- bread"),
        }
        for kind, (asked, reply, body) in replies.items():
            with self.subTest(kind=kind):
                desktop, notepad = notepad_desktop()
                engine, _, _ = make_engine([call("type_text", text="that", app="Notepad")], "Typed it.",
                                           desktop=desktop)
                engine.conversation.commit(asked, reply)
                result = engine.respond("write that into Notepad")
                self.assertEqual(result.outcome, "confirm")  # The composed-text read-back rule asks first.
                self.assertIn(body.splitlines()[0], result.text + (result.detail or ""))
                self.assertEqual(desktop.typed, [])
                engine.respond("yes")
                self.assertEqual(desktop.text[notepad.handle], body)

    def test_that_after_a_conversational_or_action_reply_is_asked_about(self):
        for asked, reply, tool_turn in (("My name is Sam.", "Hello Sam. Notepad can be used for notes.", False),
                                        ("open notepad", "Opened Notepad.", True)):
            with self.subTest(reply=reply):
                desktop, _ = notepad_desktop()
                engine, _, _ = make_engine([call("type_text", text="that", app="Notepad")], desktop=desktop)
                if tool_turn:
                    engine.conversation.commit_tool_turn(
                        asked, {"role": "assistant", "content": "", "tool_calls": [
                            {"function": {"name": "launch_app", "arguments": {"app": "Notepad"}}}]},
                        [{"role": "tool", "tool_name": "launch_app", "content": '{"status": "ok"}'}], reply)
                else:
                    engine.conversation.commit(asked, reply)
                result = engine.respond("write that into Notepad")
                self.assertEqual((result.outcome, result.text), ("clarify", "What should I write into Notepad?"))
                self.assertEqual(desktop.typed, [])

    def test_the_host_resolves_write_that_without_the_model(self):
        poem = "Soft rain on the window,\ngrey skies hum along,\nthe garden drinks slowly."
        for request in ("put that in Notepad", "Write that into my open Notepad window.",
                        "paste the above into my already-open Notepad window please"):
            with self.subTest(request=request):
                desktop, notepad = notepad_desktop()
                engine, _, model = make_engine("Typed it.", desktop=desktop)
                engine.conversation.commit("write me a short poem about rain",
                                           "Here's a short poem about rain:\n" + poem)
                result = engine.respond(request)
                self.assertEqual(model.requests, [])  # The model never decides what "that" is.
                self.assertEqual(result.outcome, "confirm")
                self.assertIn("Soft rain on the window", result.text + (result.detail or ""))
                engine.respond("yes")
                self.assertEqual(desktop.text[notepad.handle], poem)

    def test_with_nothing_to_refer_to_the_host_asks_what_to_write(self):
        for request, history, question in (
                ("write that into Notepad", None, "What should I write into Notepad?"),
                ("Put that in there.", ("My name is Sam.", "Hello Sam. Notepad can be used for notes."),
                 "What should I write?")):
            with self.subTest(request=request):
                desktop, _ = notepad_desktop()
                engine, _, model = make_engine(desktop=desktop)
                if history:
                    engine.conversation.commit(*history)
                result = engine.respond(request)
                self.assertEqual((result.outcome, result.text), ("clarify", question))
                self.assertEqual((model.requests, desktop.typed), ([], []))

    def test_placeholders_are_asked_about_never_typed(self):
        from noria.tools.input import placeholder_only
        for text in ("something", "Something.", "some text", "anything", "whatever"):
            self.assertTrue(placeholder_only(text), text)
        for text in ("something nice about rain", "Something happened today."):
            self.assertFalse(placeholder_only(text), text)
        for request, text in (("Write something into my open Notepad window.", "something"),
                              ("type some text in notepad", "some text"), ("put anything in notepad", "Anything.")):
            with self.subTest(request=request):
                desktop, _ = notepad_desktop()
                engine, _, _ = make_engine([call("type_text", text=text, app="Notepad")], desktop=desktop)
                engine.conversation.commit("write me a poem", "Here's a poem:\nSoft rain on the window,\ngrey skies.")
                result = engine.respond(request)  # An earlier poem is not what "something" means either.
                self.assertEqual((result.outcome, result.text), ("clarify", "What should I write into Notepad?"))
                self.assertEqual(desktop.typed, [])

    def test_vague_payloads_are_never_typed_and_real_content_is(self):
        from noria.tools.input import referring_payload, vague_payload
        for text in ("that", "It.", "the answer", "the same thing again", "the above", "the result", "what you said",
                     "something", "some text", "my name", "the usual", "my address", "what I said"):
            self.assertTrue(vague_payload(text), text)
        for text in ("that is all", "Hello", "this is it", "the end", "my name is Sam", "Canberra",
                     "meeting at noon", "the answer is 42"):
            self.assertFalse(vague_payload(text), text)
        for text in ("that", "the answer", "the same thing again", "the above", "what you said"):
            self.assertTrue(referring_payload(text), text)
        for text in ("something", "my name", "the usual", "what I said", "my answer"):
            self.assertFalse(referring_payload(text), text)

    def test_type_the_answer_and_the_same_thing_again_resolve_or_ask(self):
        planets = "- Mercury\n- Venus\n- Earth"
        for request, reply, typed in (
                ("type the answer into Notepad", "Here are three planets:\n" + planets, planets),
                ("type the same thing again into Notepad", "Subject: Lunch\nHi team,\nNoon on Friday?",
                 "Subject: Lunch\nHi team,\nNoon on Friday?"),
                ("type the answer into Notepad", "The capital of Australia is Canberra.", None)):
            with self.subTest(request=request, reply=reply[:20]):
                desktop, notepad = notepad_desktop()
                engine, _, model = make_engine("Typed it.", desktop=desktop)
                engine.conversation.commit("a question", reply)
                result = engine.respond(request)
                if typed is None:  # A one-line answer is not composed text: ask.
                    self.assertEqual((result.outcome, result.text), ("clarify", "What should I write into Notepad?"))
                    self.assertEqual(desktop.typed, [])
                    continue
                self.assertEqual(model.requests, [])
                self.assertEqual(result.outcome, "confirm")
                engine.respond("yes")
                self.assertEqual(desktop.text[notepad.handle], typed)

    def test_write_my_name_is_asked_about_when_the_model_passes_the_words(self):
        desktop, _ = notepad_desktop()
        engine, _, _ = make_engine([call("type_text", text="my name", app="Notepad")], desktop=desktop)
        engine.conversation.commit("write me a poem", "Here's a poem:\nSoft rain,\ngrey skies.")
        result = engine.respond("write my name in Notepad")
        self.assertEqual((result.outcome, result.text), ("clarify", "What should I write into Notepad?"))
        self.assertEqual(desktop.typed, [])  # Never the poem either: "my name" does not refer to it.

    def test_quoted_words_are_literal_content_and_are_typed(self):
        for request, text in (('Type "something" into my open Notepad window.', "something"),
                              ('Type "that" into Notepad', "that"), ("type 'the answer' in notepad", "the answer"),
                              ("Write \u201cmy name\u201d into Notepad", "my name")):
            with self.subTest(request=request):
                desktop, notepad = notepad_desktop()
                engine, _, _ = make_engine([call("type_text", text=text, app="Notepad")], "Typed it.",
                                           desktop=desktop)
                engine.conversation.commit("write me a poem", "Here's a poem:\nSoft rain,\ngrey skies.")
                engine.respond(request)
                self.assertEqual(desktop.text[notepad.handle], text)  # The words, never the poem.

    def test_a_claim_that_the_text_is_in_an_app_needs_typing(self):
        from noria.agent.loop import unsupported_claim
        self.assertTrue(unsupported_claim("The text is now in Notepad.", set()))
        self.assertFalse(unsupported_claim("The text is now in Notepad.", {"type_text"}))

    def test_real_words_containing_those_words_are_typed(self):
        desktop, notepad = notepad_desktop()
        engine, _, _ = make_engine([call("type_text", text="that is all", app="Notepad")], "Typed it.",
                                   desktop=desktop)
        engine.respond("write that is all into notepad")
        self.assertEqual(desktop.text[notepad.handle], "that is all")


class TypingVerificationTests(unittest.TestCase):
    """A write that cannot be verified is never claimed as done, and never repeated."""

    def test_garbled_text_fails_and_a_success_claim_is_not_spoken(self):
        desktop, notepad = garbling_desktop()
        engine, _, model = make_engine([call("type_text", text="Hello There", app="Notepad")],
                                       "I typed Hello There into Notepad.", "I typed it into Notepad.",
                                       desktop=desktop)
        result = engine.respond("type Hello There into notepad")
        self.assertEqual([(op.tool, op.status) for op in result.task.operations], [("type_text", "failed")])
        self.assertIn("did not arrive correctly", result.task.operations[0].message)
        self.assertNotIn("I typed", result.text)
        self.assertEqual(len(desktop.typed), 1)

    def test_garbled_text_is_not_typed_again_and_never_reported_as_done(self):
        desktop, notepad = garbling_desktop()
        engine, _, model = make_engine([call("type_text", text="Hello There", app="Notepad")],
                                       [call("type_text", text="Hello There", app="Notepad")], "Done.",
                                       desktop=desktop)
        result = engine.respond("type Hello There into notepad")
        self.assertEqual(len(desktop.typed), 1)  # The retry was skipped: the text went in once.
        self.assertEqual([op.status for op in result.task.operations], ["failed", "duplicate"])
        self.assertEqual(result.text, "The text did not arrive correctly in Notepad; please check it.")

    def test_partly_typed_text_is_not_typed_again(self):
        desktop, notepad = garbling_desktop(typed=3)
        engine, _, _ = make_engine([call("type_text", text="Hello There", app="Notepad")],
                                   [call("type_text", text="Hello There", app="Notepad")], "",
                                   desktop=desktop)
        result = engine.respond("type Hello There into notepad")
        self.assertEqual(desktop.text[notepad.handle], "Hel")
        self.assertEqual([op.status for op in result.task.operations], ["failed", "duplicate"])
        self.assertIn("Only 3 of 11 characters were typed", result.text)
        self.assertNotIn("Done", result.text)

    def test_a_write_that_typed_nothing_may_be_retried(self):
        desktop, notepad = notepad_desktop()
        real, attempts = desktop.type_text, []

        def type_text(handle, text):
            attempts.append(text)
            return 0 if len(attempts) == 1 else real(handle, text)
        desktop.type_text = type_text
        engine, _, _ = make_engine([call("type_text", text="Hello There", app="Notepad")],
                                   [call("type_text", text="Hello There", app="Notepad")], "Typed it.",
                                   desktop=desktop)
        result = engine.respond("type Hello There into notepad")
        self.assertEqual([op.status for op in result.task.operations], ["failed", "ok"])
        self.assertEqual(desktop.text[notepad.handle], "Hello There")


if __name__ == "__main__":
    unittest.main()
