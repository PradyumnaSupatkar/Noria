"""Action results and their model requests stay paired in bounded RAM history."""

import json
import unittest
from unittest.mock import patch

from noria.brain.conversation import Conversation
from noria.brain.ollama import ChatEvent, GenerationSettings, OllamaClient


def assistant(app="notepad", name="open_application"):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": name, "arguments": {"app_id": app}}},
    ]}


def result(app="notepad", status="launch_started", name="open_application"):
    return {"role": "tool", "tool_name": name, "content": json.dumps({
        "app_id": app, "status": status, "readiness_confirmed": False,
    })}


def results(conversation):
    return [json.loads(message["content"]) for message in conversation.history if message["role"] == "tool"]


def turns(conversation):
    return sum(message["role"] == "user" for message in conversation.history)


class ToolHistoryTests(unittest.TestCase):
    def test_success_result_enters_model_history_before_final_generation(self):
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        history = conversation.history
        self.assertEqual([item["role"] for item in history], ["user", "assistant", "tool"])
        self.assertEqual(history[-2]["tool_calls"][0]["function"]["arguments"], {"app_id": "notepad"})
        self.assertEqual(json.loads(history[-1]["content"])["status"], "launch_started")
        self.assertEqual(turns(conversation), 1)

    def test_optional_final_answer_completes_the_same_user_turn(self):
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        self.assertTrue(conversation.complete_last_turn("The launcher started Notepad; window readiness is unverified."))
        self.assertEqual(turns(conversation), 1)
        history = conversation.history
        self.assertEqual([item["role"] for item in history], ["user", "assistant", "tool", "assistant"])
        self.assertIn("Notepad", history[-1]["content"])

    def test_tool_history_is_accepted_by_the_actual_client_validation(self):
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        messages = [{"role": "system", "content": "S"}, *conversation.history]
        client = OllamaClient()
        with patch.object(client, "_stream", return_value=iter([ChatEvent("Started Notepad.", done=True)])) as stream:
            events = list(client.stream_chat(messages, model="qwen3:4b-instruct-2507-q4_K_M",
                                             settings=GenerationSettings(), tools=[]))
        self.assertTrue(events[-1].done)
        payload = stream.call_args.args[0]
        self.assertEqual(payload["messages"], messages)
        self.assertEqual(payload["tools"], [])

    def test_failed_launch_is_also_visible_as_a_failure(self):
        conversation = Conversation()
        conversation.commit_tool_turn("Open Chrome.", assistant("chrome"), [result("chrome", "launch_failed")])
        self.assertEqual(results(conversation)[0]["status"], "launch_failed")
        self.assertFalse(results(conversation)[0]["readiness_confirmed"])

    def test_interrupted_or_failed_final_generation_cannot_erase_actual_result(self):
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        # No final-answer commit represents cancellation, disconnect, or timeout.
        self.assertEqual(conversation.history[-1]["role"], "tool")
        self.assertEqual(results(conversation)[0]["status"], "launch_started")

    def test_mutating_request_or_caller_inputs_cannot_change_arguments_or_results(self):
        proposed, executed = assistant(), [result()]
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", proposed, executed)
        proposed["tool_calls"][0]["function"]["arguments"]["app_id"] = "chrome"
        executed[0]["content"] = "{}"
        history = conversation.history
        history[1]["tool_calls"].clear()
        history[2]["content"] = "{}"
        self.assertEqual(conversation.history[1]["tool_calls"][0]["function"]["arguments"], {"app_id": "notepad"})
        self.assertEqual(results(conversation)[0]["status"], "launch_started")

    def test_turn_limit_removes_the_entire_tool_bundle(self):
        conversation = Conversation(max_turns=1)
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()], "Started Notepad.")
        conversation.commit("What is Python?", "A programming language.")
        self.assertEqual([item["role"] for item in conversation.history], ["user", "assistant"])
        self.assertEqual(results(conversation), [])

    def test_final_answer_prunes_older_turn_without_breaking_its_own_tool_pair(self):
        conversation = Conversation(max_chars=300, system_prompt="S")
        conversation.commit("old " * 10, "prior " * 8)
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        self.assertTrue(conversation.complete_last_turn("Final " * 10))
        self.assertEqual(turns(conversation), 1)
        self.assertEqual([item["role"] for item in conversation.history], ["user", "assistant", "tool", "assistant"])

    def test_reservation_rejects_tool_turn_too_large_for_budget_before_execution(self):
        conversation = Conversation(max_chars=100, system_prompt="S")
        conversation.commit("old", "answer")
        before = conversation.history
        with self.assertRaisesRegex(ValueError, "complete tool turn"):
            conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        self.assertEqual(conversation.history, before)

    def test_oversized_final_answer_is_omitted_without_losing_result(self):
        conversation = Conversation(max_chars=300, system_prompt="S")
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        before = conversation.history
        self.assertFalse(conversation.complete_last_turn("x" * 1000))
        self.assertEqual(conversation.history, before)

    def test_final_answer_without_pending_tool_result_is_rejected(self):
        conversation = Conversation()
        with self.assertRaises(ValueError):
            conversation.complete_last_turn("Answer")
        conversation.commit("Hi", "Hello")
        with self.assertRaises(ValueError):
            conversation.complete_last_turn("Answer")

    def test_mismatched_or_missing_tool_results_cannot_be_committed(self):
        malformed = (
            (assistant(), []),
            (assistant(), [result(), result()]),
            (assistant(), [result(name="unknown_tool")]),
            ({"role": "assistant", "content": "", "tool_calls": []}, [result()]),
            ({"role": "assistant", "content": "", "thinking": "private", "tool_calls": assistant()["tool_calls"]}, [result()]),
        )
        for proposal, results in malformed:
            with self.subTest(proposal=proposal, results=results):
                conversation = Conversation()
                with self.assertRaises(ValueError):
                    conversation.commit_tool_turn("Open Notepad.", proposal, results)
                self.assertEqual(conversation.history, [])

    def test_tool_result_content_requires_strict_json_object(self):
        for content in ("invalid", "[]", "null", '{"status":"ok","status":"failed"}', '{"value":NaN}'):
            with self.subTest(content=content):
                invalid = {**result(), "content": content}
                with self.assertRaises(ValueError):
                    Conversation().commit_tool_turn("Open Notepad.", assistant(), [invalid])

    def test_tool_call_identifiers_and_argument_shapes_are_protocol_validated(self):
        for modify in (
            lambda call: call.update(id=None),
            lambda call: call.update(index=True),
            lambda call: call["function"].update(index=-1),
            lambda call: call["function"].update(arguments="not an object"),
            lambda call: call["function"].update(arguments={"app_id": float("nan")}),
        ):
            proposed = assistant()
            modify(proposed["tool_calls"][0])
            with self.subTest(proposed=proposed), self.assertRaises(ValueError):
                Conversation().commit_tool_turn("Open Notepad.", proposed, [result()])

    def test_optional_native_call_identifier_matches_result(self):
        proposal = assistant()
        proposal["tool_calls"][0].update(id="call-one", type="function")
        executed = {**result(), "tool_call_id": "call-one"}
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", proposal, [executed])
        self.assertEqual(conversation.history[-1]["tool_call_id"], "call-one")
        executed["tool_call_id"] = "different-call"
        with self.assertRaises(ValueError):
            Conversation().commit_tool_turn("Open Notepad.", proposal, [executed])

    def test_clear_forgets_tool_records(self):
        conversation = Conversation()
        conversation.commit_tool_turn("Open Notepad.", assistant(), [result()])
        conversation.clear()
        self.assertEqual(conversation.history, [])
        self.assertEqual(results(conversation), [])


if __name__ == "__main__":
    unittest.main()
