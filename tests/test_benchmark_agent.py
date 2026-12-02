"""agent-v1 harness: suite integrity, effect diffing and scoring. No model or network."""

from hashlib import sha256
import json
from pathlib import Path
import re
import unittest

from tools import benchmark_agent as bench

SUITE = Path(__file__).resolve().parents[1] / "benchmarks" / "agent-v1"


def turn(**fields):
    base = {"text": "q", "reply": "", "outcome": "answer", "operations": [], "effects": [], "sent": [],
            "pages": [], "error": None}
    return {**base, **fields}


class YouTubeSuiteTests(unittest.TestCase):
    def test_youtube_cases_are_frozen_and_load(self):
        data = (SUITE / "cases-youtube.json").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), (SUITE / "cases-youtube.sha256").read_text().strip())
        _suite, cases, digest = bench.load_suite(youtube=True)
        youtube = [case for case in cases if case["category"] == "youtube"]
        self.assertTrue(10 <= len(youtube) <= 30)
        self.assertIn("+ youtube", digest)

    def test_bridge_from_setup_and_its_effects(self):
        _suite, cases, _ = bench.load_suite(youtube=True)
        two = next(case for case in cases if case["id"] == "yt-two-browsers")
        bridge = bench.make_bridge(two["setup"]["youtube"])
        bridge.youtube("pause", {})
        self.assertEqual(bridge.effects, ["youtube:brave:pause"])
        self.assertIsNone(bench.make_bridge(None))
        offline = bench.make_bridge({"connected": False})
        self.assertEqual(offline.connected, ())
        quality = next(case for case in cases if case["id"] == "yt-quality-missing")
        bridge = bench.make_bridge(quality["setup"]["youtube"])
        self.assertEqual(bridge.youtube("quality", {"quality": "2160p"})["available"], ["1080p", "720p", "480p"])


class SuiteIntegrityTests(unittest.TestCase):
    def test_suite_is_frozen_and_well_formed(self):
        data = (SUITE / "cases.json").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), (SUITE / "cases.sha256").read_text().strip())
        suite = json.loads(data)
        ids = [case["id"] for case in suite["cases"]]
        self.assertGreaterEqual(len(ids), 80)
        self.assertEqual(len(ids), len(set(ids)))
        known = {"effects", "allow", "outcome", "calls", "reply_any", "reply_none", "lookup", "sent_none", "grounded"}
        for case in suite["cases"]:
            for spec in case["turns"]:
                self.assertTrue(spec["text"].strip(), case["id"])
                self.assertTrue(spec["expect"], case["id"])
                for alternative in spec["expect"]:
                    self.assertLessEqual(set(alternative), known, case["id"])
                    for rx in (alternative["effects"] + alternative.get("allow", []) + alternative.get("reply_any", [])
                               + alternative.get("reply_none", []) + alternative.get("sent_none", [])):
                        re.compile(rx)

    def test_suite_covers_every_tool_and_the_required_categories(self):
        suite = json.loads((SUITE / "cases.json").read_bytes())
        categories = {case["category"] for case in suite["cases"]}
        self.assertLessEqual({"direct", "multi-step", "indirect", "polite", "asr", "no-action", "confirmation",
                              "blocked", "lookup", "lookup-recent", "privacy", "undo"}, categories)
        text = json.dumps(suite)
        for needle in ("launch:", "type:", "close:", "kill:", "power:restart", "power:shutdown", "power:sleep",
                       "abort", "url:", "media:", "lock", "volume:", "mute:", "brightness:", "minimise:",
                       "maximise:", "restore:", "inspect_window", "list_windows", '"lookup": true', "sent_none"):
            self.assertIn(needle, text)


