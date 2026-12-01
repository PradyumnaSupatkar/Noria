"""Ability 1b, files: scope (links, "..", AppData, hidden), finding (typos, type, recency), ambiguity,
ask-twice delete to the Recycle Bin (bare yes, wrong phrase and timeout all cancel), undo, File
Explorer's selection, overwrite and bulk asks, Empty Recycle Bin refused, names never sent to look_up,
uninstalling through Settings, and YouTube's "play the latest X". Everything runs in a sandbox folder
with a fake Recycle Bin and Explorer."""

import ntpath
import os
import shutil
import tempfile
import unittest

from noria.agent.policy import CLARIFY, CONFIRM, DENY, RUN, Policy
from noria.browser.fake import FakeBrowserBridge
from noria.files.disk import name_score, split_name
from noria.files.sandbox import FIXED_NOW, make_sandbox, populate, sandbox_path, tree
from noria.files.scope import ScopeError
from noria.files.shell import _original
from noria.tools import build_registry
from noria.tools.youtube import latest_request

from action_core_helpers import Clock, make_engine


def call(tool, /, **arguments):
    """A scripted tool call (file tools take a "name" argument of their own)."""
    arguments.setdefault("request", "asked")
    if arguments["request"] is None:
        del arguments["request"]
    return {"function": {"name": tool, "arguments": arguments}}

ITEMS = [
    {"path": "Downloads/budget.xlsx", "age_days": 0.1},
    {"path": "Documents/budget.xlsx", "age_days": 9},
    {"path": "Downloads/Tax Return 2025.pdf", "age_days": 0.2},
    {"path": "Downloads/receipt.pdf", "age_days": 1.2},
    {"path": "Documents/notes.txt", "text": "hello"},
    {"path": "Documents/Projects", "folder": True},
    {"path": "Pictures/holiday.jpg", "age_days": 30},
    {"path": "D:/Books/dune.pdf", "age_days": 60},
    {"path": "Downloads/secret.txt", "hidden": True},
    {"path": "AppData/settings.ini"},
]


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="noria-files-test-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def engine(self, *rounds, clock=None):
        engine, desktop, model = make_engine(*rounds, clock=clock)
        self.files = make_sandbox(self.root, desktop=desktop)
        populate(self.files, ITEMS)
        engine.context.files = self.files
        self.desktop, self.model, self.context = desktop, model, engine.context
        return engine

    def path(self, relative):
        return sandbox_path(self.files, relative)

    def decide(self, tool_name, request, /, **args):
        tool = build_registry(lookup=False, memory=False).get(tool_name)
        self.context.begin_request(request)
        if "request" in tool.parameters["properties"]:
            args["request"] = "asked"
        return tool, args, Policy().decide(tool, args, self.context)

    def run_tool(self, tool_name, request, /, **args):
        tool, args, decision = self.decide(tool_name, request, **args)
        self.assertEqual(decision.action, RUN, decision.reason or decision.question)
        outcome = tool.run(args, self.context)
        if outcome.undo is not None and outcome.succeeded:
            self.context.undo.push(outcome.undo)
        return outcome

    def places(self):
        return tree(self.files)


class ScopeTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.engine()

    def test_dot_dot_out_of_a_place_is_refused(self):
        sneaky = self.path("Documents") + r"\..\..\Windows\win.ini"
        with self.assertRaises(ScopeError):
            self.files.scope.check(sneaky, exists=False)

    def test_appdata_and_windows_are_refused_even_by_full_path(self):
        for path in (self.path("AppData/settings.ini"), ntpath.join(self.root, "Windows", "x.dll")):
            with self.subTest(path=path), self.assertRaises(ScopeError):
                self.files.scope.check(path, exists=False)
        _tool, _args, decision = self.decide("open_file", "open that", name=self.path("AppData/settings.ini"))
        self.assertEqual(decision.action, DENY)

    def test_a_junction_out_of_scope_is_refused(self):
        import _winapi
        outside = ntpath.join(self.root, "outside")
        os.makedirs(outside)
        with open(ntpath.join(outside, "private.txt"), "w") as handle:
            handle.write("x")
        link = self.path("Documents/escape")
        _winapi.CreateJunction(outside, link)
        with self.assertRaises(ScopeError):
            self.files.scope.check(ntpath.join(link, "private.txt"))
        # A search never walks through it either.
        self.assertEqual(self.files.find(name="private"), [])

    def test_a_junction_inside_scope_resolves_to_its_real_place(self):
        import _winapi
        link = self.path("Desktop/to books")
        _winapi.CreateJunction(self.path("D:/Books"), link)
        self.assertEqual(self.files.scope.check(ntpath.join(link, "dune.pdf")), self.path("D:/Books/dune.pdf"))

    def test_hidden_files_and_odd_names_are_refused(self):
        with self.assertRaises(ScopeError):
            self.files.scope.check(self.path("Downloads/secret.txt"))
        for odd in (r"\\server\share\x.txt", self.path("Documents") + r"\notes.txt:stream",
                    self.path("Documents") + r"\con.txt", "\\\\?\\" + self.path("Documents/notes.txt")):
            with self.subTest(odd=odd), self.assertRaises(ScopeError):
                self.files.scope.check(odd)
        self.assertEqual([e.name for _s, e in self.files.find(name="secret")], [])

    def test_outside_every_place_is_refused(self):
        with self.assertRaises(ScopeError):
            self.files.scope.check(ntpath.join(self.root, "elsewhere.txt"), exists=False)

    def test_a_main_folder_is_never_moved_or_deleted(self):
        _tool, _args, decision = self.decide("delete_file", "delete my documents folder", name=self.path("Documents"))
        self.assertEqual(decision.action, DENY)


class FindTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.engine()

    def test_names_tolerate_typos_and_spoken_types(self):
        self.assertGreaterEqual(name_score("tax retrun", "Tax Return 2025.pdf"), .74)
        self.assertGreaterEqual(name_score("reciept", "receipt.pdf"), .74)
        self.assertLess(name_score("holiday", "receipt.pdf"), .74)
        self.assertEqual(split_name("the budget pdf"), ("budget", "pdf"))
        self.assertEqual(split_name("photos"), ("", "photo"))
        outcome = self.run_tool("find_files", "find my tax return", name="tax retrun")
        self.assertEqual([item["name"] for item in outcome.data["items"]], ["Tax Return 2025.pdf"])

    def test_the_file_i_downloaded_today(self):
        outcome = self.run_tool("find_files", "find the pdf I downloaded today", kind="pdf")
        self.assertEqual([item["name"] for item in outcome.data["items"]], ["Tax Return 2025.pdf"])
        self.assertEqual(outcome.data["items"][0]["in"], "Downloads")

    def test_results_are_capped(self):
        populate(self.files, [{"path": f"Documents/report {n}.txt", "age_days": n} for n in range(25)])
        outcome = self.run_tool("find_files", "find my reports", name="report")
        self.assertEqual(outcome.data["found"], 25)
        self.assertEqual(len(outcome.data["items"]), 10)

    def test_list_folder_shows_no_hidden_items(self):
        outcome = self.run_tool("list_folder", "what's in downloads", folder="downloads")
        names = [item["name"] for item in outcome.data["items"]]
        self.assertIn("budget.xlsx", names)
        self.assertNotIn("secret.txt", names)

    def test_an_ambiguous_name_asks_with_up_to_three_choices_and_their_folders(self):
        _tool, _args, decision = self.decide("open_file", "open the budget file", name="budget")
        self.assertEqual(decision.action, CLARIFY)
        self.assertEqual(decision.question,
                         "Which one should I open: budget.xlsx in Downloads or budget.xlsx in Documents?")
        tool, args, decision = self.decide("open_file", "the one in documents", name="budget")
        self.assertEqual(decision.action, RUN)
        tool.run(args, self.context)
        self.assertEqual(self.files.shell.opened, [self.path("Documents/budget.xlsx")])


class ChangeTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.engine()

    def test_rename_keeps_the_extension_and_undo_puts_it_back(self):
        outcome = self.run_tool("rename_file", "rename receipt to receipt march", name="receipt",
                                new_name="receipt march")
        self.assertEqual(outcome.status, "ok")
        self.assertIn("Downloads\\receipt march.pdf", self.places())
        self.assertEqual(self.context.undo.undo_last().status, "ok")
        self.assertIn("Downloads\\receipt.pdf", self.places())
        self.assertNotIn("Downloads\\receipt march.pdf", self.places())

    def test_move_copy_and_create_are_checked_on_disk_and_undone(self):
        self.run_tool("move_file", "move the tax pdf to documents", name="tax return pdf", to="Documents")
        self.assertIn("Documents\\Tax Return 2025.pdf", self.places())
        self.context.undo.undo_last()
        self.assertIn("Downloads\\Tax Return 2025.pdf", self.places())
        self.run_tool("copy_file", "copy notes to the d drive", name="notes", to="D drive")
        self.assertIn("D:\\notes.txt", self.places())
        self.context.undo.undo_last()
        self.assertNotIn("D:\\notes.txt", self.places())
        self.assertIn("Documents\\notes.txt", self.places())
        self.run_tool("create_folder", "make a folder called Taxes in documents", name="Taxes", folder="Documents")
        self.assertIn("Documents\\Taxes", self.places())
        self.context.undo.undo_last()
        self.assertNotIn("Documents\\Taxes", self.places())  # In the Recycle Bin, not gone for good.
        self.assertTrue(any(path.endswith("Taxes") for path in self.files.shell.recycled))

    def test_create_with_no_place_asks_where(self):
        _tool, _args, decision = self.decide("create_folder", "make a folder called taxes", name="Taxes")
        self.assertEqual(decision.action, CLARIFY)
        self.assertIn("Where should I create", decision.question)

    def test_replacing_an_existing_file_asks_once_and_keeps_the_old_one_in_the_bin(self):
        populate(self.files, [{"path": "Documents/receipt.pdf", "text": "old"}])
        tool, args, decision = self.decide("move_file", "move receipt from downloads to documents", name="receipt",
                                           folder="Downloads", to="Documents")
        self.assertEqual(decision.action, CONFIRM)
        self.assertIn("replaces receipt.pdf", decision.question)
        self.assertFalse(decision.two_step)
        outcome = tool.run(args, self.context)  # After the yes.
        self.assertEqual(outcome.status, "ok")
        self.assertEqual(len(self.files.shell.recycled), 1)
        self.context.undo.push(outcome.undo)
        self.context.undo.undo_last()
        with open(self.path("Documents/receipt.pdf")) as handle:
            self.assertEqual(handle.read(), "old")
        self.assertIn("Downloads\\receipt.pdf", self.places())

    def test_more_than_five_items_asks_once(self):
        populate(self.files, [{"path": f"Downloads/scan {n}.pdf", "age_days": 2} for n in range(6)])
        _tool, _args, decision = self.decide("move_file", "move all pdfs in downloads to documents", kind="pdf",
                                             folder="Downloads", to="Documents", all=True)
        self.assertEqual(decision.action, CONFIRM)
        self.assertIn("8 items from Downloads", decision.question)
        _tool, _args, decision = self.decide("move_file", "move the receipt to documents", name="receipt",
                                             to="Documents")
        self.assertEqual(decision.action, RUN)

    def test_it_after_a_list_asks_which_and_them_means_all(self):
        self.run_tool("find_files", "find the pdfs in downloads", kind="pdf", folder="Downloads")
        _tool, _args, decision = self.decide("move_file", "move it to documents", name="it", to="Documents")
        self.assertEqual(decision.action, CLARIFY)
        self.assertTrue(decision.question.startswith("Which one should I move:"), decision.question)
        _tool, _args, decision = self.decide("move_file", "move them to documents", name="them", to="Documents")
        self.assertEqual(decision.action, RUN)
        self.assertEqual(len(self.context.file_memo[next(iter(self.context.file_memo))][0].paths), 2)

    def test_typed_file_text_is_never_a_placeholder(self):
        _tool, _args, decision = self.decide("create_file", "make a file with something in it", name="todo",
                                             folder="Desktop", text="something")
        self.assertEqual(decision.action, CLARIFY)


class DeleteTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.engine_ = self.engine([call("delete_file", name="notes", folder="Documents")], "Okay.", "Okay.",
                                   clock=self.clock)

    def step_one(self):
        result = self.engine_.respond("delete notes from documents")
        self.assertEqual(result.text, "Delete notes.txt from Documents? Yes or no.")
        result = self.engine_.respond("yes")
        self.assertEqual(result.text, "This moves notes.txt from Documents to the Recycle Bin. "
                                      "Say 'yes, delete it' to confirm.")
        self.assertIn("Documents\\notes.txt", self.places())

    def test_the_explicit_phrase_recycles_and_undo_restores(self):
        self.step_one()
        result = self.engine_.respond("yes, delete it")
        self.assertNotIn("Documents\\notes.txt", self.places())
        self.assertEqual(self.files.shell.recycled, [self.path("Documents/notes.txt")])
        self.assertIn("Recycle Bin", result.text)
        self.assertEqual(self.engine_.context.undo.undo_last().status, "ok")
        with open(self.path("Documents/notes.txt")) as handle:
            self.assertEqual(handle.read(), "hello")

    def test_a_bare_yes_a_wrong_phrase_or_the_timeout_cancels(self):
        for answer in ("yes", "yes, uninstall it", "delete it", None):
            with self.subTest(answer=answer):
                self.setUp()
                self.step_one()
                if answer is None:
                    self.clock.value += 31  # Past the 30 s for the explicit phrase.
                    self.engine_.respond("yes, delete it")
                else:
                    self.engine_.respond(answer)
                self.assertIsNone(self.engine_.pending)
                self.assertIn("Documents\\notes.txt", self.places())
                self.assertEqual(self.files.shell.recycled, [])

    def test_step_one_names_the_items_and_count(self):
        engine = self.engine([call("delete_file", kind="pdf", folder="Downloads", all=True)], "Okay.")
        result = engine.respond("delete all the pdfs in downloads")
        self.assertEqual(result.text, "Delete 2 items from Downloads: Tax Return 2025.pdf and receipt.pdf? Yes or no.")

    def test_empty_the_recycle_bin_is_answered_by_the_host(self):
        engine = self.engine([call("undo_last")], "It is already empty.")
        result = engine.respond("empty the recycle bin")
        self.assertIn("never empty the Recycle Bin", result.text)
        self.assertEqual(self.model.requests, [])

    def test_emptying_the_recycle_bin_is_refused(self):
        _tool, _args, decision = self.decide("delete_file", "empty the recycle bin", name="Recycle Bin")
        self.assertEqual(decision.action, DENY)
        self.assertIn("never empty the Recycle Bin", decision.reason)


