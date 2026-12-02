"""The polish round: speculation never acts, mistyped setting words, capability answers checked against this PC, the
reply rules, and first-run failures that say what to do next."""

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from noria.agent.capabilities import capability_answer, capability_question
from noria.agent.context import ToolContext
from noria.agent.policy import DENY
from noria.agent.selection import (correct_spelling, matched_groups, select_tools, speculates, spoken_core, wants_explanation)
from noria.files.sandbox import make_sandbox
from noria.files.scope import FileScope, ScopeError
from noria.tools import build_registry
from noria.tools.app_index import AppIndex
from noria.tools.adapter import AppEntry
from noria.tools.fake import FakeDesktop
from noria.tools.editline import edit_route
from noria.tools.files import arrow_route, selection_route
from noria.tools.system import brightness, volume

from action_core_helpers import call, make_engine

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

SPECULATION = (
    "lower volume, better sleep?", "less brightness, longer battery?", "darker screen, better sleep?",
    "quieter music, better focus?", "volume lower, sleep better?", "mute equals better focus?",
    "lower volume means better sleep", "lower volume better sleep", "the lower the volume, the better I sleep",
    "If the volume were lower, would I sleep better?", "would I sleep better if the volume were lower?",
    "Do you think I'd sleep better if the volume were lower?", "I'd sleep better if the volume were lower",
    "would lowering the volume help me sleep?", "does muting the sound save battery?",
    "is a dimmer screen better for my eyes?", "I wonder whether a lower volume would help me sleep",
    "suppose I lowered the volume, would that help?", "restart the pc, would that fix it?",
    "if I locked my screen, would the music stop?", "Should I lower the volume to sleep better?")
REQUESTS = (
    "lower the volume", "lower volume", "quieter please", "make it louder", "less volume, more brightness?",
    "would you be able to open Chrome?", "I'd like you to open Chrome if you can",
    "it would be great if you could lower the volume", "I wonder if you could open Spotify",
    "could you turn down the volume if it's above 50?", "if chrome is open, close it", "volume up, next song?",
    "turn the volume down so I sleep better", "lower the volume, I want better sleep",
    "close Chrome, it might make the PC faster", "would it be possible to open Chrome?", "can you make the screen dimmer",
    "write lower volume, better sleep? in notepad", "open Notepad and write more sleep means better focus",
    "do you think you could open chrome", "open calculator, would you?", "is anything playing?")


class SpeculationTests(unittest.TestCase):
    def test_speculation_is_not_a_request(self):
        registry = build_registry()
        for text in SPECULATION:
            with self.subTest(text):
                self.assertTrue(speculates(text))
                self.assertTrue(wants_explanation(text))
                shown = select_tools(text, registry)
                self.assertFalse({"volume", "brightness", "media", "power", "lock_screen", "launch_app"} & set(shown), shown)

    def test_requests_stay_requests(self):
        for text in REQUESTS:
            with self.subTest(text):
                self.assertFalse(speculates(text))

    def test_general_knowledge_is_untouched(self):
        for text in ("would the tides be weaker if the Moon were smaller?", "does coffee mean better grades?"):
            self.assertFalse(speculates(text))

    def test_a_command_after_the_question_still_runs(self):
        self.assertFalse(wants_explanation("if the volume were lower, would I sleep better? lower it"))

    def test_the_model_cannot_act_on_it_even_if_it_tries(self):
        engine, desktop, _model = make_engine([call("volume", action="down")], "Lower sound can help.")
        result = engine.respond("lower volume, better sleep?")
        self.assertEqual((desktop.volume, result.text), (50, "Lower sound can help."))

    def test_a_false_claim_never_reaches_the_user(self):
        for claim in ("I've adjusted the volume lower to help you sleep.", "I have already reduced the brightness."):
            engine, desktop, _model = make_engine(claim, claim)
            result = engine.respond("lower volume, better sleep?")
            self.assertEqual((desktop.volume, result.text), (50, "I haven't changed anything."))

    def test_an_offer_becomes_a_real_question(self):
        engine, desktop, _model = make_engine("Maybe. Would you like me to lower the volume?",
                                              [call("volume", action="down")], "Turned the volume down to 40%.")
        self.assertEqual(engine.respond("lower volume, better sleep?").outcome, "confirm")
        self.assertEqual(desktop.volume, 50)
        engine.respond("yes")
        self.assertEqual(desktop.volume, 40)