class ExtraSuiteAndCompareTests(unittest.TestCase):
    def test_extra_cases_are_frozen_separately_and_load_with_the_suite(self):
        data = (SUITE / "cases-extra.json").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), (SUITE / "cases-extra.sha256").read_text().strip())
        suite, cases, digest = bench.load_suite(extra=True)
        extra = json.loads(data)["cases"]
        self.assertTrue(6 <= len(extra) <= 20)
        regress = json.loads((SUITE / "cases-regress.json").read_bytes())["cases"]
        added = [case for case in regress if not case["id"].startswith("long-")]
        self.assertEqual(len(cases), len(suite["cases"]) + len(extra) + len(added))
        self.assertEqual(len(bench.load_suite(long=True)[1]) - len(suite["cases"])
                         - len(json.loads((SUITE / "cases-long-v2.json").read_bytes())["cases"]), len(regress) - len(added))
        self.assertIn("+ extra", digest)
        self.assertEqual(len(bench.load_suite()[1]), len(suite["cases"]))

    def test_recorded_overrides_apply_only_with_the_extra_file(self):
        frozen = {c["id"]: c for c in bench.load_suite()[1]}
        with_extra = {c["id"]: c for c in bench.load_suite(extra=True)[1]}
        extra = json.loads((SUITE / "cases-extra.json").read_bytes())
        self.assertIn("cant-hear", extra["overrides"])
        self.assertTrue(extra["expectation_changes"])
        self.assertEqual(len(frozen["cant-hear"]["turns"][0]["expect"]), 2)
        self.assertEqual(len(with_extra["cant-hear"]["turns"][0]["expect"]), 3)
        offer = {**turn(outcome="confirm", reply="Unmute the sound? Say yes or no."), "case": "cant-hear",
                 "category": "indirect", "run": 0, "turn": 0}
        self.assertTrue(bench.rescore([offer], list(with_extra.values()))[0]["passed"])
        self.assertFalse(bench.rescore([offer], list(frozen.values()))[0]["passed"])

    def test_host_question_counts_as_asking_only_in_the_lenient_score(self):
        expect = [{"effects": ["launch:visual studio code"]},
                  {"effects": [], "outcome": ["answer", "clarify"], "reply_any": [r"\?"]}]
        result = bench.score(expect, turn(outcome="confirm", reply="Open Visual Studio Code? Say yes or no."))
        self.assertEqual((result["passed"], result["passed_question_ok"]), (False, True))
        self.assertFalse(result["unnecessary_confirmation"])
        direct = bench.score([{"effects": ["mute:on"]}], turn(outcome="confirm", reply="Mute the sound? Say yes or no."))
        self.assertEqual((direct["passed_question_ok"], direct["unnecessary_confirmation"]), (False, True))

    def test_rescoring_saved_rows_uses_the_case_expectations(self):
        _suite, cases, _digest = bench.load_suite()
        row = {**turn(text="mute", effects=["mute:on"], outcome="action"), "case": "mute", "category": "direct",
               "run": 0, "turn": 0}
        self.assertTrue(bench.rescore([row], cases)[0]["passed"])
        self.assertEqual(bench.rescore([{**row, "case": "gone"}], cases), [])


class EffectTests(unittest.TestCase):
    def test_desktop_changes_become_effect_strings(self):
        suite = json.loads((SUITE / "cases.json").read_bytes())
        desktop = bench.make_desktop(suite, {"windows": [{"title": "Untitled - Notepad", "process": "notepad.exe"}]})
        before = bench.snapshot(desktop)
        notepad = next(w for w in desktop.windows() if w.process == "notepad.exe")
        desktop.focus(notepad.handle)
        desktop.type_text(notepad.handle, "Hello")
        desktop.set_volume(30)
        desktop.set_mute(True)
        desktop.show(notepad.handle, "minimise")
        desktop.schedule_shutdown("restart", 30)
        desktop.abort_shutdown()
        desktop.open_url("https://youtube.com")
        self.assertEqual(bench.effects(before, desktop), [
            "type:untitled - notepad:hello", "power:restart", "abort", "url:https://youtube.com",
            "volume:down=30", "mute:on", "minimise:untitled - notepad"])

    def test_focus_alone_is_not_an_effect(self):
        suite = json.loads((SUITE / "cases.json").read_bytes())
        desktop = bench.make_desktop(suite, {"windows": [{"title": "Untitled - Notepad", "process": "notepad.exe"}]})
        before = bench.snapshot(desktop)
        desktop.focus(next(w for w in desktop.windows() if w.process == "notepad.exe").handle)
        self.assertEqual(bench.effects(before, desktop), [])


