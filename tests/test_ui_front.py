"""UI control fix round from the live test on Windows 11: bring the app forward (or open it) before
any UI action, read labels the real trees give, follow popups, reveal collapsed panes, scroll the
main area, and fail honestly."""

import json
import unittest

from noria.tools.fake import FakeDesktop
from noria.tools.ui import (bring_forward, click, humanize, open_app, press_shortcut, read_window, scroll, set_field,
                           visible_names, window_route)

from action_core_helpers import call, make_engine

NOTEPAD_UI = [
    {"control_type": "MenuItem", "name": "File", "actions": ["invoke", "expand"], "children": [
        {"control_type": "MenuItem", "name": "New tab", "popup": True,
         "on_click": {"reveal": [{"control_type": "TabItem", "name": "Untitled. Unmodified."}]}},
        {"control_type": "MenuItem", "name": "Save", "popup": True}]},
    {"control_type": "MenuItem", "name": "View", "children": [
        {"control_type": "MenuItem", "name": "Word wrap", "popup": True, "actions": ["toggle"], "toggle": "off"}]},
    {"control_type": "Button", "name": "Save"},  # A toolbar Save beside the menu's Save
    {"control_type": "Group", "automation_id": "FindSuggestBox", "actions": ["invoke"]},
    {"control_type": "Document", "redacted": "content_name", "actions": ["scroll", "focus"], "scroll": 0.0},
]
SETTINGS_UI = [
    {"control_type": "Button", "name": "Expand search box",
     "on_click": {"reveal": [{"control_type": "Edit", "name": "Search box, Find a setting"}]}},
    {"control_type": "Edit", "name": "Search box, Find a setting", "text": "", "hidden": True},
    {"control_type": "Button", "name": "Open Navigation",
     "on_click": {"reveal": [{"control_type": "ListItem", "name": "Bluetooth & devices"}]}},
    {"control_type": "ListItem", "name": "Bluetooth & devices", "hidden": True,
     "on_click": {"reveal": [{"control_type": "Button", "name": "Add device"}]}},
    {"control_type": "Pane", "actions": ["scroll"], "scroll": 0.0},
]


def desktop_with(*windows):
    desktop = FakeDesktop()
    handles = {}
    for title, process, controls in windows:
        window = desktop.add_window(title, process, front=False)
        desktop.controls[window.handle] = json.loads(json.dumps(controls))
        handles[title] = window.handle
    return desktop, handles


def clicks(desktop):
    return [effect[2] for effect in desktop.ui_effects if effect[0] == "click"]