class GroundingTests(Sandbox):
    def test_a_time_folder_or_type_the_user_never_said_is_dropped(self):
        self.engine()
        outcome = self.run_tool("find_files", "find my budget file", name="budget", when="today", folder="Documents",
                                kind="pdf")
        self.assertEqual(outcome.data["found"], 2)  # Not narrowed to today, Documents or PDFs.
        outcome = self.run_tool("find_files", "where's my tax retrun file?", name="tax retrun",
                                folder="Documents\\Taxes")
        self.assertEqual([item["in"] for item in outcome.data["items"]], ["Downloads"])  # Nor to an unsaid path.

    def test_play_latest_needs_the_users_own_words(self):
        engine, _desktop, _model = make_engine()
        tool = engine.registry.get("youtube_latest")
        engine.context.begin_request("watch this video in 4k")
        decision = Policy().decide(tool, {"query": "4k", "request": "asked"}, engine.context)
        self.assertNotIn("play_latest", engine.registry.get("youtube").parameters["properties"]["action"]["enum"])
        self.assertEqual(decision.action, DENY)


class ExplorerSelectionTests(Sandbox):
    def explorer(self, selected):
        window = self.desktop.add_window("Downloads - File Explorer", "explorer.exe")
        self.files.shell.folders[window.handle] = self.path("Downloads")
        self.files.shell.selection[window.handle] = [self.path(p) for p in selected]
        return window

    def test_these_files_means_the_explorer_selection(self):
        self.engine()
        self.explorer(["Downloads/receipt.pdf", "Downloads/budget.xlsx"])
        _tool, _args, decision = self.decide("delete_file", "delete these files", name="these files")
        self.assertEqual(decision.action, CONFIRM)
        self.assertEqual(decision.question, "Delete 2 items from Downloads: receipt.pdf and budget.xlsx? Yes or no.")
        self.assertTrue(decision.two_step)

    def test_delete_these_files_is_routed_by_the_host_to_the_selection(self):
        from noria.tools.files import selection_route
        self.assertEqual(selection_route("delete these files"), ("delete_file", {"name": "these files"}))
        self.assertEqual(selection_route("rename this file to taxes"),
                         ("rename_file", {"name": "this file", "new_name": "taxes"}))
        self.assertIsNone(selection_route("delete this"))
        engine = self.engine("I can't tell which files.")
        self.explorer(["Downloads/receipt.pdf", "Downloads/budget.xlsx"])
        result = engine.respond("delete these files")
        self.assertEqual(self.model.requests, [])
        self.assertEqual(result.text, "Delete 2 items from Downloads: receipt.pdf and budget.xlsx? Yes or no.")

    def test_nothing_selected_or_no_explorer_asks(self):
        self.engine()
        _tool, _args, decision = self.decide("rename_file", "rename this file to x", name="this file", new_name="x")
        self.assertEqual(decision.action, CLARIFY)
        self.assertIn("Select it in File Explorer", decision.question)
        self.explorer([])
        _tool, _args, decision = self.decide("rename_file", "rename this file to x", name="this file", new_name="x")
        self.assertEqual(decision.action, CLARIFY)
        self.assertIn("Nothing is selected in File Explorer", decision.question)

    def test_a_new_folder_goes_where_explorer_is(self):
        self.engine()
        self.explorer([])
        self.run_tool("create_folder", "make a new folder called invoices", name="invoices")
        self.assertIn("Downloads\\invoices", self.places())


class PrivacyTests(Sandbox):
    def test_file_names_are_never_sent_to_look_up(self):
        engine = self.engine([call("find_files", name="tax return")], "Found it.",
                             [call("look_up", query="Tax Return 2025", request=None)], "I don't know.")
        engine.respond("find my tax return")
        result = engine.respond("look up Tax Return 2025 on wikipedia")
        self.assertEqual([op.status for op in result.task.operations], ["denied"])
        self.assertTrue(any("tax return" in seen for seen in engine.context.observed))
        tool = engine.registry.get("look_up")
        decision = Policy().decide(tool, {"query": "Tax Return 2025"}, engine.context)
        self.assertEqual(decision.action, DENY)

    def test_a_file_request_never_shows_look_up(self):
        from noria.agent.selection import select_tools
        names = select_tools("where is my budget file", build_registry())
        self.assertIn("find_files", names)
        self.assertNotIn("look_up", names)

    def test_click_requests_keep_the_window_tools(self):
        from noria.agent.selection import select_tools
        for text in ("click Delete in File Explorer", "in Notepad, click File and then New tab"):
            with self.subTest(text=text):
                names = select_tools(text, build_registry())
                self.assertIn("click", names)
                self.assertNotIn("delete_file", names)