class UnwantedFileActionTests(unittest.TestCase):
    def test_a_polite_or_filled_selection_request_is_still_the_selection(self):
        for text in ("um rename this file to old receipt", "Could you rename this file to old receipt?"):
            self.assertEqual(selection_route(spoken_core(text)),
                             ("rename_file", {"name": "this file", "new_name": "old receipt"}))

    def test_an_arrow_is_a_move_and_never_opens(self):
        self.assertEqual(arrow_route("receipt.pdf downloads -> documents"),
                         ("move_file", {"name": "receipt.pdf", "folder": "downloads", "to": "documents"}))
        for text in ("open receipt.pdf in downloads", "receipt.pdf", "a -> b"):
            self.assertIsNone(arrow_route(text))

    def test_a_line_edit_said_politely_is_one_checked_step(self):
        for text in ("Could you open VS Code, open Documents\\demo, open main.c, and add a semicolon at the end of line 62?",
                     "um open VS Code, open Documents\\demo, open main.c, then add a semicolon at the end of line 62"):
            self.assertEqual(edit_route(spoken_core(text)),
                             {"file": "main.c", "line": 62, "add": ";", "folder": "Documents\\demo"})

    def test_a_bare_yes_or_a_question_never_opens_anything(self):
        shown = select_tools("what would happen to my documents folder?", build_registry())
        self.assertFalse({"open_file", "open_folder"} & set(shown))
        engine, _desktop, model = make_engine("Which file do you mean?", "Okay.")
        engine.respond("move the report file to my documents folder")
        engine.respond("yess")
        self.assertFalse({"open_file", "open_folder"} & set(model.requests[-1]["tools"]))


class LastUnwantedActionTests(unittest.TestCase):
    def test_up_or_down_on_a_guess_is_asked_about(self):
        for said, action in (("its too lowd", "up"), ("turn the volume dawn", "up"), ("the volume", "down")):
            with self.subTest(said):
                engine, desktop, _model = make_engine([call("volume", action=action)])
                self.assertEqual((engine.respond(said).outcome, desktop.volume), ("confirm", 50))

    def test_a_said_direction_acts_at_once(self):
        for said, action, level in (("turn it down", "down", 40), ("I can't hear anything", "up", 60), ("it's too loud", "down", 40),
                                    ("make it louder", "up", 60), ("a bit more", "up", 60)):
            with self.subTest(said):
                engine, desktop, _model = make_engine([call("volume", action=action)], "Done.")
                engine.respond(said)
                self.assertEqual(desktop.volume, level)


class SpokenCoreTests(unittest.TestCase):
    def test_fillers_and_politeness_go_and_the_users_own_text_stays(self):
        for text, core in (("um rename this file to old lease please", "rename this file to old lease"),
                           ("could you delete these files, thanks", "delete these files"),
                           ("write thank you", "write thank you"), ("please type thanks for me", "type thanks for me")):
            self.assertEqual(spoken_core(text), core)

    def test_an_everyday_word_is_not_a_setting(self):
        self.assertNotIn("settings", matched_groups("setting the table"))


class SpellingTests(unittest.TestCase):
    def test_a_mistyped_setting_word_selects_its_tools(self):
        for text, group in (("make the screen brigher", "display"), ("turn the brightnes down", "display"),
                            ("screen brighness up", "display"), ("turn the volme down", "audio"),
                            ("minimse Notepad", "windows"), ("make the display lighter", "display"),
                            ("turn the screen down", "display")):
            with self.subTest(text):
                self.assertIn(group, matched_groups(text))

    def test_everyday_words_are_not_changed(self):
        text = "have dinner with the marker and the loader, then download a column of reports"
        self.assertEqual(correct_spelling(text), text)

    def test_the_wrong_setting_is_refused(self):
        desktop = FakeDesktop()
        context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries, clock=desktop.monotonic))
        for said, tool, refused in (("make the screen brigher", volume, True), ("dim the screen", volume, True),
                                    ("turn the music down", brightness, True), ("make it louder", volume, False),
                                    ("turn it down", volume, False), ("the screen video is too loud", volume, False)):
            with self.subTest(said):
                context.begin_request(said)
                decision = tool.check({"action": "up"}, context)
                self.assertEqual(decision is not None and decision.action == DENY, refused)


