"""The live test after ability 1c: false completions, folder deletes, seeks, playback from history, an outdated
extension, "open youtube and play the latest", polite search queries, "what can you do", like / dislike, closing
apps, opening a named subfolder, and Ollama GPU layers."""

import ntpath
import os
import shutil
import tempfile
import unittest

from noria.agent.policy import CLARIFY, CONFIRM, DENY, Policy
from noria.browser.fake import FakeBrowserBridge
from noria.files.sandbox import make_sandbox, populate, sandbox_path, tree
from noria.tools.fake import FakeDesktop
from noria.tools.web import clean_query
from noria.tools.youtube import latest_request, seek_request

from action_core_helpers import make_engine


def call(tool, /, **arguments):
    arguments.setdefault("request", "asked")
    if arguments["request"] is None:
        del arguments["request"]
    return {"function": {"name": tool, "arguments": arguments}}


def youtube(*rounds, duration=7200, connected=True):
    engine, desktop, model = make_engine(*rounds)
    bridge = FakeBrowserBridge(connected=connected)
    bridge.add_tab("chrome", 100, duration=duration, position=4221)
    engine.context.browser = bridge
    return engine, desktop, model, bridge


class FalseCompletionTests(unittest.TestCase):
    def test_a_turn_whose_tools_failed_never_reports_an_earlier_result(self):
        engine, _desktop, _model, bridge = youtube(
            [call("undo_last")], "Moved the video to 1:10:21.")
        result = engine.respond("take me back where I was")  # Not a seek, and not an undo either.
        self.assertNotIn("1:10:21", result.text)
        self.assertEqual(bridge.effects, [])

    def test_undo_last_runs_only_when_the_user_asks_to_undo(self):
        engine, _desktop, _model = make_engine()
        tool = engine.registry.get("undo_last")
        engine.context.begin_request("go back to the 1 hour mark")
        self.assertEqual(Policy().decide(tool, {"request": "asked"}, engine.context).action, DENY)
        engine.context.begin_request("undo that")
        self.assertNotEqual(Policy().decide(tool, {"request": "asked"}, engine.context).action, DENY)


class SeekTests(unittest.TestCase):
    PHRASES = ("skip to 1:00:00", "skip to the 1hr mark", "1hr into the video", "move the video to 1hr 0min 0sec",
               "go back to the 1 hour mark into the youtube video")

    def test_every_phrasing_of_the_one_hour_mark_seeks_the_video_to_1_00_00(self):
        for text in self.PHRASES:
            with self.subTest(text=text):
                engine, desktop, model, bridge = youtube("Done.")
                engine.respond(text)
                self.assertEqual(bridge.effects, ["youtube:chrome:seek=3600"])
                self.assertEqual((desktop.media, model.requests), ([], []))

    def test_skip_by_stays_relative(self):
        self.assertEqual(seek_request("skip ahead 30 seconds", video_active=True), {"action": "seek", "seconds": 30})
        self.assertEqual(seek_request("go back 10 seconds", video_active=True), {"action": "seek", "seconds": -10})
        self.assertIsNone(seek_request("set the volume to 30", video_active=True))
        self.assertIsNone(seek_request("skip to 1:00:00", video_active=False))  # No video at all: not a seek.


