"""Context stays bounded, ordered, transactional, and entirely in memory."""

import unittest

from noria.brain.conversation import Conversation


class ConversationTests(unittest.TestCase):
    def test_new_conversation_has_no_history(self):
        self.assertEqual(Conversation().history, [])

    def test_complete_turns_preserve_roles_and_order(self):
        conversation = Conversation(system_prompt="System")
        conversation.commit(" My name is Alex. ", "Hello Alex.")
        conversation.commit("What is my name?", "Alex.")
        self.assertEqual([(item["role"], item["content"]) for item in conversation.history], [
            ("user", "My name is Alex."), ("assistant", "Hello Alex."),
            ("user", "What is my name?"), ("assistant", "Alex."),
        ])

    def test_oldest_whole_pairs_are_removed_at_turn_limit(self):
        conversation = Conversation(max_turns=2, system_prompt="S")
        for number in range(3):
            conversation.commit(f"user {number}", f"answer {number}")
        self.assertEqual([item["content"] for item in conversation.history], [
            "user 1", "answer 1", "user 2", "answer 2",
        ])

    def test_character_budget_counts_system_and_complete_pairs(self):
        conversation = Conversation(max_chars=17, system_prompt="System")
        conversation.commit("one", "ONE")
        conversation.commit("two", "TWO")
        self.assertEqual(conversation.history, [
            {"role": "user", "content": "two"}, {"role": "assistant", "content": "TWO"},
        ])

    def test_history_is_an_independent_copy(self):
        conversation = Conversation(system_prompt="S")
        conversation.commit("hello", "hi")
        history = conversation.history
        history[1]["content"] = "modified"
        history.clear()
        self.assertEqual(conversation.history, [
            {"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"},
        ])

    def test_clear_forgets_turns(self):
        conversation = Conversation(system_prompt="Keep this system prompt")
        conversation.commit("private question", "private answer")
        conversation.clear()
        self.assertEqual(conversation.history, [])
        conversation.commit("new", "turn")
        self.assertEqual(len(conversation.history), 2)

    def test_oversized_completed_pair_is_omitted_without_truncating_prior_history(self):
        conversation = Conversation(max_chars=20, system_prompt="S")
        conversation.commit("old", "answer")
        before = conversation.history
        conversation.commit("new", "x" * 20)
        self.assertEqual(conversation.history, before)

    def test_invalid_limits_and_system_prompts_are_rejected(self):
        for field in ("max_turns", "max_chars"):
            for value in (0, -1, 1.5, True, "8"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    Conversation(**{field: value})
        for prompt in ("", " \n", None):
            with self.subTest(prompt=prompt), self.assertRaises(ValueError):
                Conversation(system_prompt=prompt)
        with self.assertRaisesRegex(ValueError, "system prompt"):
            Conversation(max_chars=3, system_prompt="longer")

    def test_invalid_user_or_assistant_turns_never_change_history(self):
        conversation = Conversation(max_chars=20, system_prompt="S")
        for text in ("", " \n", None, "x" * 20):
            with self.subTest(text=text), self.assertRaises(ValueError):
                conversation.commit(text, "answer")
        for answer in ("", " \n", None):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                conversation.commit("hello", answer)
        self.assertEqual(conversation.history, [])


if __name__ == "__main__":
    unittest.main()