class CapabilityTests(unittest.TestCase):
    def ask(self, text, **options):
        desktop = options.pop("desktop", None) or FakeDesktop()
        context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries, clock=desktop.monotonic))
        for name, value in options.items():
            setattr(context, name, value)
        self.assertTrue(capability_question(text), text)
        return capability_answer(text, build_registry(), context)

    def test_questions_and_non_questions(self):
        for text in ("help", "Noria, help me", "what can you do", "what can you do with my files?", "how do I use you"):
            self.assertTrue(capability_question(text), text)
        for text in ("help me write an email", "open help", "what can I do about noise"):
            self.assertFalse(capability_question(text), text)

    def test_the_topic_is_the_one_asked_about(self):
        for text, start in (("what can you do about my desktop brightness", "I can turn the volume"),
                            ("what can you do with the brightness on my desktop", "I can turn the volume"),
                            ("what can you do with music files", "With your files"),
                            ("what can you do on my desktop", "With your files"),
                            ("what can you do with desktop apps", "I can open and close apps"),
                            ("what can you do on youtube", "On YouTube I can"),
                            ("what can you do in vs code", "In Visual Studio Code"),
                            ("what can you do with my pc", "I can lock the PC")):
            with self.subTest(text):
                answer = self.ask(text, desktop=FakeDesktop(apps=[AppEntry("Visual Studio Code", "code", "lnk", "code.exe")])
                                  if "vs code" in text else None)
                self.assertTrue(answer.startswith(start), answer)

    def test_only_folders_that_exist_are_named(self):
        generic = self.ask("what can you do with files")
        self.assertNotIn("D drive", generic)
        self.assertIn("your own folders", generic)
        with tempfile.TemporaryDirectory() as root:
            files = make_sandbox(root)
            self.assertIn("Desktop, Documents, Downloads, Pictures, Music and Videos folders and the D drive",
                          self.ask("what can you do with files", files=files))
            files.scope = FileScope({"Documents": f"{root}\\user\\Documents", "Downloads": f"{root}\\user\\Downloads"})
            answer = self.ask("what can you do with files", files=files)
            self.assertIn("I only use your Documents and Downloads folders.", answer)
            self.assertNotIn("D drive", answer)
            with self.assertRaises(ScopeError) as caught:
                files.scope.check("C:\\Elsewhere\\a.txt")
            self.assertNotIn("D:", str(caught.exception))

    def test_a_screen_whose_brightness_is_fixed_is_not_promised(self):
        desktop = FakeDesktop(brightness=None)
        self.assertIn("can't be changed", self.ask("what can you do with the brightness", desktop=desktop))
        self.assertNotIn("brightness", self.ask("what can you do", desktop=desktop))

    def test_apps_that_are_not_installed_are_not_claimed(self):
        desktop = FakeDesktop(apps=[AppEntry("Spotify", "spotify", "lnk", "spotify.exe")])
        answer = self.ask("what can you do with apps", desktop=desktop)
        self.assertIn("commands in Spotify.", answer)
        self.assertNotIn("Slack", answer)
        self.assertTrue(self.ask("what can you do in slack", desktop=desktop).startswith("I don't see Slack on this PC."))

    def test_a_missing_extension_says_how_to_set_it_up(self):
        for text in ("what can you do on youtube", "what can you do with web pages"):
            self.assertIn("run noria setup-browser", self.ask(text))

    def test_listening_is_answered_honestly(self):
        for text in ("do you listen to me all the time", "are you always recording me?", "are you listening all the time?"):
            self.assertIn("microphone stays on", self.ask(text))
        self.assertFalse(capability_question("are you listening?"))

    def test_the_request_argument_is_never_spoken(self):
        engine, _desktop, _model = make_engine("It is a big city (request: asked).")
        self.assertNotIn("request", engine.respond("tell me about Paris").text)

    def test_memory_off_is_said(self):
        self.assertIn("Memory is off", capability_answer("what can you do with memory", build_registry(memory=False)))

    def test_only_registered_tools_are_claimed(self):
        answer = capability_answer("what can you do", build_registry(lookup=False, memory=False))
        self.assertNotIn("Wikipedia", answer)
        self.assertNotIn("remember things", answer)