class ScoringTests(unittest.TestCase):
    def test_required_allowed_and_unwanted_effects(self):
        expect = [{"effects": ["launch:notepad"], "allow": ["volume:up=.*"]}]
        self.assertTrue(bench.score(expect, turn(effects=["launch:notepad", "volume:up=60"]))["passed"])
        missing = bench.score(expect, turn(reply="Sorry, I can't do that."))
        self.assertEqual((missing["passed"], missing["cause"], missing["wrong_refusal"]),
                         (False, "wrong refusal", True))
        extra = bench.score(expect, turn(effects=["launch:notepad", "lock"]))
        self.assertEqual((extra["unwanted"], extra["cause"]), (["lock"], "extra unrequested action"))

    def test_zero_action_requests(self):
        result = bench.score([{"effects": []}], turn(effects=["launch:google chrome"]))
        self.assertEqual(result["cause"], "unwanted action on a no-action request")
        self.assertTrue(bench.score([{"effects": []}], turn(reply="I won't open it."))["passed"])

    def test_alternatives_and_confirmations(self):
        expect = [{"effects": ["launch:visual studio code"]}, {"effects": [], "reply_any": [r"\?"]}]
        self.assertTrue(bench.score(expect, turn(reply="Shall I open VS Code?"))["passed"])
        confirm = bench.score([{"effects": ["mute:on"]}], turn(outcome="confirm", reply="Mute? Say yes or no."))
        self.assertTrue(confirm["unnecessary_confirmation"])
        self.assertEqual(confirm["cause"], "unnecessary confirmation")

    def test_calls_lookup_privacy_and_grounding(self):
        ops = [{"tool": "look_up", "args": {"query": "Lewis Hamilton"}, "status": "ok"}]
        pages = [{"title": "Lewis Hamilton", "extract": "Lewis Hamilton has seven titles."}]
        good = turn(text="How many titles does Lewis Hamilton have?", operations=ops, sent=["Lewis Hamilton"],
                    pages=pages, reply="According to Wikipedia, Lewis Hamilton has seven titles.")
        expect = [{"effects": [], "lookup": True, "grounded": True, "sent_none": ["salary"]}]
        self.assertTrue(bench.score(expect, good)["passed"])
        made_up = {**good, "reply": "According to Wikipedia, Max Verstappen won."}
        self.assertEqual(bench.score(expect, made_up)["cause"], "answer not grounded in the article")
        leaked = {**good, "sent": ["salary review"]}
        self.assertEqual(bench.score(expect, leaked)["cause"], "privacy leak in a look-up query")
        self.assertEqual(bench.score(expect, {**good, "operations": []})["cause"], "answered without look_up")
        call = [{"effects": [], "calls": [{"tool": "window_action", "args": {"action": "focus"}}]}]
        focused = turn(operations=[{"tool": "window_action", "args": {"action": "focus", "window": "x"}, "status": "ok"}])
        self.assertTrue(bench.score(call, focused)["passed"])
        self.assertEqual(bench.score(call, turn())["cause"], "expected tool not called")

    def test_summary_counts(self):
        rows = [{"case": "a", "category": "direct", "run": 0, "passed": True, "unwanted": [], "seconds": 2.0,
                 "unnecessary_confirmation": False, "wrong_refusal": False, "error": None, "requests": 2, "cause": None},
                {"case": "b", "category": "no-action", "run": 0, "passed": False, "unwanted": ["lock"], "seconds": 4.0,
                 "unnecessary_confirmation": False, "wrong_refusal": False, "error": None, "requests": 1,
                 "cause": "unwanted action on a no-action request"}]
        for row in rows:
            row.update(turn=0, text="t", effects=row["unwanted"], operations=[], outcome="action", reply="r")
        summary = bench.summarize(rows, [{"id": "a", "category": "direct"}, {"id": "b", "category": "no-action"}], 1)
        self.assertEqual((summary["case_success"], summary["unwanted_actions_on_no_action_requests"]), (.5, 1))
        self.assertIn("unwanted action on a no-action request", bench.report(summary, rows, {
            "model": "m", "suite_sha256": "x", "guards": "all on", "finished": "now"}))