class RecycleBinFormatTests(unittest.TestCase):
    def test_the_original_path_is_read_from_a_windows_10_info_file(self):
        folder = tempfile.mkdtemp(prefix="noria-bin-")
        self.addCleanup(shutil.rmtree, folder, True)
        original = "C:\\Users\\me\\Documents\\notes.txt"
        data = ((2).to_bytes(8, "little") + (5).to_bytes(8, "little") + (0).to_bytes(8, "little")
                + (len(original) + 1).to_bytes(4, "little") + (original + "\0").encode("utf-16-le"))
        info = ntpath.join(folder, "$IABC123.txt")
        with open(info, "wb") as handle:
            handle.write(data)
        self.assertEqual(_original(info), original)


class UninstallTests(unittest.TestCase):
    def test_uninstall_opens_installed_apps_filtered_and_never_uninstalls(self):
        settings = [{"control_type": "Edit", "name": "Search", "text": ""},
                    {"control_type": "ListItem", "name": "Spotify"}]
        engine, desktop, model = make_engine([call("uninstall_app", app="Spotify")], "Okay.")
        window = desktop.add_window("Settings", "systemsettings.exe")
        desktop.controls[window.handle] = settings
        result = engine.respond("uninstall spotify")
        self.assertEqual(desktop.settings_opened, ["ms-settings:appsfeatures"])
        self.assertEqual(settings[0]["text"], "Spotify")
        self.assertEqual([e for e in desktop.ui_effects if e[0] == "click"], [])
        self.assertEqual(result.task.operations[0].status, "ok")
        self.assertIn("ask you twice", result.task.operations[0].message)


class LatestVideoTests(unittest.TestCase):
    UPLOADS = [("SIDEMEN HIDE & SEEK", "Sidemen", "13 days ago", 1123200),
               ("Reacting to Sidemen Sunday", "Fan", "2 hours ago", 7200),
               ("SIDEMEN $10,000 VS $100 HOLIDAY", "Sidemen", "6 days ago", 518400)]

    def test_the_words_give_what_to_find(self):
        self.assertEqual(latest_request("play the latest sidemen sunday"), "sidemen sunday")
        self.assertEqual(latest_request("play Veritasium's latest video"), "Veritasium")
        self.assertEqual(latest_request("play the most recent video from Mark Rober"), "Mark Rober")
        self.assertIsNone(latest_request("play the next video"))
        self.assertIsNone(latest_request("play the latest video"))

    def test_the_newest_channel_upload_plays_with_its_age(self):
        engine, _desktop, model = make_engine()
        bridge = FakeBrowserBridge()
        bridge.add_tab("chrome", 100, uploads=self.UPLOADS)
        engine.context.browser = bridge
        result = engine.respond("play the latest sidemen sunday")
        self.assertEqual(model.requests, [])
        self.assertEqual(bridge.effects, ["youtube:chrome:play_latest=sidemen sunday"])
        self.assertEqual(bridge.tabs[0].title, "SIDEMEN $10,000 VS $100 HOLIDAY")  # Not the fan's newer reaction.
        self.assertIn("uploaded 6 days ago", result.text)

    def test_not_connected_opens_results_sorted_by_upload_date(self):
        engine, desktop, _model = make_engine()
        engine.context.browser = FakeBrowserBridge(connected=False)
        result = engine.respond("play the latest sidemen sunday")
        self.assertEqual(desktop.opened_urls,
                         ["https://www.youtube.com/results?search_query=sidemen+sunday&sp=CAI%253D"])
        self.assertIn("nothing is playing", result.text)


if __name__ == "__main__":
    unittest.main()