class PlaybackTests(unittest.TestCase):
    def test_pause_after_play_always_runs_the_tool(self):
        engine, _desktop, _model, bridge = youtube()
        engine.respond("play")
        result = engine.respond("pause")
        self.assertEqual(bridge.effects, ["youtube:chrome:play", "youtube:chrome:pause"])
        self.assertEqual(result.text, "Paused the video.")

    def test_pause_the_music_without_youtube_uses_the_media_keys(self):
        engine, desktop, model = make_engine()
        engine.respond("pause the music")
        self.assertEqual((desktop.media, model.requests), (["play_pause"], []))

    def test_like_unlike_and_dislike_are_reversible(self):
        engine, _desktop, _model, bridge = youtube([call("undo_last")], "Put it back.")
        engine.respond("like this video")
        self.assertTrue(bridge.tabs[0].liked)
        engine.respond("undo that")
        self.assertFalse(bridge.tabs[0].liked)
        engine.respond("dislike this video")
        self.assertTrue(bridge.tabs[0].disliked)
        engine.respond("unlike the video")
        self.assertEqual(bridge.effects[-1], "youtube:chrome:like=off")

    def test_an_outdated_extension_is_said_as_such(self):
        engine, _desktop, _model, bridge = youtube()
        bridge.outdated = True
        result = engine.respond("like this video")
        self.assertIn("needs reloading", result.text)
        self.assertIn("chrome://extensions", result.text)

    def test_what_can_you_do_in_youtube_comes_from_the_tools(self):
        engine, _desktop, model, _bridge = youtube()
        result = engine.respond("what can you do in youtube?")
        self.assertEqual(model.requests, [])
        self.assertTrue(result.text.startswith("On YouTube I can play, pause"), result.text)
        self.assertIn("like or dislike", result.text)
        general = engine.respond("what actions can you perform?")
        self.assertIn("open and close apps", general.text)


class LatestAndQueryTests(unittest.TestCase):
    def test_open_youtube_and_play_the_latest_waits_for_the_extension(self):
        self.assertEqual(latest_request("open youtube and play the latest sidemen sunday"), "sidemen sunday")
        engine, desktop, model, bridge = youtube()
        bridge.uploads = [("SIDEMEN HOLIDAY", "Sidemen", "6 days ago", 518400)]
        bridge.tabs.clear()
        bridge.is_connected = False
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                bridge.is_connected = True  # The browser started and the extension connected.
        desktop.sleep = sleep
        result = engine.respond("open youtube and play the latest sidemen sunday")
        self.assertEqual(model.requests, [])
        self.assertIn("youtube:chrome:play_latest=sidemen sunday", bridge.effects)
        self.assertNotIn("not available", result.text)

    def test_search_queries_lose_their_politeness(self):
        self.assertEqual(clean_query("please can you search lofi beats for me please"), "lofi beats")
        self.assertEqual(clean_query("could you lofi"), "lofi")
        self.assertEqual(clean_query("lofi"), "lofi")


class FolderTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.mkdtemp(prefix="noria-live-1c-")
        self.addCleanup(shutil.rmtree, root, True)
        self.engine, self.desktop, self.model = make_engine("Okay.", "Okay.", "Okay.")
        self.files = make_sandbox(root, desktop=self.desktop)
        populate(self.files, [{"path": "Documents/NoriaSmokeTest/Archive/a.txt"},
                              {"path": "Documents/NoriaSmokeTest/Archive/b.txt"},
                              {"path": "Documents/NoriaSmokeTest/Archive/old", "folder": True},
                              {"path": "Downloads/photos.zip"}])
        self.engine.context.files = self.files

    def decide(self, request, tool, **args):
        definition = self.engine.registry.get(tool)
        self.engine.context.begin_request(request)
        return Policy().decide(definition, {**args, "request": "asked"}, self.engine.context)

    def test_the_folder_named_archive_is_a_folder_not_zip_files(self):
        for request, args in (("delete the archive in noriasmoketest", {"name": "archive", "folder": "noriasmoketest"}),
                              ("delete the folder named archive in noriasmoketest", {"name": "archive", "kind": "archive"}),
                              ("delete the archive folder in noriasmoketest", {"name": "archive folder"})):
            with self.subTest(request=request):
                decision = self.decide(request, "delete_file", **args)
                self.assertEqual(decision.action, CONFIRM, decision.reason or decision.question)
                self.assertEqual(decision.question,
                                 "Delete the folder Archive from Documents\\NoriaSmokeTest (3 items inside)? Yes or no.")
                self.assertTrue(decision.two_step)

    def test_open_a_named_subfolder_not_its_parent(self):
        self.engine.context.begin_request("open Archive in Documents\\NoriaSmokeTest")
        tool = self.engine.registry.get("open_folder")
        outcome = tool.run({"folder": "Archive in Documents\\NoriaSmokeTest"}, self.engine.context)
        self.assertEqual(self.files.shell.opened, [sandbox_path(self.files, "Documents/NoriaSmokeTest/Archive")])
        self.assertEqual(outcome.status, "ok")

    def test_a_folder_that_opened_never_gets_a_false_rest(self):
        engine, _desktop, _model = make_engine([call("open_folder", folder="NoriaTest", request=None)],
                                               "Sorry, I couldn't do the rest.")
        engine.context.files = self.files
        result = engine.respond("open the NoriaTest folder")
        self.assertNotIn("the rest", result.text)
        self.assertEqual(self.files.shell.opened, [sandbox_path(self.files, "Documents/NoriaSmokeTest")])

    def test_a_missing_folder_is_said_from_the_tool_with_a_near_name(self):
        engine, _desktop, _model = make_engine([call("open_folder", folder="Archivez Old", request=None)],
                                               "Opened it.")
        engine.context.files = self.files
        result = engine.respond("open the archivez old folder")
        self.assertIn("couldn't find a folder called Archivez Old", result.text)
        self.assertNotIn("Opened it", result.text)