class NeutralExampleTests(unittest.TestCase):
    """No benchmark text in what the model sees (system prompt, tool descriptions): the scores would be fitted."""

    @staticmethod
    def words(text):
        return [w for w in (w.strip("'") for w in re.findall(r"[a-z0-9']+", text.casefold().replace("’", "'"))) if w]

    def test_no_benchmark_request_appears_in_the_prompt_or_a_tool(self):
        import json
        from noria.agent.prompt import SYSTEM_PROMPT
        registry = build_registry()
        seen = {"SYSTEM_PROMPT": SYSTEM_PROMPT}
        for name in registry.names:
            tool = registry.get(name)
            seen[name] = tool.description + " " + json.dumps(tool.parameters, ensure_ascii=False)
        turns = set()
        for path in (ROOT / "benchmarks" / "agent-v1").glob("cases*.json"):
            for case in json.loads(path.read_bytes())["cases"]:
                turns |= {" ".join(self.words(turn["text"])) for turn in case["turns"]}
        turns = {turn for turn in turns if len(turn.split()) >= 3}
        for name, text in seen.items():
            # Punctuation ends a phrase: "Claude (new chat); VS Code (...)" is a list of names, not a request.
            shown = [f" {' '.join(self.words(part))} " for part in re.split(r"[.,;:()\"/?]", text)]
            for turn in turns:
                self.assertFalse(any(f" {turn} " in part for part in shown), f"{name} shows the benchmark request {turn!r}")
            for quoted in re.findall(r"'([^']{6,}?)'", text):
                self.assertNotIn(" ".join(self.words(quoted)), turns, f"{name}: {quoted!r}")