class BringForwardTests(unittest.TestCase):
    def test_a_minimised_window_is_restored_and_searched(self):
        desktop, handles = desktop_with(("Settings", "systemsettings.exe", SETTINGS_UI))
        desktop.show(handles["Settings"], "minimise")
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("search bluetooth in settings")
        outcome = set_field.run({"field": "Search", "text": "bluetooth", "window": "Settings"}, engine.context)
        window = desktop.window(handles["Settings"])
        self.assertEqual(outcome.status, "ok")
        self.assertFalse(window.minimized)
        self.assertTrue(window.foreground)
        self.assertIn("Expand search box", clicks(desktop))  # The collapsed search box was revealed first.
        field = next(c for c in desktop.controls[handles["Settings"]] if c.get("control_type") == "Edit")
        self.assertEqual(field["text"], "bluetooth")

    def test_a_window_behind_others_is_brought_forward_before_keys(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI),
                                        ("Settings", "systemsettings.exe", SETTINGS_UI))
        desktop.focus(handles["Settings"])
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("press ctrl f in notepad")
        outcome = press_shortcut.run({"keys": "ctrl+f", "window": "Notepad"}, engine.context)
        self.assertNotEqual(outcome.status, "failed")
        self.assertEqual(desktop.foreground().handle, handles["Untitled - Notepad"])
        self.assertIn(("keys", handles["Untitled - Notepad"], "ctrl+f"), desktop.ui_effects)

    def test_a_window_that_cannot_come_forward_gets_nothing(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        desktop.focus_allowed = False
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("press ctrl s in notepad")
        outcome = press_shortcut.run({"keys": "ctrl+s", "window": "Notepad"}, engine.context)
        self.assertEqual(outcome.status, "failed")
        self.assertIn("could not bring Notepad to the front".casefold(), outcome.message.casefold().replace(
            "windows did not let noria bring", "could not bring"))
        self.assertEqual(desktop.ui_effects, [])
        self.assertEqual(bring_forward(engine.context, desktop.window(handles["Untitled - Notepad"]))[:7], "Windows")

    def test_a_closed_app_is_opened_first(self):
        desktop = FakeDesktop()
        desktop.window_controls = {"Settings": SETTINGS_UI}
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("what does settings show")
        desktop.open_settings = lambda uri: (desktop.settings_opened.append(uri),
                                             desktop.add_window("Settings", "systemsettings.exe"),
                                             desktop._template_controls(desktop.windows()[0]))
        outcome = read_window.run({"window": "Settings"}, engine.context)
        self.assertEqual(desktop.settings_opened, ["ms-settings:"])  # The Settings home, no page guessed.
        self.assertEqual(outcome.status, "ok")
        opened = open_app("Notepad", engine.context)
        self.assertEqual(opened.title, "Untitled - Notepad")
        self.assertEqual(desktop.launched, ["Notepad"])


class ReadingTests(unittest.TestCase):
    def test_unnamed_controls_get_their_automation_id_and_boxes_their_label(self):
        self.assertEqual(humanize("FindSuggestBox"), "Find suggest box")
        self.assertEqual(humanize("TextBox"), "")
        self.assertEqual(humanize("{6F6232A1-F6A6-4377-A91A-26858FAA5B64}"), "")
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("what's in notepad")
        outcome = read_window.run({"window": "Notepad"}, engine.context)
        names = [row["name"] for row in outcome.data["controls"]]
        self.assertIn("Find suggest box", names)
        self.assertNotIn("content_name", json.dumps(outcome.data))

    def test_an_unnamed_scroll_area_is_kept_and_the_document_text_never_shows(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("read notepad")
        read_window.run({"window": "Notepad"}, engine.context)
        rows = engine.context.ui_reads[handles["Untitled - Notepad"]].rows
        document = next(row for row in rows if row["role"] == "Document")
        self.assertEqual(document["name"], "")
        self.assertIn("scroll", document["actions"])


class PopupRevealAndScrollTests(unittest.TestCase):
    def test_click_file_then_new_tab_targets_the_open_menu(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        engine, _, _ = make_engine([call("click", control="File", window="Notepad")],
                                   [call("click", control="New tab", window="Notepad")], "Opened a new tab.",
                                   desktop=desktop)
        engine.respond("click file and click new tab in notepad")
        self.assertEqual(clicks(desktop), ["File", "New tab"])
        self.assertTrue(any(c.get("name") == "Untitled. Unmodified." and not c.get("hidden")
                            for c in desktop.controls[handles["Untitled - Notepad"]]))

    def test_the_open_menu_wins_over_the_window_behind_it(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("click file then save")
        click.run({"control": "File", "window": "Notepad"}, engine.context)
        engine.context.ui_memo.clear()
        outcome = click.run({"control": "Save", "window": "Notepad"}, engine.context)
        self.assertNotEqual(outcome.status, "failed")
        self.assertEqual(clicks(desktop), ["File", "Save"])  # The menu's Save, not a "which one?" question.

    def test_a_collapsed_navigation_pane_is_revealed_to_find_the_target(self):
        desktop, handles = desktop_with(("Settings", "systemsettings.exe", SETTINGS_UI))
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("click bluetooth & devices in settings")
        outcome = click.run({"control": "Bluetooth & devices", "window": "Settings"}, engine.context)
        self.assertIn(outcome.status, {"ok", "unverified"})
        self.assertEqual(clicks(desktop), ["Open Navigation", "Bluetooth & devices"])

    def test_scroll_with_nothing_named_scrolls_the_front_windows_main_area(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI),
                                        ("Settings", "systemsettings.exe", SETTINGS_UI))
        desktop.focus(handles["Settings"])
        engine, _, _ = make_engine([call("scroll", direction="down")], "Scrolled.", desktop=desktop)
        result = engine.respond("scroll down")
        self.assertEqual(result.task.operations[0].status, "ok")
        self.assertEqual(desktop.ui_effects[-1][:2], ("scroll", handles["Settings"]))
        self.assertNotIn("None", json.dumps(engine.conversation.history))


class HonestFailureTests(unittest.TestCase):
    def test_a_failed_click_is_reported_by_the_host_with_what_the_window_shows(self):
        desktop, _ = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        engine, _, _ = make_engine([call("click", control="Exportx", window="Notepad")],
                                   "Here is what Notepad shows: File, View and Save.", desktop=desktop)
        result = engine.respond("click exportx in notepad")
        self.assertTrue(result.text.startswith("I couldn't find Exportx in Notepad. I can see: File"), result.text)

    def test_a_failed_action_never_reuses_an_earlier_answer(self):
        desktop, _ = desktop_with(("Untitled - Notepad", "notepad.exe", NOTEPAD_UI))
        earlier = "Notepad shows File, View and Save."
        engine, _, _ = make_engine([call("read_window", window="Notepad")], earlier,
                                   [call("click", control="Format", window="Notepad")], earlier, desktop=desktop)
        engine.respond("what's in notepad")
        result = engine.respond("click format in notepad")
        self.assertNotEqual(result.text, earlier)
        self.assertIn("Format", result.text)

    def test_a_claim_that_no_tool_can_do_it_is_rejected(self):
        desktop, _ = desktop_with(("Settings", "systemsettings.exe", SETTINGS_UI))
        engine, _, model = make_engine("The available tools do not support scrolling.",
                                       "The available tools do not support scrolling.", desktop=desktop)
        result = engine.respond("please scroll the settings page down")
        self.assertNotIn("do not support", result.text)
        self.assertIn("scroll", " ".join(model.requests[1]["tools"]))

    def test_visible_names_skip_window_chrome(self):
        desktop, handles = desktop_with(("Untitled - Notepad", "notepad.exe",
                                         [{"control_type": "Button", "name": "Minimize"},
                                          {"control_type": "Button", "name": "Close"}, *NOTEPAD_UI]))
        engine, _, _ = make_engine(desktop=desktop)
        engine.context.begin_request("read notepad")
        read_window.run({"window": "Notepad"}, engine.context)
        names = visible_names(engine.context.ui_reads[handles["Untitled - Notepad"]])
        self.assertEqual(names[:2], ["File", "View"])
        self.assertNotIn("Minimize", names)


class WindowRouteTests(unittest.TestCase):
    """Explicit window commands are run by the host (benchmark: the model refused to scroll Settings,
    opened the Bluetooth page for "search bluetooth in settings", and only talked about a box)."""

    def test_the_route_reads_every_argument_from_the_words(self):
        self.assertEqual(window_route("scroll down"), ("scroll", {"direction": "down"}))
        self.assertEqual(window_route("Scroll up a bit in the Settings window"),
                         ("scroll", {"direction": "up", "window": "Settings"}))
        self.assertEqual(window_route("search bluetooth in settings"),
                         ("set_field", {"field": "Search", "text": "bluetooth", "window": "Settings"}))
        self.assertEqual(window_route("put display in the Find a setting box in Settings"),
                         ("set_field", {"field": "Find a setting", "text": "display", "window": "Settings"}))

    def test_anything_less_explicit_stays_with_the_model(self):
        for text in ("put that in the search box", "scroll down and click next", "search for weather in London",
                     "how do I scroll down in settings", "type something into the subject field"):
            with self.subTest(text=text):
                self.assertIsNone(window_route(text))

    def test_scroll_down_in_settings_scrolls_without_asking_the_model(self):
        desktop, handles = desktop_with(("Settings", "systemsettings.exe", SETTINGS_UI))
        engine, _, model = make_engine("I cannot scroll there.", desktop=desktop)
        result = engine.respond("scroll down in the Settings window")
        self.assertEqual(model.requests, [])
        self.assertIn(("scroll", handles["Settings"]), [effect[:2] for effect in desktop.ui_effects])
        self.assertIn("scrolled", result.text.casefold())

    def test_search_in_minimised_settings_restores_it_and_fills_the_search_box(self):
        desktop, handles = desktop_with(("Settings", "systemsettings.exe", SETTINGS_UI))
        desktop.show(handles["Settings"], "minimise")
        engine, _, model = make_engine([call("open_settings", page="bluetooth")], "Opened Bluetooth.", desktop=desktop)
        engine.respond("search bluetooth in settings")
        self.assertEqual(model.requests, [])
        self.assertEqual(desktop.settings_opened, [])
        self.assertFalse(desktop.window(handles["Settings"]).minimized)
        field = next(c for c in desktop.controls[handles["Settings"]] if c.get("control_type") == "Edit")
        self.assertEqual(field["text"], "bluetooth")


class SettingsHomeTests(unittest.TestCase):
    def test_open_settings_with_no_page_opens_the_home(self):
        engine, desktop, _ = make_engine([call("open_settings")], "Opened Settings.")
        result = engine.respond("open settings")
        self.assertEqual(desktop.settings_opened, ["ms-settings:"])
        self.assertEqual(result.task.operations[0].status, "ok")


if __name__ == "__main__":
    unittest.main()