class CloseTests(unittest.TestCase):
    def test_close_chrome_closes_it_or_says_it_is_not_open(self):
        engine, desktop, model = make_engine()
        window = desktop.add_window("New Tab - Google Chrome", "chrome.exe")
        result = engine.respond("close all chrome tabs")
        self.assertEqual((desktop.closed, model.requests), ([window.handle], []))
        self.assertIn("Closed", result.text)
        result = engine.respond("close chrome")
        self.assertIn("not open", result.text)
        self.assertNotIn("tool", result.text)

    def test_close_all_alone_asks_which(self):
        engine, desktop, _model = make_engine()
        result = engine.respond("close all")
        self.assertEqual((result.text, desktop.closed), ("Which apps should I close?", []))

    def test_a_browser_gets_longer_to_close(self):
        engine, desktop, _model = make_engine()
        window = desktop.add_window("New Tab - Brave", "brave.exe")
        desktop.stubborn_apps = {"brave.exe"}
        real_sleep = desktop.sleep

        def sleep(seconds):
            real_sleep(seconds)
            if desktop.clock > 4 and window in desktop._windows:  # Brave finishes shutting down after 4 s.
                desktop._windows.remove(window)
        desktop.sleep = sleep
        result = engine.respond("close brave")
        self.assertIn("Closed", result.text)


class GpuTests(unittest.TestCase):
    def test_every_request_asks_for_all_gpu_layers_the_same_way(self):
        from noria.brain.ollama import GPU_ALL, GenerationSettings, OllamaClient
        client = OllamaClient()
        first = client._payload([{"role": "user", "content": "hi"}], model="qwen3:4b-instruct", tools=None,
                                settings=GenerationSettings(), streaming=True)
        second = client._payload([{"role": "user", "content": "again"}], model="qwen3:4b-instruct", tools=None,
                                 settings=GenerationSettings(), streaming=True)
        self.assertEqual(first["options"]["num_gpu"], GPU_ALL)
        self.assertEqual(first["options"], second["options"])

    def test_gpu_layers_can_be_auto_or_a_number(self):
        from noria.brain import ollama
        try:
            ollama.set_gpu_layers("auto")
            self.assertNotIn("num_gpu", ollama.OllamaClient()._payload(
                [{"role": "user", "content": "x"}], model="m", tools=None, settings=ollama.GenerationSettings(),
                streaming=True)["options"])
            ollama.set_gpu_layers("20")
            self.assertEqual(ollama.OllamaClient().num_gpu, 20)
        finally:
            ollama.set_gpu_layers("all")


if __name__ == "__main__":
    unittest.main()