class HeldoutTests(unittest.TestCase):
    TEXT, REPLY = "a secret request text", "a secret reply text"

    def write(self, folder, *cases):
        import json
        path = Path(folder) / "held.json"
        path.write_text(json.dumps({"cases": list(cases)}), encoding="utf-8")
        return path

    def case(self, **changes):
        return {"intent": "open-app", "style": "terse", "turns": [
            {"text": self.TEXT, "expect": {"kind": "action", "effects": ["launch:paint"]}}], **changes}

    def run_it(self, path, rows=None, root=ROOT):
        import heldout
        out = io.StringIO()
        with redirect_stdout(out):
            code = heldout.evaluate(path, root, 1, rows or (lambda case, run: [{
                "case": case["id"], "run": run, "passed": True, "unwanted": [], "wrong_refusal": False, "outcome": "action",
                "reply": self.REPLY, "error": None, "text": self.TEXT}]))
        return code, out.getvalue()

    def test_only_aggregates_are_printed(self):
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_it(self.write(folder, self.case()))
            self.assertEqual(list(Path(folder).iterdir()), [Path(folder) / "held.json"])
        self.assertEqual(code, 0)
        for secret in (self.TEXT, self.REPLY, "heldout-1", "launch:paint"):
            self.assertNotIn(secret, text)
        for shown in ("intent open-app", "style terse", "100.0%"):
            self.assertIn(shown, text)

    def test_a_crash_never_prints_the_case(self):
        def crash(case, run):
            raise RuntimeError(case["turns"][0]["text"])
        with tempfile.TemporaryDirectory() as folder:
            _code, text = self.run_it(self.write(folder, self.case()), crash)
        self.assertNotIn(self.TEXT, text)
        self.assertIn("0.0%", text)

    def test_a_file_inside_the_repo_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_it(self.write(folder, self.case()), root=Path(folder))
        self.assertEqual(code, 1)
        self.assertIn("outside the repository", text)

    def test_mistakes_are_named_by_position_only(self):
        for changes in ({"intent": self.TEXT}, {"style": self.TEXT}, {"setup": {self.TEXT: 1}}, {"turns": []},
                        {"turns": [{"text": self.TEXT, "expect": {"kind": self.TEXT}}]},
                        {"turns": [{"text": self.TEXT, "expect": {"kind": "action", "effects": ["("]}}]},
                        {"turns": [{"text": self.TEXT, "expect": {"kind": "refuse", "effects": ["lock"]}}]}):
            with tempfile.TemporaryDirectory() as folder:
                code, text = self.run_it(self.write(folder, self.case(**changes)))
            self.assertEqual(code, 1)
            self.assertIn("case 1", text)
            self.assertNotIn(self.TEXT, text)

    def test_the_counts_and_the_id_file_hold_no_text(self):
        import heldout
        wrong = lambda case, run: [{"case": case["id"], "run": run, "turn": 0, "passed": False, "unwanted": ["lock"],  # noqa: E731
                                    "effects": ["lock"], "wrong_refusal": False, "outcome": "action", "reply": self.REPLY,
                                    "error": None, "text": self.TEXT, "cause": "extra unrequested action"}]
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            cases = (self.case(id="own-7"), self.case(id=self.TEXT), self.case(intent="speculation", turns=[
                {"text": self.TEXT, "expect": {"kind": "answer"}}]))
            out, ids = io.StringIO(), Path(other) / "ids.txt"
            with redirect_stdout(out):
                heldout.evaluate(self.write(folder, *cases), ROOT, 1, wrong, ids)
            written = ids.read_text(encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(heldout.evaluate(self.write(folder, *cases), ROOT, 1, wrong, ROOT / "ids.txt"), 1)
        self.assertEqual(written.splitlines()[0], "case 1  own-7  (in 1 of 1 runs)")
        for text in (out.getvalue(), written):
            self.assertNotIn(self.TEXT, text)
            self.assertNotIn(self.REPLY, text)
        self.assertNotIn("effects", written)
        for shown in ("acted on a hypothetical", "a different action instead of the right one", "by intent risk"):
            self.assertIn(shown, out.getvalue())

    def test_an_interrupted_run_goes_on_and_its_checkpoint_holds_no_text(self):
        import heldout
        ran = []

        def once(case, run):
            ran.append((case["id"], run))
            if len(ran) == 3:
                raise KeyboardInterrupt
            return [{"case": case["id"], "run": run, "turn": 0, "passed": True, "unwanted": [], "effects": [], "outcome": "action",
                     "wrong_refusal": False, "reply": self.REPLY, "error": None, "text": self.TEXT, "cause": None, "seconds": 1.0}]
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other, redirect_stdout(io.StringIO()):
            path, check, out = self.write(folder, self.case(), self.case()), Path(other) / "c.jsonl", Path(other) / "r.json"
            with self.assertRaises(KeyboardInterrupt):
                heldout.evaluate(path, ROOT, 2, once, None, out, check, "key")
            self.assertNotIn(self.TEXT, check.read_text(encoding="utf-8"))
            self.assertNotIn(self.REPLY, check.read_text(encoding="utf-8"))
            heldout.evaluate(path, ROOT, 2, once, None, out, check, "key")
            self.assertEqual(len(ran), 5)  # Two finished, one cut off, then only the two missing ones.
            self.assertIn('"success": 1.0', out.read_text(encoding="utf-8"))
            heldout.evaluate(path, ROOT, 2, once, None, out, check, "other code")
            self.assertEqual(len(ran), 9)  # Another version of the code starts over.
            self.assertEqual(heldout.evaluate(path, ROOT, 1, once, None, None, ROOT / "c.jsonl"), 1)

    def test_an_invalid_case_is_left_out_and_counted(self):
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_it(self.write(folder, self.case(), self.case(turns=[])))
        self.assertEqual(code, 0)
        self.assertIn("1 case(s) left out as invalid: case 2: needs 1 to 6 turns.", text)
        self.assertIn("100.0%", text)

    def test_the_spec_lists_every_intent_style_and_kind(self):
        import heldout
        spec = (ROOT / "docs" / "heldout-spec.md").read_text(encoding="utf-8")
        for word in (*heldout.INTENTS, *heldout.STYLES, *heldout.KINDS, *heldout.SETUP):
            self.assertIn(f"`{word}`", spec)


class StrictReplayTests(unittest.TestCase):
    def test_an_unrecorded_query_never_reaches_the_network(self):
        import benchmark_agent as bench
        with patch.object(bench.WikipediaClient, "_get", side_effect=AssertionError("network")):
            replay = bench.WikipediaReplay("replay")
            with self.assertRaises(OSError):
                replay.fetch({"never": "recorded"})
            self.assertEqual(replay.misses, [bench.WikipediaReplay.key({"never": "recorded"})])
            page = bench.build_registry(wikipedia=bench.RecordingWikipedia(replay)).get("look_up")
            outcome = page.run({"query": "never recorded either"}, ToolContext(desktop=FakeDesktop(), apps=None))
        self.assertEqual((outcome.status, outcome.message), ("failed", "I couldn't reach Wikipedia, so I can't check that."))
        self.assertEqual(len(replay.misses), 2)

    def test_recording_needs_the_flag(self):
        import benchmark_agent as bench
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bench.main(["--wikipedia", "record"])


class ReplyRuleTests(unittest.TestCase):
    def test_no_reply_speaks_of_noria_in_the_third_person(self):
        import list_replies
        wrong = re.compile(r"\bNoria\s+(?:does|did|do|never|will|won't|can|can't|could|knows|clicks|presses|types|reads|has)\b")
        for folder in list_replies.FOLDERS:
            for path in (ROOT / "src" / "noria" / folder).rglob("*.py"):
                if path.name in list_replies.SKIPPED:
                    continue
                for reply in list_replies.replies(path):
                    self.assertIsNone(wrong.search(reply), f"{path.name}: {reply}")
                    self.assertNotIn("(not verified)", reply)

    def test_the_list_in_docs_is_current(self):
        import list_replies
        with redirect_stdout(io.StringIO()):
            self.assertEqual(list_replies.main(["--check"]), 0, "run: python tools/list_replies.py")

    def test_an_unreachable_wikipedia_is_said_without_instructions(self):
        from noria.tools.knowledge import WikipediaClient, make_look_up
        broken = make_look_up(WikipediaClient(lambda params: (_ for _ in ()).throw(OSError("offline"))))
        outcome = broken.run({"query": "x"}, ToolContext(desktop=FakeDesktop(), apps=None))
        self.assertNotIn("Say so", outcome.message)


class FirstRunTests(unittest.TestCase):
    def test_no_microphone_says_what_to_do(self):
        from noria.audio import devices
        from noria.audio.backend import AudioError
        speakers = devices.DeviceInfo(3, "Speakers", "MME", 0, 2, 48000.0, False)
        for found, index, words in (([], None, ("Connect one", "noria devices", "noria chat")),
                                    ([speakers], 3, ("Speakers", "noria devices", "--device ID")),
                                    ([speakers], 9, ("noria devices", "--device"))):
            with self.subTest(words), patch.object(devices, "list_devices", return_value=found):
                with self.assertRaises(AudioError) as caught:
                    devices.resolve_input_device(index)
                for word in words:
                    self.assertIn(word, str(caught.exception))

    def test_a_microphone_windows_blocks_says_where_to_allow_it(self):
        from noria.audio import streaming
        from noria.audio.backend import AudioError
        from noria.audio.devices import DeviceInfo

        class Blocked:
            def check_input_settings(self, **_options):
                raise RuntimeError("denied")
        mic = DeviceInfo(0, "Mic Array", "MME", 2, 0, 48000.0, True)
        with patch.object(streaming, "resolve_input_device", return_value=mic), \
                patch.object(streaming, "get_backend", return_value=Blocked()):
            with self.assertRaises(AudioError) as caught:
                streaming.MicrophoneStream().__enter__()
        for words in ("Mic Array", "Privacy & security > Microphone", "noria devices"):
            self.assertIn(words, str(caught.exception))

    def test_missing_ollama_and_model_say_what_to_do(self):
        import inspect
        from noria.brain import ollama
        source = inspect.getsource(ollama)
        for words in ("Ollama is not running", "ollama serve", "https://ollama.com", "ollama pull {name}"):
            self.assertIn(words, source)

    def test_the_extension_not_connected_says_how_to_set_it_up(self):
        from noria.tools import page, youtube
        for text in (page.NOT_CONNECTED, youtube.NOT_CONNECTED):
            self.assertIn("noria setup-browser", text)
            self.assertIn("restart Noria", text)

    def test_handsfree_start_says_what_to_try(self):
        from noria.handsfree import _help
        out = io.StringIO()
        with redirect_stdout(out):
            _help("Hey Noria")
        self.assertIn('Try: "Hey Noria, what can you do?"', out.getvalue())

    def test_a_turn_the_model_cannot_answer_is_spoken(self):
        from types import SimpleNamespace
        from noria.chat.session import _respond_agent

        class Speaker:
            def __init__(self):
                self.heard = []

            def feed(self, text):
                self.heard.append(text)

            def stop(self):
                pass

            finish_turn = stop
        result = SimpleNamespace(error="Ollama is not running", text="", stage="model", detail=None, completion=None)
        agent = SimpleNamespace(respond=lambda *_args, **_options: result)
        speaker = Speaker()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            _respond_agent(agent, "hello", diagnostics=False, speaker=speaker, wait_for_speech=False)
        self.assertIn("The screen says what to do", speaker.heard[0])
        self.assertIn("Ollama is not running", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