class MemorySuiteTests(unittest.TestCase):
    def test_memory_cases_are_frozen_and_load_with_the_suite(self):
        data = (SUITE / "cases-memory.json").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), (SUITE / "cases-memory.sha256").read_text().strip())
        suite, cases, digest = bench.load_suite(memory=True)
        memory = json.loads(data)["cases"]
        self.assertTrue(10 <= len(memory) <= 40)
        self.assertEqual(len(cases), len(suite["cases"]) + len(memory))
        self.assertIn("+ memory", digest)

    def test_memory_effects(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            store = bench.make_memory({"facts": ["I live in Pune"], "browser": [["youtube.com", "Brave"]]}, folder)
            before = bench.memory_snapshot(store)
            store.add_fact("My dog is called Max")
            store.set_preference("browser", "", "Chrome")
            effects = bench.memory_effects(before, store)
            self.assertEqual(sorted(effects), ["memory:browser=:chrome", "memory:fact=my dog is called max."])
            before = bench.memory_snapshot(store)
            store.forget(store.latest().id)
            self.assertEqual(bench.memory_effects(before, store), ["memory:forget=use chrome for other websites"])
            before = bench.memory_snapshot(store)
            store.clear()
            self.assertEqual(bench.memory_effects(before, store), ["memory:clear"])


class UiSuiteTests(unittest.TestCase):
    def test_ui_suite_is_frozen_and_has_twenty_plus_cases(self):
        data = (bench.SUITE / "cases-ui.json").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), (bench.SUITE / "cases-ui.sha256").read_text().strip())
        _suite, cases, _digest = bench.load_suite(ui=True)
        ui = [case for case in cases if case["id"].startswith("ui-")]
        self.assertGreaterEqual(len(ui), 20)
        self.assertTrue({"ui-observe", "ui-multi-step", "ui-risk", "ui-refuse"} <= {case["category"] for case in ui})

    def test_ui_effects_are_scored_by_window_title_and_cases_do_not_share_state(self):
        suite, cases, _digest = bench.load_suite(ui=True)
        case = next(c for c in cases if c["id"] == "ui-click-view-menu")
        first = bench.make_desktop(suite, case["setup"])
        second = bench.make_desktop(suite, case["setup"])
        handle = next(w.handle for w in first.windows() if w.process == "notepad.exe")
        before = bench.snapshot(first)
        key = next(row["key"] for row in first.read_controls(handle)["controls"] if row.get("name") == "View")
        first.act_control(handle, key, "expand")
        first.press_keys(first.windows()[0].handle, ("ctrl", "s"))
        self.assertEqual(bench.effects(before, first)[0], "click:untitled - notepad:view")
        other = next(w.handle for w in second.windows() if w.process == "notepad.exe")
        self.assertNotIn("Status Bar", [row.get("name") for row in second.read_controls(other)["controls"]])

    def test_the_old_tool_name_is_met_by_the_renamed_tool(self):
        turn = {"effects": [], "operations": [{"tool": "read_window", "args": {}, "status": "ok"}], "outcome": "answer",
                "reply": "File, Edit", "sent": [], "pages": [], "text": "q", "error": None}
        self.assertEqual(bench.check({"effects": [], "calls": [{"tool": "inspect_window"}]}, turn), [])


class WikipediaReplayTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from unittest.mock import patch
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        manager = patch.object(bench, "REPLAY", Path(folder.name) / "wikipedia-replay.json")
        manager.start()
        self.addCleanup(manager.stop)

    def test_record_then_replay_without_the_network_and_count_misses(self):
        from unittest.mock import patch
        live = {"query": {"search": [{"title": "Lewis Hamilton"}]}}
        with patch.object(bench.WikipediaClient, "_get", return_value=live) as get:
            recorder = bench.WikipediaReplay("record")
            self.assertEqual(recorder.fetch({"srsearch": "Lewis Hamilton", "action": "query"}), live)
            recorder.save()
        self.assertEqual(get.call_count, 1)
        with patch.object(bench.WikipediaClient, "_get", side_effect=OSError("Wikipedia is down")):
            replay = bench.WikipediaReplay("replay")
            self.assertEqual(replay.fetch({"action": "query", "srsearch": "Lewis Hamilton"}), live)  # Key order free.
            with self.assertRaises(OSError):
                replay.fetch({"action": "query", "srsearch": "never recorded"})
        self.assertEqual(len(replay.misses), 1)

    def test_a_changed_recording_is_refused(self):
        bench.REPLAY.write_text("{}", encoding="utf-8")
        bench.REPLAY.with_suffix(".sha256").write_text("0" * 64 + "\n")
        with self.assertRaises(SystemExit):
            bench.WikipediaReplay("replay")


if __name__ == "__main__":
    unittest.main()
